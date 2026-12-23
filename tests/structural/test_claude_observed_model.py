"""mk-d1lqw: observed-model capture from a Claude stream-json run (no model calls)."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts'
HELPER = SCRIPTS / 'claude-observed-model.py'
SID = '01a0f12b-4441-7732-b494-da5347122cea'
OPUS, OLDER, HAIKU = 'claude-opus-5-6', 'claude-opus-5-5', 'claude-haiku-5-5'
INIT = {'type': 'system', 'subtype': 'init', 'model': OPUS, 'session_id': SID}
RESULT = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'done', 'session_id': SID,
          'modelUsage': {OPUS: {}, HAIKU: {}}}


def said(model, parent=None, sid=SID, mid=None, text='done', **message):
    said.count += 1
    return {'type': 'assistant', 'parent_tool_use_id': parent, 'session_id': sid,
            'message': {'id': mid or f'msg_{said.count}', 'type': 'message', 'role': 'assistant', 'model': model,
                        'content': [{'type': 'text', 'text': text}], **message}}


said.count = 0


def without(event, *path):
    event = json.loads(json.dumps(event))
    at = event
    for key in path[:-1]:
        at = at[key]
    del at[path[-1]]
    return event


def run(tmp_path, *rows, requested=OPUS, session=SID):
    path = tmp_path / 'events.jsonl'
    path.write_bytes(b''.join(r if isinstance(r, bytes) else json.dumps(r).encode() + b'\n' for r in rows))
    return call(path, requested, session)


def call(path, requested=OPUS, session=SID):
    p = subprocess.run([sys.executable, str(HELPER), str(path), '--session-id', session, '--requested-model', requested],
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def assert_unknown(out, why):
    assert out['observed_model'] == 'unknown' and out['observed_model_matches_requested'] is None
    assert out['observed_source'] == 'unavailable' and why in out['observed_reason']


def test_reports_the_model_that_answered(tmp_path):
    hook = {'type': 'system', 'subtype': 'hook_started', 'session_id': SID}
    later = {'type': 'system', 'subtype': 'some_new_notice', 'session_id': SID}
    out = run(tmp_path, hook, INIT, later, said(OPUS, text='first'), said(OPUS), RESULT)
    assert out['observed_model'] == OPUS and out['observed_models'] == [OPUS]
    assert out['observed_thread_id'] == SID and out['observed_source'] == 'claude-stream-events'
    assert out['observed_effort'] == 'unknown'  # the stream does not carry it
    assert out['observed_model_matches_requested'] is True
    assert 'observed_subagent_models' not in out  # modelUsage helpers are not answers


def test_switch_to_another_model_is_a_mismatch_even_after_switching_back(tmp_path):
    out = run(tmp_path, INIT, said(OPUS), said(OLDER), RESULT)
    assert out['observed_model'] == OLDER and out['observed_model_matches_requested'] is False
    out = run(tmp_path, INIT, said(OPUS), said(OLDER), said(OPUS), RESULT)
    assert out['observed_model'] == OPUS and out['observed_models'] == [OPUS, OLDER]
    assert out['observed_model_matches_requested'] is False


def test_subagent_models_are_separate_but_break_the_match(tmp_path):
    out = run(tmp_path, INIT, said(OPUS), said(HAIKU, 'toolu_1'), said(OPUS), RESULT)
    assert out['observed_models'] == [OPUS] and out['observed_subagent_models'] == [HAIKU]
    assert out['observed_model_matches_requested'] is False


@pytest.mark.parametrize('requested, observed, want', [
    (OPUS, OPUS, True), (OPUS + '[1m]', OPUS, True), (HAIKU, HAIKU + '-20261001', True),
    (HAIKU + '-20261001', HAIKU + '-20261001', True),
    # two different dates, a dated request against an undated answer, and a suffix that is no date
    (HAIKU + '-20261001', HAIKU + '-20261002', False), (HAIKU + '-20261001', HAIKU, False),
    (HAIKU, HAIKU + '-20261399', False), (HAIKU, HAIKU + '-20261001-20261002', False),
    (HAIKU + '-20261001', HAIKU + '-20261001-20261002', False),
    ('claude-opus-5', OPUS, False),
    # names that identify no exact model never count as a match or a mismatch
    ('opus', OPUS, None), ('', OPUS, None), (OPUS + '[junk]', OPUS, None), (OPUS + '[1m][1m]', OPUS, None),
    (OPUS + '[1m', OPUS, None)])
def test_matching_requested_names(tmp_path, requested, observed, want):
    out = run(tmp_path, INIT, said(observed), RESULT, requested=requested)
    assert out['observed_model'] == observed
    assert out['observed_model_matches_requested'] is want


@pytest.mark.parametrize('rows, why', [
    ([INIT, RESULT], 'no main assistant message'),
    ([INIT, said(HAIKU, 'toolu_1'), RESULT], 'no main assistant message'),
    ([INIT, said(OPUS)], 'without a result'),
    ([INIT, said(OPUS), RESULT, said(OPUS)], 'continue after the result'),
    ([INIT, said(OPUS), RESULT, RESULT], 'continue after the result'),
    ([INIT, said(OPUS), said('<synthetic>'), RESULT], 'written by the CLI'),
    ([INIT, said(OPUS), said(None), RESULT], 'no valid model'),
    # which messages belong to this attempt, and who wrote them
    ([said(OPUS), RESULT], 'before the session start'),
    ([INIT, INIT, said(OPUS), RESULT], 'more than one session start'),
    ([INIT, said(OPUS, sid=None), RESULT], 'not from the session'),
    ([INIT, said(OPUS), said(OPUS, sid=SID[:-1] + 'b'), RESULT], 'not from the session'),
    ([INIT, {'type': 'rate_limit_event'}, said(OPUS), RESULT], 'not from the session'),
    ([INIT, said(OPUS), {'type': 'answer', 'session_id': SID}, RESULT], "unknown event type 'answer'"),
    ([INIT, without(said(OPUS), 'parent_tool_use_id'), RESULT], 'whether a subagent wrote it'),
    ([INIT, said(OPUS, ''), RESULT], 'whether a subagent wrote it'),
    ([INIT, said(OPUS, mid='m'), said(OLDER, mid='m'), RESULT], 'attributed to two authors'),
    ([INIT, said(OPUS, mid='m'), said(OPUS, 'toolu_1', mid='m'), said(OPUS), RESULT], 'attributed to two authors'),
    # malformed messages
    ([INIT, {**said(OPUS), 'message': 'x'}, RESULT], 'no assistant message'),
    ([INIT, said(OPUS, role='user'), RESULT], 'no assistant message'),
    ([INIT, without(said(OPUS), 'message', 'type'), RESULT], 'no assistant message'),
    ([INIT, without(said(OPUS), 'message', 'id'), RESULT], 'has no id'),
    ([INIT, said(OPUS, content='done'), RESULT], 'no content list'),
    ([INIT, said(OPUS, content=[{'type': 'text'}]), RESULT], 'damaged text'),
    # the result must be a success and carry the final message's text
    ([INIT, said(OPUS), {**RESULT, 'subtype': 'error_max_turns'}], 'did not end in success'),
    ([INIT, said(OPUS), {**RESULT, 'is_error': True}], 'did not end in success'),
    ([INIT, said(OPUS), without(RESULT, 'result')], 'holds no answer'),
    ([INIT, said(OPUS), {**RESULT, 'result': 'something else'}], 'not the text of the final message'),
    ([INIT, said(OPUS), said(OLDER, text='later'), RESULT], 'not the text of the final message'),
    ([INIT, said(OPUS), said(OLDER, content=[]), RESULT], 'not the text of the final message'),
    # damaged records are never skipped
    ([b'a stray warning\n', INIT, said(OPUS), RESULT], 'damaged record'),
    ([INIT, said(OPUS), b'\n', RESULT], 'damaged record'),
    ([INIT, said(OPUS), b'[]\n', RESULT], 'damaged record'),
    ([INIT, said(OPUS), b'{"type":"assistant","mess\n', RESULT], 'damaged record'),
    ([INIT, b'{"type":"user","session_id":"%s","session_id":"%s"}\n' % (SID.encode(), SID.encode()), said(OPUS), RESULT],
     'damaged record'),
    ([INIT, b'{"type":"user","session_id":"%s","a":{"b":1,"b":2}}\n' % SID.encode(), said(OPUS), RESULT], 'damaged record'),
    ([INIT, b'{"type":"user","session_id":"%s","n":NaN}\n' % SID.encode(), said(OPUS), RESULT], 'damaged record'),
    ([INIT, b'{"type":"user","session_id":"%s","t":"\xff"}\n' % SID.encode(), said(OPUS), RESULT], 'damaged record'),
    ([INIT, b'{"type":"user","a":' + b'[' * 200000 + b']' * 200000 + b'}\n', said(OPUS), RESULT], 'damaged record'),
    ([INIT, said(OPUS), json.dumps(RESULT).encode()], 'middle of a record'),
])
def test_doubtful_streams_are_unknown_never_the_requested_model(tmp_path, rows, why):
    assert_unknown(run(tmp_path, *rows), why)


@pytest.mark.parametrize('blocks, answer', [
    ([['one ', 'two']], 'two'), ([['one ', 'two']], 'one two'), ([['one '], ['two']], 'two'), ([['one '], ['two']], 'one two')])
def test_an_answer_split_over_blocks_or_events_is_still_the_final_message(tmp_path, blocks, answer):
    rows = [said(OPUS, mid='m', content=[{'type': 'text', 'text': t} for t in b]) for b in blocks]
    out = run(tmp_path, INIT, *rows, {**RESULT, 'result': answer})
    assert out['observed_model'] == OPUS


def test_only_the_session_this_attempt_started_counts(tmp_path):
    rows = [INIT, said(OPUS), RESULT]
    assert run(tmp_path, *rows, session=SID.upper())['observed_model'] == OPUS
    assert_unknown(run(tmp_path, *rows, session=SID[:-1] + 'b'), 'not from the session')
    for none in ('', 'latest'):
        assert_unknown(run(tmp_path, *rows, session=none), 'no session of its own')


def test_missing_file_and_fifo_do_not_fail_or_block(tmp_path):
    fifo = tmp_path / 'fifo'
    os.mkfifo(fifo)
    for path in (tmp_path / 'absent', fifo):
        assert call(path)['observed_model'] == 'unknown'


@pytest.mark.parametrize('name', ['codex-observed-model.py', 'claude-observed-model.py'])
def test_the_record_limit_counts_bytes_not_characters(name):
    spec = importlib.util.spec_from_file_location('helper', SCRIPTS / name)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    codex = getattr(helper, 'codex', helper)
    codex.MAX_LINE = 9
    fits, over = 'é' * 4 + '\n', 'é' * 5 + '\n'  # 9 and 11 bytes, both under 9 characters
    got = list(codex.lines(io.BytesIO((fits + over + fits).encode())))
    assert got == [(fits.encode(), False), (b'', True), (fits.encode(), False)]
