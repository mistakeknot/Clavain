"""mk-d1lqw: observed-model capture from a Claude stream-json run (no model calls)."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

HELPER = Path(__file__).resolve().parents[2] / 'scripts' / 'claude-observed-model.py'
SID = '01a0f12b-4441-7732-b494-da5347122cea'
OPUS, OLDER, HAIKU = 'claude-opus-5-6', 'claude-opus-5-5', 'claude-haiku-5-5'
RESULT = {'type': 'result', 'subtype': 'success', 'session_id': SID, 'modelUsage': {OPUS: {}, HAIKU: {}}}


def said(model, parent=None, sid=SID):
    return {'type': 'assistant', 'message': {'model': model}, 'parent_tool_use_id': parent, 'session_id': sid}


def run(tmp_path, *rows, requested=OPUS):
    path = tmp_path / 'events.jsonl'
    path.write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows))
    return call(path, requested)


def call(path, requested=OPUS):
    p = subprocess.run([sys.executable, str(HELPER), str(path), '--requested-model', requested],
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_reports_the_model_that_answered(tmp_path):
    init = {'type': 'system', 'subtype': 'init', 'model': OPUS, 'session_id': SID}
    out = run(tmp_path, 'a stray warning', init, said(OPUS), said(OPUS), RESULT)
    assert out['observed_model'] == OPUS and out['observed_models'] == [OPUS]
    assert out['observed_thread_id'] == SID and out['observed_source'] == 'claude-stream-events'
    assert out['observed_effort'] == 'unknown'  # the stream does not carry it
    assert out['observed_model_matches_requested'] is True
    assert 'observed_subagent_models' not in out  # modelUsage helpers are not answers


def test_switch_to_another_model_is_a_mismatch_even_after_switching_back(tmp_path):
    out = run(tmp_path, said(OPUS), said(OLDER), RESULT)
    assert out['observed_model'] == OLDER and out['observed_model_matches_requested'] is False
    out = run(tmp_path, said(OPUS), said(OLDER), said(OPUS), RESULT)
    assert out['observed_model'] == OPUS and out['observed_models'] == [OPUS, OLDER]
    assert out['observed_model_matches_requested'] is False


def test_subagent_models_are_separate_but_break_the_match(tmp_path):
    out = run(tmp_path, said(OPUS), said(HAIKU, 'toolu_1'), said(OPUS), RESULT)
    assert out['observed_models'] == [OPUS] and out['observed_subagent_models'] == [HAIKU]
    assert out['observed_model_matches_requested'] is False


@pytest.mark.parametrize('requested, observed, want', [
    (OPUS + '[1m]', OPUS, True), (HAIKU, HAIKU + '-20261001', True),
    ('claude-opus-5', OPUS, False), ('opus', OPUS, None), ('', OPUS, None)])
def test_matching_requested_names(tmp_path, requested, observed, want):
    out = run(tmp_path, said(observed), RESULT, requested=requested)
    assert out['observed_model'] == observed
    assert out['observed_model_matches_requested'] is want


@pytest.mark.parametrize('rows, why', [
    ([RESULT], 'no assistant event'),
    ([{'type': 'system', 'subtype': 'init', 'model': OPUS, 'session_id': SID}, RESULT], 'no assistant event'),
    ([said(HAIKU, 'toolu_1'), RESULT], 'no assistant event'),
    ([said(OPUS)], 'without a result'),
    ([said(OPUS), RESULT, said(OPUS)], 'without a result'),
    ([said(OPUS), said('<synthetic>'), RESULT], 'written by the CLI'),
    ([said(OPUS), said(None), RESULT], 'no valid model'),
    ([said(OPUS), {'type': 'assistant', 'message': 'x', 'session_id': SID}, RESULT], 'no valid model'),
    ([said(OPUS, sid=None), RESULT], 'no session id'),
    ([said(OPUS), said(OPUS, sid=SID[:-1] + 'b'), RESULT], 'several sessions'),
    ([said(OPUS), '{"type":"assistant","mess', RESULT], 'damaged record'),
])
def test_doubtful_streams_are_unknown_never_the_requested_model(tmp_path, rows, why):
    out = run(tmp_path, *rows)
    assert out['observed_model'] == 'unknown' and out['observed_model_matches_requested'] is None
    assert out['observed_source'] == 'unavailable' and why in out['observed_reason']


def test_missing_file_and_fifo_do_not_fail_or_block(tmp_path):
    fifo = tmp_path / 'fifo'
    os.mkfifo(fifo)
    for path in (tmp_path / 'absent', fifo):
        assert call(path)['observed_model'] == 'unknown'
