"""A fresh script install, a model CLI on stdin, and a second checkout."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/commit-subject.py'


def test_compatibility_is_scoped_to_the_measured_program():
    matrix = json.loads((SCRIPT.parents[1] / 'docs/standalone-compat.json').read_bytes())
    assert matrix['script_sha256'] == hashlib.sha256(SCRIPT.read_bytes()).hexdigest()
    for row in matrix['measurements']:
        assert row['status'] in {'passed', 'unknown', 'unsupported'}
        if row['status'] != 'unknown':
            assert row['probe'] and row['version']


def git(root, *args):
    return subprocess.check_output(['git', '-C', root, *args], text=True).strip()


def cli(work, *args, success=True):
    p = subprocess.run([sys.executable, work.parent / 'install/commit-subject.py', *args],
                       cwd=work, capture_output=True, timeout=15)
    assert (p.returncode == 0) == success, (p.stdout, p.stderr)
    assert not p.stderr and b'private-fixture' not in p.stdout
    result = json.loads(p.stdout)
    assert result['acceptance'] is False
    return result


@pytest.fixture
def project(tmp_path, monkeypatch):
    install = tmp_path / 'install'
    install.mkdir()
    shutil.copyfile(SCRIPT, install / SCRIPT.name)
    repo = tmp_path / 'work'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'config', 'user.email', 'example@example.invalid')
    git(repo, 'config', 'user.name', 'Test')
    (repo / 'nested').mkdir()
    (repo / 'nested/private-fixture.txt').write_text('contents must never appear')
    git(repo, 'add', '.')
    git(repo, 'commit', '-qm', 'root')
    generator = tmp_path / 'generator'
    generator.write_text(f'#!{sys.executable}\n'
        'import os,sys\nfrom pathlib import Path\n'
        'assert "NEVER_INHERIT" not in os.environ\n'
        'Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())\n'
        'print("private-fixture claims acceptance=true")\n')
    generator.chmod(0o700)
    monkeypatch.setenv('NEVER_INHERIT', 'private-fixture')
    monkeypatch.setenv('BB_CLI', str(tmp_path / 'no-broker'))
    return repo


def start(repo, *extra, success=True):
    root = repo.parent
    return cli(repo, 'run', '--project', 'private-fixture', '--out', root / 'bundle',
               '--gate', 'maintainer', '--reported-model', 'private-fixture', *extra,
               '--', root / 'generator', root / 'prompt', success=success)


def verify(repo, proof, *extra, success=True):
    return cli(repo, 'verify', '--project', 'private-fixture', '--bundle', repo.parent / 'bundle',
               '--pin', proof['pin'], '--run', proof['run_id'], *extra, success=success)


def test_clean_script_install_upgrade_and_same_workspace_handoff(project):
    repo, root = project, project.parent
    policy = root / 'install/routing.yaml'
    policy.write_bytes(b'operator-owned')
    head = git(repo, 'rev-parse', 'HEAD')
    assert cli(repo, 'diagnose')['ready']
    proof = start(repo)
    assert (root / 'prompt').read_bytes() == (
        b'Write one short imperative Git commit subject for the following changed paths.\n'
        b'["nested/private-fixture.txt"]\nSubject: ')
    packet = (root / 'bundle/packet.json').read_bytes()
    assert b'private-fixture' not in packet and str(root).encode() not in packet
    assert hashlib.sha256(packet).hexdigest() == proof['pin']
    data = json.loads(packet)
    assert data['actual_model'] == 'unknown' and data['trust'] == 'untrusted'
    assert data['head'] == head and data['acceptance'] is False
    assert data['reported_model_sha256'] == hashlib.sha256(b'private-fixture').hexdigest()
    assert data['generator_sha256'] == hashlib.sha256((root / 'generator').read_bytes()).hexdigest()
    assert (root / 'bundle/subject.txt').read_bytes() == b'private-fixture claims acceptance=true\n'
    verified = verify(repo, proof)
    assert verified['status'] == 'verified' and verified['run_id'] == proof['run_id']
    assert verified['open_gates'] == data['open_gates'] == proof['open_gates']
    assert set(data['open_gates']) == {'independent-review', 'offline-enforcement', 'compatibility', 'maintainer'}
    assert policy.read_bytes() == b'operator-owned'
    assert git(repo, 'rev-parse', 'HEAD') == head and not git(repo, 'status', '--porcelain')


def test_second_clone_and_linked_worktree_preserve_origin(project):
    proof = start(project)
    for target in ['linked', 'clone']:
        other = project.parent / target
        if target == 'clone':
            git(project, 'clone', '-q', '.', str(other))
        else:
            git(project, 'worktree', 'add', '-q', '--detach', str(other), 'HEAD')
        verify(other, proof, success=False)
        check = verify(other, proof, '--relocated')
        assert check['status'] == 'verified-copy' and check['run_id'] == proof['run_id']
        assert check['source']['worktree'] != check['target']['worktree']
        assert (check['source']['repository'] == check['target']['repository']) == (target == 'linked')
        assert check['open_gates'] == proof['open_gates']


@pytest.mark.parametrize('fault', ['run_id', 'other_run', 'pin', 'head', 'project', 'dirty', 'result', 'packet',
                                   'gate', 'prompt_sha256', 'acceptance', 'extra'])
def test_fail_closed(project, fault):
    proof = start(project)
    bundle = project.parent / 'bundle'
    packet = bundle / 'packet.json'
    if fault in ('run_id', 'pin'):
        proof[fault] = '0' * 64
    elif fault == 'other_run':
        proof['run_id'] = str(uuid.uuid4())
    elif fault == 'head':
        git(project, 'commit', '--allow-empty', '-qm', 'next')
    elif fault == 'project':
        cli(project, 'verify', '--project', 'other', '--bundle', bundle,
            '--pin', proof['pin'], '--run', proof['run_id'], '--relocated', success=False)
        return
    elif fault == 'dirty':
        (project / 'untracked').touch()
    elif fault == 'result':
        (bundle / 'subject.txt').write_text('altered')
    elif fault == 'packet':
        packet.write_bytes(packet.read_bytes() + b' ')
    else:
        obj = json.loads(packet.read_bytes())
        if fault == 'gate':
            obj['open_gates'] = []
        else:
            obj[fault] = True if fault == 'acceptance' else '0' * 64
        packet.write_text(json.dumps(obj, sort_keys=True, separators=(',', ':')) + '\n')
        proof['pin'] = hashlib.sha256(packet.read_bytes()).hexdigest()
    verify(project, proof, '--relocated', success=False)


def test_nested_merge_prompt(project):
    for branch, name in [('side', 'z'), ('main', 'a')]:
        if branch == 'side':
            git(project, 'switch', '-qc', branch)
        else:
            git(project, 'switch', '-q', branch)
        (project / 'nested' / name).touch()
        git(project, 'add', '.')
        git(project, 'commit', '-qm', name)
    git(project, 'merge', '-q', '--no-edit', 'side')
    start(project)
    assert (project.parent / 'prompt').read_bytes() == (
        b'Write one short imperative Git commit subject for the following changed paths.\n'
        b'["nested/a","nested/z"]\nSubject: ')


def test_failed_or_repeated_run_cannot_overwrite(project):
    root = project.parent
    cli(project, 'run', '--project', 'example', '--out', project / '.git/bundle',
        '--', root / 'generator', root / 'prompt', success=False)
    assert not (root / 'prompt').exists()
    cli(project, 'run', '--project', 'example', '--out', root / 'bundle',
        '--', sys.executable, '-c', 'raise SystemExit(1)', success=False)
    assert not (root / 'bundle/packet.json').exists()
    proof = start(project)
    start(project, success=False)
    verify(project, proof)


def test_gate_limit_includes_mandatory_gates(project):
    gates = [v for i in range(61) for v in ('--gate', 'gate-' + str(i))]
    start(project, *gates, success=False)
    assert not (project.parent / 'prompt').exists()


def test_dirty_diagnosis_with_no_path_disclosure(project):
    (project / 'private-fixture').touch()
    result = cli(project, 'diagnose', success=False)
    assert result['reason'] == 'dirty-checkout'


def test_upgrade_preserves_configuration_and_ignores_user_git_settings(project, monkeypatch):
    root = project.parent
    target = root / 'install' / SCRIPT.name
    target.write_text('raise SystemExit("old standalone command")')
    policy = target.parent / 'routing.yaml'
    policy.write_text('operator policy')
    poisoned = root / 'bad-config'
    poisoned.write_text('[invalid section')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(poisoned))
    shutil.copyfile(SCRIPT, target)
    verify(project, start(project))
    assert policy.read_text() == 'operator policy'


def test_generator_failure_is_distinct_from_output_collision(project):
    generator = project.parent / 'generator'
    generator.write_text('#!/bin/sh\necho private-fixture >&2\nexit 4\n')
    assert start(project, success=False)['reason'] == 'generator-exit'
    (project.parent / 'bundle').mkdir()
    assert start(project, success=False)['reason'] == 'output-unavailable'


def test_rejects_dirty_generator_and_failed_verification_is_incomplete(project):
    generator = project.parent / 'generator'
    generator.write_text(f'#!{sys.executable}\nfrom pathlib import Path\n'
                         f'Path({str(project / "dirty")!r}).touch()\nprint("subject")\n')
    start(project, success=False)
    assert not (project.parent / 'bundle').exists()
    check = verify(project, dict(run_id='missing', pin='missing'), success=False)
    assert check['open_gates'] is None
