"""mk-ltiow: which Claude model answered, read from the session record (no model calls)."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'scripts' / 'claude-observed-model.py'
SID = '0b7f0c1e-1111-4222-8333-944455556666'
OTHER = '0b7f0c1e-1111-4222-8333-944455557777'
OPUS, OLDER = 'claude-opus-5-6', 'claude-opus-5-5'


def run(projects, model=OPUS, effort='high', sid=SID, result=None, env=None):
    cmd = [sys.executable, str(HELPER), '--session', sid, '--requested-model', model, '--requested-effort', effort]
    cmd += ['--projects-dir', str(projects)] if projects else []
    cmd += ['--result-file', str(result)] if result else []
    p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def said(model=OPUS, effort='high', text='ok', sid=SID, **more):
    """One answer as Claude Code records it; None leaves a field out."""
    row = {'type': 'assistant', 'sessionId': sid, 'effort': effort, 'perTurnEffort': effort,
           'message': {'model': model, 'content': [{'type': 'text', 'text': text}]}, **more}
    return {k: v for k, v in row.items() if v is not None}


def record(projects, rows, sid=SID, folder='-repo'):
    path = projects / folder / f'{sid}.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{'type': 'user', 'sessionId': sid}, *rows]
    path.write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows))
    return path


@pytest.fixture
def case(tmp_path):
    def go(rows, model=OPUS, effort='high', result='ok'):
        record(tmp_path / 'projects', rows)
        (tmp_path / 'out.md').write_text(result)
        return run(tmp_path / 'projects', model, effort, result=tmp_path / 'out.md')
    return go


def unmatched(r, reason):
    assert r['observed_model_matches_requested'] is None and r['observed_effort_matches_requested'] is None
    assert reason in r['observed_reason']


def unproven(r, reason):
    unmatched(r, reason)
    assert r['observed_model'] == 'unknown' and r['observed_source'] == 'unavailable'
    assert r['observed_models'] == r['observed_efforts'] == []


def test_same_model_and_effort_match(case):
    r = case([said(text='first'), said()])
    assert (r['observed_model'], r['observed_effort']) == (OPUS, 'high')
    assert r['observed_models'] == [OPUS] and r['observed_efforts'] == ['high']
    assert r['observed_source'] == 'claude-session-record' and r['observed_session_id'] == SID
    assert r['observed_model_matches_requested'] is True and r['observed_effort_matches_requested'] is True
    assert 'observed_reason' not in r


@pytest.mark.parametrize('order', [(OLDER,), (OPUS, OLDER), (OLDER, OPUS)])
def test_any_answer_from_another_model_is_a_mismatch(case, order):
    r = case([said(m) for m in order])
    assert r['observed_models'] == list(order) and r['observed_model'] == order[-1]
    assert r['observed_model_matches_requested'] is False


@pytest.mark.parametrize('rows', [
    [said(effort='medium')], [said(), said(effort='medium')], [said(effort='medium'), said()],
    [said(perTurnEffort='medium')]])
def test_any_answer_at_another_effort_is_a_mismatch(case, rows):
    r = case(rows)
    assert 'medium' in r['observed_efforts'] and r['observed_effort_matches_requested'] is False


@pytest.mark.parametrize('rows', [
    [said(effort=None, perTurnEffort=None)], [said(), said(effort=None, perTurnEffort=None)],
    [said(effort=7, perTurnEffort=None)]])
def test_missing_effort_is_unknown_not_assumed(case, rows):
    r = case(rows)
    assert r['observed_effort'] == 'unknown' and r['observed_effort_matches_requested'] is None


@pytest.mark.parametrize('observed,requested,same', [
    ('claude-opus-5-6-20261101', OPUS, True), (OPUS, OPUS + '[1m]', True), (OPUS + '[1m]', OPUS, True),
    ('claude-opus-5-60', OPUS, False), (OPUS + '-mini', OPUS, False), (OPUS, 'claude-opus-5-6-20261101', False),
    (OPUS, 'opus', None), (OPUS, '', None)])
def test_which_names_count_as_the_same_model(case, observed, requested, same):
    assert case([said(observed)], requested)['observed_model_matches_requested'] is same


def test_no_requested_effort_leaves_its_match_null(case):
    assert case([said()], effort='')['observed_effort_matches_requested'] is None


def test_cli_written_text_is_not_an_answer(case):
    cli = said('<synthetic>', None, perTurnEffort=None)
    unproven(case([cli]), 'no answer from a model')
    r = case([said(), cli])
    unmatched(r, 'came from the CLI')
    assert (r['observed_model'], r['observed_effort']) == (OPUS, 'high')
    assert case([cli, said()])['observed_model_matches_requested'] is True


def test_result_must_be_the_text_of_the_last_answer(case):
    blocks = [{'type': 'text', 'text': 'opening'}, {'type': 'text', 'text': 'ok'}]
    assert case([said(message={'model': OPUS, 'content': blocks})], result='ok\n')['observed_model_matches_requested'] is True
    tool = said(message={'model': OPUS, 'content': [{'type': 'tool_use', 'name': 'Read'}]})
    for rows, result in (([said()], 'other'), ([said(), said(text='later')], 'ok'), ([said()], ''), ([said(), tool], 'ok')):
        r = case(rows, result=result)
        unmatched(r, 'not the text of the last recorded answer')
        assert (r['observed_model'], r['observed_effort']) == (OPUS, 'high')


def test_result_is_compared_only_when_one_was_saved(tmp_path):
    record(tmp_path, [said()])
    assert run(tmp_path)['observed_model_matches_requested'] is True
    unmatched(run(tmp_path, result=tmp_path / 'missing.md'), 'the saved result is missing')


@pytest.mark.parametrize('row,why', [
    ('{"type":"assistant"', 'damaged'), ('[]', 'damaged'), (said(sid=OTHER), 'another session'),
    (said(sid=None), 'another session'), (said(message=None), 'without a valid model'),
    (said(None), 'without a valid model'), (said('bad name'), 'without a valid model')])
def test_doubtful_record_is_unproven(case, row, why):
    unproven(case([row, said()]), why)


def test_missing_or_ambiguous_record_is_unproven(tmp_path):
    unproven(run(tmp_path), '0 session records')
    record(tmp_path, [said()])
    record(tmp_path, [said()], folder='-elsewhere')
    unproven(run(tmp_path), '2 session records')
    for sid in ('', '*', '../x', SID.upper()):
        unproven(run(tmp_path, sid=sid), 'no session id')


def test_links_and_pipes_are_refused_without_blocking(tmp_path):
    real = record(tmp_path / 'real', [said()])
    folder = tmp_path / 'projects' / '-repo'
    folder.mkdir(parents=True)
    (folder / f'{SID}.jsonl').symlink_to(real)
    unproven(run(tmp_path / 'projects'), 'not a regular file')
    (folder / f'{SID}.jsonl').unlink()
    os.mkfifo(folder / f'{SID}.jsonl')
    unproven(run(tmp_path / 'projects'), 'not a regular file')


def test_default_folder_follows_the_claude_config_dir(tmp_path):
    record(tmp_path / 'config' / 'projects', [said()])
    env = {**os.environ, 'CLAUDE_CONFIG_DIR': str(tmp_path / 'config')}
    assert run(None, env=env)['observed_model_matches_requested'] is True
