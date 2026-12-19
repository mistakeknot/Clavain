"""A fresh script install, a model CLI on stdin, and a second checkout."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import uuid
from datetime import date
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/commit-subject.py'


@pytest.mark.parametrize('legacy', [False, True])
def test_compatibility_is_scoped_to_the_measured_program(legacy):
    name = 'standalone-compat-v1.json' if legacy else 'standalone-compat.json'
    raw = (SCRIPT.parents[1] / 'docs' / name).read_bytes()
    matrix = json.loads(raw)
    if legacy:
        assert hashlib.sha256(raw).hexdigest() == 'a0b7949fda0eb805e16096a7d94c7fdc874fce84d28d9236e12c496b353309c0'
        assert matrix['schema'] == 'commit-subject-v1'
        assert matrix['script_sha256'] == '81056a025655ce573a2278878afd80ab1b88174249bfebd3e64932ee26df9cd9'
    else:
        assert matrix['schema'] == 'commit-subject-v2'
        assert matrix['script_sha256'] == hashlib.sha256(SCRIPT.read_bytes()).hexdigest()
    seen, passed, unknown = set(), set(), set()
    outcomes = {}
    style = {}
    for row in matrix['measurements']:
        # Unknown rows can name the system without a build or architecture.
        label = (row['system'], row['surface'], row['operation'])
        assert all(field.strip() for field in label) and label not in seen
        seen.add(label)
        outcomes[label] = (row['status'], row.get('result'))
        key = (row['system'].split()[0], *label[1:])
        assert row['status'] in {'passed', 'unknown', 'unsupported'}
        if 'style' in row:
            assert row['status'] == 'passed' and row['result'] == 'verified'
            assert row['surface'] == 'terminal' and row['operation'].startswith('draft and verify')
            assert row['style'] in {'passed', 'failed'}
            style[label] = row['style']
        if row['status'] == 'unknown':
            assert 'probe' not in row
            unknown.add(key)
        else:
            assert row['probe'].strip() and row['version'].strip()
        if row['status'] == 'passed':
            measured = row.get('measured', matrix['measured'])
            assert date.fromisoformat(measured).isoformat() == measured
            assert row['result'] in {'verified', 'verified-copy'}
            passed.add((*key, row['result']))
        else:
            assert 'result' not in row

    for system in ('macOS', 'Linux'):
        if legacy:
            assert (system, 'Codex CLI', 'interactive terminal') in unknown
        else:
            # A user-entered shell command does not exercise an interactive model turn.
            assert not any(name.split()[0] == system and surface == 'Codex CLI'
                           and op == 'interactive terminal' for name, surface, op in seen)
            assert (system, 'Codex CLI', 'interactive shell', 'verified') in passed
            assert (system, 'Codex CLI', 'interactive shell (copy)', 'verified-copy') in passed
            assert (system, 'Codex CLI', 'interactive model turn') in unknown
        assert (system, 'terminal', 'draft and verify', 'verified') in passed
        assert (system, 'Codex CLI', 'app-server command/exec (copy)', 'verified-copy') in passed
    for surface in ('Codex CLI', 'Codex Desktop'):
        assert ('macOS', surface, 'app-server command/exec', 'verified') in passed
    assert ('macOS', 'Codex Desktop', 'app-server command/exec (copy)', 'verified-copy') in passed
    assert ('Linux', 'terminal', 'verify copy', 'verified-copy') in passed
    assert ('macOS', 'Codex CLI', 'codex exec', 'verified') in passed
    if legacy:
        assert ('macOS', 'Codex Desktop', 'desktop chat', 'verified-copy') in passed
        assert ('Linux', 'Codex CLI', 'app-server command/exec') in unknown
        assert ('Linux', 'Codex CLI', 'codex exec') in unknown
    else:
        assert ('macOS', 'Codex Desktop', 'desktop chat', 'verified') in passed
        assert ('macOS', 'Codex Desktop', 'desktop chat (copy)', 'verified-copy') in passed
        assert ('macOS', 'Codex CLI', 'codex exec (copy)', 'verified-copy') in passed
        assert ('macOS', 'Claude Code', 'claude -p', 'verified') in passed
        assert ('macOS', 'Claude Code', 'claude -p (copy)', 'verified-copy') in passed
        assert ('Linux', 'Codex CLI', 'app-server command/exec', 'verified') in passed
        linux = 'Linux x86_64'
        # Authenticating an unchanged draft does not imply a usable subject.
        for host in ('macOS 27.2.1 arm64', linux):
            assert style[host, 'terminal', 'draft and verify (plain)'] == 'failed'
            assert style[host, 'terminal', 'draft and verify (three examples)'] == 'failed'
            assert outcomes[host, 'terminal', 'verify peer drafts'] == ('passed', 'verified-copy')
        assert outcomes[linux, 'Codex CLI', 'codex exec'] == ('passed', 'verified')
        assert outcomes[linux, 'Codex CLI', 'codex exec (copy)'] == ('passed', 'verified-copy')
        assert outcomes[linux, 'Claude Code', 'claude -p (copy)'] == ('passed', 'verified-copy')
        assert outcomes[linux, 'Claude Code', 'claude -p'] == ('passed', 'verified')
    assert ('Linux', 'Codex Desktop', 'app-server command/exec') in unknown
    assert ('Linux', 'Codex Desktop', 'app-server command/exec (copy)') in unknown
    assert ('Linux', 'Codex Desktop', 'desktop chat') in unknown


def git(root, *args):
    return subprocess.check_output(['git', '-C', root, *args], text=True).strip()


def cli(work, *args, success=True):
    p = subprocess.run([sys.executable, work.parent / 'install/commit-subject.py', *args],
                       cwd=work, capture_output=True, timeout=15)
    assert (p.returncode == 0) == success, (p.stdout, p.stderr)
    assert not p.stderr and b'private-fixture' not in p.stdout
    result = json.loads(p.stdout)
    assert result['acceptance'] is False
    if not success and args[0] == 'verify':
        assert result['status'] == 'unverified'
        assert result['ready'] is False and result['open_gates'] is None
        assert result.keys().isdisjoint({'source', 'target', 'run_id', 'head', 'result'})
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


def start(repo, *extra, success=True, bundle_name='bundle'):
    root = repo.parent
    return cli(repo, 'run', '--project', 'private-fixture', '--out', root / bundle_name,
               '--gate', 'maintainer', '--reported-model', 'private-fixture', *extra,
               '--', root / 'generator', root / 'prompt', success=success)


def verify(repo, proof, *extra, success=True):
    return cli(repo, 'verify', '--project', 'private-fixture', '--bundle', repo.parent / 'bundle',
               '--pin', proof['pin'], '--run', proof['run_id'], *extra, success=success)


def test_new_clone_reusing_path_requires_explicit_copy(project):
    proof = start(project)
    original = verify(project, proof)
    prior = project.rename(project.parent / 'prior')
    git(prior, 'clone', '-q', '--no-local', '.', str(project))
    assert not (prior / '.git').samefile(project / '.git')
    assert git(project, 'rev-parse', 'HEAD') == original['head']
    verify(project, proof, success=False)
    assert verify(project, proof, '--relocated') == dict(original, status='verified-copy')


def test_intercore_checkout_identity_vector_and_unavailable(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    digest = module['checkout_digest']
    assert digest('run42', [(1, 101), (2, 202), (3, 303)]) == (
        '183f58121531c6a97e16581280586cc2db9575c266adef775b7764a19efb41c6')
    with pytest.raises(ValueError):
        digest('run42', [(1, 101), (2, 0), (3, 303)])
    file = tmp_path / 'file'
    file.touch()
    with pytest.raises(ValueError):
        module['checkout_identity']('run42', (tmp_path, file, tmp_path))
    with pytest.raises(FileNotFoundError):
        module['checkout_identity']('run42', (tmp_path, tmp_path / 'absent', tmp_path))


def test_copy_needs_no_destination_inode(project, monkeypatch):
    proof = start(project)
    module = runpy.run_path(str(SCRIPT))
    args = SimpleNamespace(project='private-fixture', bundle=project.parent / 'bundle',
                           run=proof['run_id'], pin=proof['pin'], relocated=False)
    monkeypatch.chdir(project)
    with monkeypatch.context() as isolated:
        isolated.setitem(module['checkout_identity'].__globals__, 'os', SimpleNamespace(name='unsupported'))
        with pytest.raises(ValueError):
            module['checkout_identity'](args.run, (project,) * 3)

    def unavailable(*args):
        raise ValueError('no inode')

    monkeypatch.setitem(module['verify'].__globals__, 'checkout_identity', unavailable)
    with pytest.raises(ValueError, match='no inode'):
        module['verify'](args)
    args.relocated = True
    assert module['verify'](args)['status'] == 'verified-copy'


def test_draft_binds_directory_observations_before_and_after_generation(project):
    root = project.parent
    generator = root / 'generator'
    # Replace the Git directory during generation without changing paths or HEAD.
    generator.write_text(f'#!{sys.executable}\n'
                         'from pathlib import Path\nimport shutil,sys\n'
                         'repo=Path(sys.argv[1]).parent/"work"\n'
                         'old=(repo/".git").rename(repo.parent/"old.git")\n'
                         'shutil.copytree(old, repo/".git")\nprint("Test draft")\n')
    before = (project / '.git').stat()
    error = start(project, success=False)
    assert error['reason'] == 'operation-failed'
    assert os.path.samestat(before, (root / 'old.git').stat())
    assert not os.path.samestat(before, (project / '.git').stat())
    assert git(project, 'status', '--porcelain') == ''
    assert not (root / 'bundle').exists()


def test_only_explicit_copy_accepts_canonical_legacy_packet(project):
    proof = start(project)
    path = project.parent / 'bundle/packet.json'
    data = json.loads(path.read_bytes())
    assert data['schema'] == 'commit-subject-v2'
    paths = [project, project / '.git', project / '.git']
    fields = ['checkout-identity-v1', proof['run_id']]
    for root in paths:
        info = os.stat(root)
        fields.extend([str(info.st_dev), str(info.st_ino)])
    assert data['checkout_sha256'] == hashlib.sha256('\0'.join(fields).encode()).hexdigest()

    def repin():
        path.write_bytes((json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n').encode())
        proof['pin'] = hashlib.sha256(path.read_bytes()).hexdigest()

    data['checkout_sha256'] = 'bad'
    repin()
    verify(project, proof, '--relocated', success=False)
    del data['checkout_sha256']
    repin()
    verify(project, proof, '--relocated', success=False)
    data['schema'] = 'commit-subject-v1'
    repin()
    verify(project, proof, success=False)
    assert verify(project, proof, '--relocated')['status'] == 'verified-copy'
    data['checkout_sha256'] = '0' * 64
    repin()
    verify(project, proof, '--relocated', success=False)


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
    original = verify(project, proof)
    assert original['source'] == original['target']
    assert original['open_gates'] == proof['open_gates']
    assert verify(project, proof, '--relocated') == dict(original, status='verified-copy')
    wrong_pin = ('1' if proof['pin'][0] == '0' else '0') + proof['pin'][1:]
    for target in ['linked', 'clone']:
        other = project.parent / target
        if target == 'clone':
            git(project, 'clone', '-q', '.', str(other))
        else:
            git(project, 'worktree', 'add', '-q', '--detach', str(other), 'HEAD')
        verify(other, proof, success=False)
        verify(other, dict(proof, pin=wrong_pin), '--relocated', success=False)
        # Compare against a local draft made in the destination checkout.
        name = target + '-draft'
        start(other, bundle_name=name)
        local = json.loads((project.parent / name / 'packet.json').read_bytes())
        check = verify(other, proof, '--relocated')
        assert check == dict(original, status='verified-copy', target=local['source'])
        assert check['run_id'] == proof['run_id'] and check['head'] == git(other, 'rev-parse', 'HEAD')
        assert check['source']['worktree'] != check['target']['worktree']
        assert (check['source']['repository'] == check['target']['repository']) == (target == 'linked')


def test_relocated_copy_rejects_missing_mandatory_gate_even_with_new_pin(project):
    proof = start(project)
    other = project.parent / 'clone'
    git(project, 'clone', '-q', '.', str(other))
    packet = project.parent / 'bundle/packet.json'
    data = json.loads(packet.read_bytes())
    data['open_gates'].remove('independent-review')
    packet.write_bytes((json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n').encode())
    proof['pin'] = hashlib.sha256(packet.read_bytes()).hexdigest()
    verify(other, proof, '--relocated', success=False)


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
