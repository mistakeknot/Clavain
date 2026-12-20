"""Read-only workflow diagnostics must not claim runtime authority."""
import ast
import hashlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/workflow-doctor.py'


def inspect_project(cwd, *args, override=None):
    env = dict(PATH=os.environ['PATH'], HOME=str(cwd / 'private-home'))
    if override is not None:
        env['CLAVAIN_ROUTING_POLICY'] = str(override)
    result = subprocess.run([sys.executable, '-I', str(SCRIPT), *args],
                            cwd=cwd, env=env, timeout=10, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ''
    for private in (str(cwd), str(ROOT), 'private-home', 'private-label', 'HOME'):
        assert private not in result.stdout
    data = json.loads(result.stdout)
    assert data['schema'] == 'workflow-doctor/1'
    assert data['authority'] == data['runtime'] == 'unverified'
    assert data['acceptance'] is False
    assert set(data['requirements']) == {'orientation', 'governed-dispatch', 'independent-review'}
    for names in data['requirements'].values():
        assert names and set(names) <= data['evidence'].keys()
    assert data['evidence']['reviewer-independence'] == 'unknown'
    return data


@pytest.mark.parametrize('surface,instructions,selector', [
    ('codex-cli', 'listed', 'listed'), ('codex-desktop', 'listed', 'listed'),
    ('claude', 'listed', 'listed'), ('cursor', 'listed', 'unlisted'),
    ('pi', 'unlisted', 'listed'), ('shell', 'unknown', 'unknown'),
    ('private-label', 'unknown', 'unknown'),
])
def test_catalog_membership_is_separate_from_execution(tmp_path, surface, instructions, selector):
    data = inspect_project(tmp_path, '--surface', surface)
    assert data['surface'] == dict(name='other' if surface == 'private-label' else surface,
                                   instructions=instructions, selector=selector)
    assert data['binding'] is None
    assert data['evidence']['checkout'] == 'unknown'
    assert data['store']['status'] == 'unknown'
    assert data['policy'] == dict(selection='packaged', sha256=hashlib.sha256(
        (ROOT / 'config/routing.yaml').read_bytes()).hexdigest())
    assert not (tmp_path / 'private-home').exists()


def test_policy_selection_never_silently_falls_back(tmp_path):
    override = tmp_path / 'private-label'
    override.write_bytes(b'private-label')
    report = inspect_project(tmp_path, override=override)
    assert report['policy'] == dict(selection='environment', sha256=hashlib.sha256(
        override.read_bytes()).hexdigest())
    explicit = tmp_path / 'missing'
    report = inspect_project(tmp_path, '--policy', str(explicit), override=override)
    assert report['policy'] == dict(selection='explicit', sha256=None)
    assert report['evidence']['policy-bytes'] == 'unknown'
    link = tmp_path / 'policy-link'
    link.symlink_to(override)
    assert inspect_project(tmp_path, '--policy', str(link))['policy']['sha256'] is None


def test_unavailable_catalog_and_tools_do_not_grant_capabilities(tmp_path, monkeypatch):
    doctor = runpy.run_path(str(SCRIPT))
    monkeypatch.setitem(doctor['catalog'].__globals__, 'CONFIG', tmp_path)
    (tmp_path / 'host-adapters.json').write_text('{"codex": {}}')
    (tmp_path / 'selector-host-matrix.json').write_text('not valid json')
    monkeypatch.setenv('PATH', str(tmp_path))
    result = doctor['report']('codex-cli', None, None, None)
    assert result['surface'] == dict(name='codex-cli', instructions='listed', selector='unknown')
    assert result['evidence']['flock'] == result['evidence']['ic'] == 'absent'
    assert result['binding'] is None and not result['acceptance']
    (tmp_path / 'host-adapters.json').unlink()
    for name in ('codex-cli', 'codex-desktop', 'claude', 'claude-code'):
        assert doctor['describe_surface'](name) == dict(name=name, instructions='unknown',
                                                       selector='unknown')


def test_nonregular_input_releases_descriptor(tmp_path, monkeypatch):
    doctor = runpy.run_path(str(SCRIPT))
    opened = []
    original = os.open

    def capture(*args):
        opened.append(original(*args))
        return opened[-1]

    monkeypatch.setattr(os, 'open', capture)
    assert doctor['inspect_store'](tmp_path, 41)['status'] == 'unknown'
    assert len(opened) == 1
    with pytest.raises(OSError):
        os.fstat(opened[0])


def test_incomplete_policy_read_never_publishes_a_digest(tmp_path, monkeypatch):
    doctor = runpy.run_path(str(SCRIPT))
    policy = tmp_path / 'policy'
    policy.write_bytes(b'partial')
    original = os.fstat

    def longer(fd):
        info = list(original(fd))
        info[stat.ST_SIZE] += 1
        return os.stat_result(info)

    monkeypatch.setattr(os, 'fstat', longer)
    assert doctor['selected_policy'](policy)['sha256'] is None


def test_usage_error_never_echoes_operator_input(tmp_path):
    result = subprocess.run([sys.executable, '-I', str(SCRIPT), '--expected-schema', 'private-label'],
                            cwd=tmp_path, text=True, capture_output=True, timeout=10)
    assert result.returncode == 2 and 'private-label' not in result.stderr


HEAD_PIN = '--expected-head'
POLICY_PIN = '--expected-policy-sha256'


@pytest.mark.parametrize('args', [
    [HEAD_PIN, 'a' * 40], [POLICY_PIN, 'b' * 64],
    [HEAD_PIN, 'a' * 7, POLICY_PIN, 'b' * 64],
    [HEAD_PIN, 'A' * 40, POLICY_PIN, 'b' * 64],
    [HEAD_PIN, 'a' * 40, POLICY_PIN, 'b' * 40],
    [HEAD_PIN, 'a' * 40, POLICY_PIN, 'B' * 64],
    [HEAD_PIN, 'a' * 40, POLICY_PIN, 'private-label'],
    [HEAD_PIN, 'a' * 40, POLICY_PIN, 'b' * 64, HEAD_PIN + '=' + 'a' * 40],
    [HEAD_PIN, 'a' * 40, POLICY_PIN, 'b' * 64, POLICY_PIN, 'b' * 64],
])
def test_pins_reject_invalid_arguments(tmp_path, args):
    p = subprocess.run([sys.executable, '-I', str(SCRIPT), *args], cwd=tmp_path,
                       text=True, capture_output=True, timeout=10)
    assert p.returncode == 2 and not p.stdout
    assert p.stderr == 'Invalid workflow doctor arguments. See --help.\n'


@pytest.mark.parametrize('head,policy,overall,action', [
    ('match', 'match', 'match', 'continue-own-gates'),
    ('mismatch', 'match', 'mismatch', 'reconcile-checkout'),
    ('mismatch', 'mismatch', 'mismatch', 'reconcile-checkout'),
    ('mismatch', 'unknown', 'mismatch', 'reconcile-checkout'),
    ('match', 'mismatch', 'mismatch', 'reconcile-policy'),
    ('unknown', 'mismatch', 'mismatch', 'reconcile-policy'),
    ('match', 'unknown', 'unknown', 'resolve-unknown'),
    ('unknown', 'match', 'unknown', 'resolve-unknown'),
    ('unknown', 'unknown', 'unknown', 'resolve-unknown'),
])
def test_pins_combine_both_observations(tmp_path, head, policy, overall, action):
    cwd = tmp_path
    expected = 'a' * 40
    if head != 'unknown':
        cwd = tmp_path / 'checkout'
        env = dict(PATH=os.environ['PATH'], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        subprocess.run(['git', 'init', '-q', cwd], env=env, check=True)
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=t@example.org',
                        'commit', '-qm', 'test', '--allow-empty'], env=env, check=True, cwd=cwd)
        expected = inspect_project(cwd)['binding']['head']
        if head == 'mismatch':
            expected = ('0' if expected[0] != '0' else '1') + expected[1:]
    override = tmp_path / 'private-label'
    if policy != 'unknown':
        override.write_bytes(b'policy' if policy == 'match' else b'different')
    pins = (HEAD_PIN, expected, POLICY_PIN, hashlib.sha256(b'policy').hexdigest())
    result = inspect_project(cwd, *pins, '--policy', str(override))
    assert result.pop('pins') == dict(head=head, policy=policy, overall=overall,
                                      action=action, policy_selection='explicit')
    assert result == inspect_project(cwd, '--policy', str(override))


def test_pins_preserve_policy_selection(tmp_path, monkeypatch):
    packaged = ROOT / 'config/routing.yaml'
    pins = (HEAD_PIN, 'b' * 64, POLICY_PIN, hashlib.sha256(packaged.read_bytes()).hexdigest())
    monkeypatch.setenv('PATH', str(tmp_path))
    result = inspect_project(tmp_path, *pins, override='')['pins']
    assert result == dict(head='unknown', policy='match', policy_selection='packaged',
                          action='resolve-unknown', overall='unknown')
    link = tmp_path / 'private-label'
    link.symlink_to(tmp_path / 'missing')
    dangling = inspect_project(tmp_path, *pins, override=link)['pins']
    assert dangling == dict(result, policy='unknown', policy_selection='environment')
    explicit = inspect_project(tmp_path, *pins, '--policy', str(packaged), override=link)
    assert explicit['pins'] == dict(result, policy_selection='explicit')


def test_pins_distinguish_object_formats():
    doctor = runpy.run_path(str(SCRIPT))
    policy = dict(selection='explicit', sha256='a' * 64)
    for size, other in ((40, 64), (64, 40)):
        actual = dict(head='b' * size)
        assert doctor['compare_pins'](actual, policy, 'b' * size, 'a' * 64)['head'] == 'match'
        mixed = doctor['compare_pins'](actual, policy, 'b' * other, 'a' * 64)
        assert mixed['overall'] == mixed['head'] == 'unknown'


def test_pins_on_sha256_checkout(tmp_path):
    env = dict(PATH=os.environ['PATH'], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    init = subprocess.run(['git', 'init', '-q', '--object-format=sha256'],
                          cwd=tmp_path, env=env, text=True, capture_output=True)
    if init.returncode and 'unknown option' in init.stderr and 'object-format' in init.stderr:
        pytest.skip('Git lacks --object-format')
    init.check_returncode()
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=t@example.org',
                    'commit', '-qm', 'test', '--allow-empty'], env=env, check=True, cwd=tmp_path)
    baseline = inspect_project(tmp_path)
    head = baseline['binding']['head']
    assert len(head) == 64
    policy = baseline['policy']['sha256']
    assert inspect_project(tmp_path, HEAD_PIN, head, POLICY_PIN, policy)['pins']['overall'] == 'match'
    mixed = inspect_project(tmp_path, HEAD_PIN, head[:40], POLICY_PIN, policy)['pins']
    assert mixed['overall'] == mixed['head'] == 'unknown'
    link = tmp_path / 'private-label'
    link.symlink_to(tmp_path / 'missing')
    changed = ('0' if head[0] != '0' else '1') + head[1:]
    result = inspect_project(tmp_path, HEAD_PIN, changed, POLICY_PIN, policy, override=link)
    assert result['pins'] == dict(head='mismatch', policy='unknown', policy_selection='environment',
                                  overall='mismatch', action='reconcile-checkout')


def test_unpinned_cli_preserves_report_bytes(tmp_path):
    # Snapshot from 0f292dc6 with an empty PATH and missing policy. Only the package path varies.
    script = tmp_path / 'scripts' / SCRIPT.name
    script.parent.mkdir()
    script.write_bytes(SCRIPT.read_bytes())
    (script.parent / 'dispatch.sh').touch()
    env = dict(PATH=str(tmp_path), CLAVAIN_ROUTING_POLICY=str(tmp_path / 'missing'))
    raw = subprocess.check_output([sys.executable, '-I', str(script)], timeout=10,
                                  cwd=tmp_path, env=env)
    package = hashlib.sha256(os.fsencode(tmp_path.resolve())).hexdigest().encode()
    assert raw.count(package) == 1
    normalized = raw.replace(package, b'<package>')
    assert hashlib.sha256(normalized).hexdigest() == (
        'dc4dbfaa15ebe79183471a17108a45beae2b61f54034f26694686a27a088166a')


def test_binding_distinguishes_same_commit_in_two_clones(tmp_path):
    env = dict(PATH=os.environ['PATH'], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

    def git(*args):
        subprocess.run(['git', *args], cwd=tmp_path, env=env, check=True, capture_output=True)

    git('init', 'one')
    git('-C', 'one', '-c', 'user.name=Test', '-c', 'user.email=t@example.org',
        'commit', '--allow-empty', '-m', 'first')
    git('clone', '--local', 'one', 'two')
    left = inspect_project(tmp_path / 'one')['binding']
    right = inspect_project(tmp_path / 'two')['binding']
    assert left['head'] == right['head']
    for name in ('repository', 'worktree'):
        assert len(left[name]) == 64 and left[name] != right[name]
    child = tmp_path / 'one/sub'
    child.mkdir()
    assert inspect_project(child)['binding'] == left


def test_linked_worktree_git_responses(tmp_path, monkeypatch):
    """Replay rev-parse paths for two linked roots and a nested working directory."""
    doctor = runpy.run_path(str(SCRIPT))
    common = tmp_path / 'repo/.git'
    for label in ('a', 'b'):
        (common / 'worktrees' / label).mkdir(parents=True)
        (tmp_path / label / 'sub').mkdir(parents=True)

    def respond(args, **kwargs):
        assert 'rev-parse' in args
        label = Path.cwd().relative_to(tmp_path.resolve()).parts[0]
        values = {'HEAD': 'a' * 40, '--git-common-dir': common,
                  '--show-toplevel': tmp_path / label,
                  '--git-dir': common / 'worktrees' / label}
        return os.fsencode(values[args[-1]]) + b'\n'

    monkeypatch.setattr(subprocess, 'check_output', respond)
    monkeypatch.chdir(tmp_path / 'a')
    a = doctor['binding']()
    monkeypatch.chdir(tmp_path / 'b')
    b = doctor['binding']()
    assert a['repository'] == b['repository'] and a['worktree'] != b['worktree']
    monkeypatch.chdir(tmp_path / 'b/sub')
    assert doctor['binding']() == b


@pytest.mark.parametrize('schema,status', [(39, 'mismatch'), (41, 'match')])
def test_only_compare_the_header_field(tmp_path, schema, status):
    store = tmp_path / 'private-label'
    connection = sqlite3.connect(store)
    connection.execute(f'PRAGMA user_version = {schema}')
    connection.close()
    before = store.read_bytes()
    report = inspect_project(tmp_path, '--store', str(store), '--expected-schema', '41')
    assert report['store']['status'] == status
    assert report['store']['observed'] == schema
    assert report['store']['expected'] == 41
    assert report['evidence']['recording'] == 'unknown'
    assert store.read_bytes() == before and list(tmp_path.iterdir()) == [store]
    assert inspect_project(tmp_path, '--store', str(store))['store']['status'] == 'unknown'


@pytest.mark.parametrize('hazard', ['-wal', '-shm', '-journal', 'missing', 'link',
                                    'fifo', 'short', 'invalid', 'directory'])
def test_unreliable_store_stays_unknown(tmp_path, hazard):
    store = tmp_path / 'db'
    header = bytearray(100)
    header[:16] = b'SQLite format 3\0'
    header[60:64] = (41).to_bytes(4, 'big')
    if hazard.startswith('-'):
        store.write_bytes(header)
        Path(str(store) + hazard).touch()
    elif hazard == 'fifo':
        os.mkfifo(store)
    elif hazard == 'directory':
        store.mkdir()
    elif hazard == 'link':
        target = tmp_path / 'target'
        target.write_bytes(header)
        store.symlink_to(target)
    elif hazard != 'missing':
        store.write_bytes(header[:64] if hazard == 'short' else bytes(100))
    report = inspect_project(tmp_path, '--store', str(store), '--expected-schema', '41')
    assert report['store']['status'] == 'unknown'
    assert report['store']['observed'] is None
    if hazard == 'missing':
        assert not store.exists()


def test_unreadable_sidecar_lookup_is_unknown(tmp_path, monkeypatch):
    doctor = runpy.run_path(str(SCRIPT))
    db = tmp_path / 'db'
    db.write_bytes(b'SQLite format 3\0' + bytes(84))
    original = os.lstat

    def denied(path, *args, **kwargs):
        if str(path).endswith('-wal'):
            raise PermissionError('private-label')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, 'lstat', denied)
    result = doctor['inspect_store'](db, 41)
    assert result['status'] == 'unknown' and result['reason'] == 'unreadable'
    assert 'private-label' not in json.dumps(result)


def test_diagnostic_runs_only_git_and_does_not_open_sqlite(tmp_path, monkeypatch):
    tree = ast.parse(SCRIPT.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != 'sqlite3' for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.module != 'sqlite3'
    doctor = runpy.run_path(str(SCRIPT))
    seen = []
    original = subprocess.Popen

    def guard(args, *a, **kw):
        seen.append(args[0])
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, 'Popen', guard)
    monkeypatch.chdir(tmp_path)
    doctor['report']('shell', None, tmp_path / 'absent', 41)
    assert set(seen) == {'git'}


def test_ic_capability_handshake_reports_match_mismatch_and_absent(tmp_path):
    policy = tmp_path / 'policy.yaml'
    policy.write_text('dispatch:\n  required_capabilities: [dispatch_models]\n')

    def run_check(bin_dir):
        env = dict(PATH=f"{bin_dir}:{os.environ['PATH']}", HOME=str(tmp_path / 'home'))
        res = subprocess.run(
            [sys.executable, '-I', str(SCRIPT), '--policy', str(policy), '--check-ic-capabilities'],
            cwd=tmp_path, env=env, timeout=10, text=True, capture_output=True,
        )
        assert res.returncode == 0, res.stderr
        return json.loads(res.stdout)['ic_capabilities']

    # Capable ic returning object shape
    b_ok = tmp_path / 'ok_bin'
    b_ok.mkdir()
    (b_ok / 'ic').write_text('#!/bin/sh\necho \'{"capabilities":["dispatch_models"]}\'\n')
    (b_ok / 'ic').chmod(0o755)
    assert run_check(b_ok) == dict(
        status='match', required=['dispatch_models'], supported=['dispatch_models'], missing=[]
    )

    # Stale ic returning unknown subcommand (exit 3)
    b_old = tmp_path / 'old_bin'
    b_old.mkdir()
    (b_old / 'ic').write_text('#!/bin/sh\necho "unknown subcommand" >&2; exit 3\n')
    (b_old / 'ic').chmod(0o755)
    stale = run_check(b_old)
    assert stale['status'] == 'mismatch'
    assert stale['reason'] == 'capabilities-unsupported'
    assert stale['missing'] == ['dispatch_models']

    # Partial ic missing dispatch_models
    b_part = tmp_path / 'part_bin'
    b_part.mkdir()
    (b_part / 'ic').write_text('#!/bin/sh\necho \'{"capabilities":["other"]}\'\n')
    (b_part / 'ic').chmod(0o755)
    partial = run_check(b_part)
    assert partial['status'] == 'mismatch'
    assert partial['reason'] == 'missing-capabilities'
    assert partial['missing'] == ['dispatch_models']

    # Absent ic
    env_absent = dict(PATH=str(tmp_path / 'empty'), HOME=str(tmp_path / 'home'))
    res_absent = subprocess.run(
        [sys.executable, '-I', str(SCRIPT), '--policy', str(policy), '--check-ic-capabilities'],
        cwd=tmp_path, env=env_absent, timeout=10, text=True, capture_output=True,
    )
    assert res_absent.returncode == 0
    assert json.loads(res_absent.stdout)['ic_capabilities']['status'] == 'absent'

    # Policy without required_capabilities -> not-required
    no_req = tmp_path / 'no-req.yaml'
    no_req.write_text('dispatch:\n  tiers: {}\n')
    res_noreq = subprocess.run(
        [sys.executable, '-I', str(SCRIPT), '--policy', str(no_req), '--check-ic-capabilities'],
        cwd=tmp_path, env=env_absent, timeout=10, text=True, capture_output=True,
    )
    assert res_noreq.returncode == 0
    assert json.loads(res_noreq.stdout)['ic_capabilities']['status'] == 'not-required'
