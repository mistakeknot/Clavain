import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from clavain_selector import learned_router_shadow as shadow


@pytest.mark.parametrize('role', ['cross-lab-review', 'plan-review', 'validation'])
def test_review_observer_keeps_writable_worktree_clean(tmp_path, monkeypatch, project_root, role):
    from clavain_selector.decide import decide

    repo = tmp_path / 'repo'
    worktree = tmp_path / 'review'
    subprocess.run(['git', 'init', '-q', '--template=', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Fixture',
                    '-c', 'user.email=fixture@example.invalid', 'commit',
                    '--allow-empty', '-qm', 'fixture'], check=True)
    subprocess.run(['git', '-C', str(repo), 'worktree', 'add', '-q', '--detach',
                    str(worktree), 'HEAD'], check=True)

    def status():
        return subprocess.check_output(['git', '-C', str(worktree), '-c', 'core.excludesFile=/dev/null', 'status',
                                        '--porcelain', '--untracked-files=all'], text=True)

    calls = []

    def run_decide(cmd, **kwargs):
        calls.append(cmd)
        project = Path(cmd[cmd.index('--project-root') + 1])
        answer = decide(json.loads(kwargs['input']), dict(mode='shadow', backend='heuristic'), project)
        return SimpleNamespace(stdout=json.dumps(answer))

    monkeypatch.delenv('CLAVAIN_SELECTOR', raising=False)
    monkeypatch.setattr(shadow, 'subprocess', SimpleNamespace(run=run_decide))
    assert status() == ''
    shadow.observe(project_root, project_root / 'config/routing.yaml', worktree, dict(
        route=dict(profile_ref='native', profile=dict(backend='claude', model='claude-sonnet-5-5')),
        native='native', role=role, exit_code=0))
    assert status() == ''
    assert not (worktree / '.clavain').exists()
    assert calls == []


@pytest.mark.parametrize('linked', [False, True])
def test_observe_heuristic(tmp_path, monkeypatch, linked):
    from clavain_selector.decide import decide
    monkeypatch.delenv('CLAVAIN_SELECTOR', raising=False)
    policy = tmp_path / 'routing.yaml'
    policy.write_text('decision_models:\n  learned_router: {mode: shadow, backend: heuristic}\n')
    def run(cmd, **kwargs):
        request = json.loads(kwargs['input'])
        assert request['egress_allowed'] is False
        answer = decide(request, dict(mode='shadow', backend='heuristic'), tmp_path)
        return type('Result', (), {'stdout': json.dumps(answer)})()
    monkeypatch.setattr(shadow.subprocess, 'run', run)
    route = {'profile_ref': 'opus', 'profile': {'backend': 'claude', 'model': 'claude-opus-5-5'},
             'fallback_chain': [{'profile_ref': 'sol', 'profile': {'backend': 'codex', 'model': 'gpt-6.2-sol'}}]}
    project = tmp_path
    if linked:
        project = tmp_path / 'alias'
        project.symlink_to(tmp_path, target_is_directory=True)
    shadow.observe(Path(__file__).resolve().parents[2], policy, project,
                   dict(route=route, native=route['profile_ref'], role='routine-execution',
                        prompt_chars=401, exit_code=0))
    rows = [json.loads(line) for p in (tmp_path / '.clavain/decisions').glob('*.jsonl') for line in p.read_text().splitlines()]
    decision = next(r for r in rows if r['schema'] == 'clavain-decide-v1')
    row = next(r for r in rows if r['schema'] == 'clavain-learned-router-v1')
    assert row['s1_decision_id'] == decision['decision_id']
    assert row['native_choice'] == row['shadow_choice'] == decision['native_choice']
    assert row['agreement'] is True
    assert row['estimated_claude_tokens_saved'] == 0
    assert row['estimated_input_tokens'] == 101
    assert row['confidence'] == 1
    assert row['exit_code'] == 0
    assert 'opus' not in json.dumps(row)


def test_off_enforce_and_jev_inert(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('called decide')
    monkeypatch.setattr(shadow.subprocess, 'run', forbidden)
    policy = tmp_path / 'routing.yaml'
    for mode, backend in [('off', 'heuristic'), ('enforce', 'heuristic'), ('shadow', 'jev')]:
        policy.write_text(f'decision_models:\n  learned_router: {{mode: {mode}, backend: {backend}}}\n')
        shadow.observe(tmp_path, policy, tmp_path, {})
    assert not (tmp_path / '.clavain').exists()
    monkeypatch.setenv('CLAVAIN_SELECTOR', ' OFF ')
    # Even an unreadable policy is untouched under the global kill switch.
    shadow.observe(tmp_path, tmp_path / 'missing', tmp_path, {})


@pytest.mark.parametrize('model,expected,reason,agreement', [
    ('claude-sonnet-5-5', 0, 'shadow_mode', False),
    ('claude-opus-5-5', 0, 'shadow_mode', False),
    ('claude-haiku-4-5', 101, 'shadow_mode', False),
    ('claude-opus-5-5', 0, 'invalid_input', None),
])
def test_disagreeing_choice_savings(tmp_path, monkeypatch, model, expected, reason, agreement):
    policy = tmp_path / 'routing.yaml'
    policy.write_text('decision_models:\n  learned_router: {mode: shadow, backend: heuristic}\n')
    monkeypatch.setattr(shadow.subprocess, 'run', lambda *a, **k: type('Result', (), {'stdout': json.dumps(
        dict(decision_id='test-decision', shadow_choice='other', confidence=.9, reason=reason))})())
    shadow.observe(tmp_path, policy, tmp_path, dict(
        route=dict(profile_ref='native', profile=dict(backend='claude', model='claude-sonnet-5-5'),
                   fallback_chain=[dict(profile_ref='other', profile=dict(backend='claude', model=model))]),
        native='native', role='scout', prompt_chars=401, exit_code=0))
    row = json.loads(next((tmp_path / '.clavain/decisions').glob('*.jsonl')).read_text())
    assert row['agreement'] is agreement
    assert row['estimated_claude_tokens_saved'] == expected


def test_append_wait_is_bounded_and_timer_restored(tmp_path, monkeypatch):
    import signal
    import time
    policy = tmp_path / 'routing.yaml'
    policy.write_text('decision_models:\n  learned_router: {mode: shadow, backend: heuristic}\n')
    monkeypatch.setattr(shadow.subprocess, 'run', lambda *a, **k: type('Result', (), {'stdout': json.dumps(
        dict(decision_id='test-decision', shadow_choice='native', confidence=1, reason='shadow_mode'))})())
    monkeypatch.setattr(shadow.records, 'append_record', lambda *a, **k: time.sleep(10))
    before = signal.getsignal(signal.SIGALRM)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        shadow.observe(tmp_path, policy, tmp_path, dict(
            route=dict(profile_ref='native', profile=dict(backend='claude', model='claude-sonnet-5-5')),
            native='native', role='scout', prompt_chars=401, exit_code=0))
    assert time.monotonic() - started < 2
    assert signal.getsignal(signal.SIGALRM) == before
    assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)


def test_extracted_detached_hook_starts_worker_and_preserves_status(tmp_path):
    import subprocess
    import time
    root = Path(__file__).resolve().parents[2]
    script = (root / 'scripts/dispatch.sh').read_text()
    hook = script.split('  DISPATCH_FINAL_RC="$_rc"', 1)[1].split('  if [[ "${CLAVAIN_HELD_SNAPSHOT_OWNER', 1)[0]
    # A deliberately slow Python worker must not hold stdout or the caller.
    worker = tmp_path / 'python3'
    worker.write_text('#!/bin/sh\n[ ! -e /proc/$$/fd/3 ] || exit 9\ntouch "$MARKER"\nsleep .15\ntouch "$FINISHED"\n')
    worker.chmod(0o755)
    import os
    env = dict(os.environ, PATH=f'{tmp_path}:{os.environ["PATH"]}',
               MARKER=str(tmp_path / 'started'), FINISHED=str(tmp_path / 'finished'))
    start = time.monotonic()
    result = subprocess.run(['bash', '-c', '''
RUN_RECEIPT_ARMED=true; ROLE_RESOLVED=true; RESOLVED_ROUTE_JSON='{}'
RESOLVED_PROFILE_REF=seat; ROLE=scout; _rc=7; PROMPT='private task'
DISPATCH_SCRIPT_DIR=/irrelevant
exec 3>&1
''' + hook + '\nexit "$_rc"'], env=env, capture_output=True, timeout=1)
    assert result.returncode == 7
    assert result.stdout == result.stderr == b''
    assert time.monotonic() - start < 1
    for _ in range(100):
        if (tmp_path / 'finished').exists():
            break
        time.sleep(.01)
    assert (tmp_path / 'started').exists()
    assert (tmp_path / 'finished').exists()


def test_review_round_keeps_learned_router_records_outside_worktree(tmp_path, monkeypatch):
    import os
    import subprocess

    root = Path(__file__).resolve().parents[2]
    source = tmp_path / 'source'
    subprocess.run(['git', 'init', '-q', '-b', 'main', source], check=True)
    git = ['git', '-C', str(source)]
    subprocess.run(git + ['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                          'commit', '-qm', 'fixture', '--allow-empty'], check=True)
    head = subprocess.check_output(git + ['rev-parse', 'HEAD'], text=True).strip()
    policy = tmp_path / 'routing.yaml'
    policy.write_text('decision_models:\n  learned_router: {mode: shadow, backend: heuristic}\n')
    cli = tmp_path / 'clavain-cli'
    cli.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
from clavain_selector.decide import decide
project = Path(sys.argv[sys.argv.index('--project-root') + 1])
print(json.dumps(decide(json.load(sys.stdin), {'mode': 'shadow', 'backend': 'heuristic'}, project)))
''')
    cli.chmod(0o755)
    # Use the actual dispatch cleanup hook, with a fake reviewer. Wait for its
    # observer so the test catches the write irrespective of cleanup timing.
    script = (root / 'scripts/dispatch.sh').read_text()
    hook = script.split('  DISPATCH_FINAL_RC="$_rc"', 1)[1].split(
        '  if [[ "${CLAVAIN_HELD_SNAPSHOT_OWNER', 1)[0]
    dispatch = tmp_path / 'dispatch'
    dispatch.write_text('''#!/usr/bin/env bash
set -e
while [ "$#" -gt 1 ]; do
  case "$1" in -C) WORKDIR=$2 ;; -o) output=$2 ;; esac
  shift
done
RUN_RECEIPT_ARMED=true; ROLE_RESOLVED=true; RESOLVED_PROFILE_REF=seat
ROLE=cross-lab-review; _rc=0; PROMPT=test
RESOLVED_ROUTE_JSON='{"profile_ref":"seat","profile":{"backend":"codex","model":"fixture"}}'
''' + hook + '''
wait "$!"
git -C "$WORKDIR" rev-parse HEAD > "$output.head"
git -C "$WORKDIR" status --porcelain --untracked-files=all > "$output.status"
printf 'VERDICT: PASS\\n' > "$output"
printf 'STATUS: pass\\n' > "$output.verdict"
''')
    dispatch.chmod(0o755)
    out = tmp_path / 'out'
    prior = tmp_path / 'prior'
    prior.touch()
    monkeypatch.delenv('CLAVAIN_SELECTOR', raising=False)
    env = dict(os.environ, REVIEW_ROUND_DISPATCH=str(dispatch),
               DISPATCH_SCRIPT_DIR=str(root / 'scripts'), CLAVAIN_ROUTING_POLICY=str(policy),
               PATH=f'{tmp_path}:{os.environ["PATH"]}')
    result = subprocess.run(['bash', root / 'scripts/review-round.sh',
                             '--mode', 'confirm', '--prior-findings', prior, '--prior-head', head,
                             '--repo', source, '--base', 'main', '--head', head,
                             '--producer-identity', 'fixture', '--out-dir', out],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr + (out / 'lens-general.log').read_text()
    assert (out / 'lens-general.md.head').read_text().strip() == head
    assert (out / 'lens-general.md.status').read_text() == ''
    assert (out / 'receipt.md').read_text().endswith('VERDICT: PASS\n')
    rows = shadow.records.read_records(record_dir=out / '.clavain/decisions')
    companion, = (row for row in rows if row.get('schema') == 'clavain-learned-router-v1')
    assert any(row['decision_id'] == companion['s1_decision_id'] for row in rows)


def test_observation_obeys_project_log_cap(tmp_path, monkeypatch):
    from clavain_selector import records
    monkeypatch.setattr(records, 'PROJECT_LOG_MAX_BYTES', 1)
    policy = tmp_path / 'routing.yaml'
    policy.write_text('decision_models:\n  learned_router: {mode: shadow, backend: heuristic}\n')
    monkeypatch.setattr(shadow.subprocess, 'run', lambda *a, **k: type('Result', (), {'stdout': json.dumps(
        dict(decision_id='test-decision', shadow_choice='native', confidence=1, reason='shadow_mode'))})())
    with pytest.raises(records.RecordUnwritable):
        shadow.observe(tmp_path, policy, tmp_path, dict(
            route=dict(profile_ref='native', profile=dict(backend='claude', model='claude-sonnet-5-5')),
            native='native', role='scout', prompt_chars=401, exit_code=0))
    assert records.read_records(record_dir=tmp_path / '.clavain/decisions') == []
