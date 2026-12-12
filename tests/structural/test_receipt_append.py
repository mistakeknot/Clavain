"""Run the actual receipt writers with isolated PATHs, stores and large records."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

LIB = Path(__file__).resolve().parents[2] / 'scripts/lib-dispatch-audit.sh'
BASH = shutil.which('bash')
NATIVE = shutil.which('flock')


@pytest.fixture
def write(tmp_path):
    path = tmp_path / 'private/receipts.jsonl'
    for writer in ('python', 'utility', 'neither'):
        directory = tmp_path / writer
        directory.mkdir()
        for name in ['mkdir', 'dirname', 'tail', 'cmp', 'wc']:
            (directory / name).symlink_to(shutil.which(name))
        if shutil.which('truncate'):
            (directory / 'truncate').symlink_to(shutil.which('truncate'))
        if writer != 'neither':
            (directory / 'python3').symlink_to(sys.executable)
        if writer == 'utility' and NATIVE:
            (directory / 'flock').symlink_to(NATIVE)

    def append(line, writer='python', *, preamble='', **env):
        if writer == 'utility' and not NATIVE:
            pytest.skip('mixed writers need the flock executable')
        return subprocess.run([BASH, '-c', preamble + 'source "$1"; IFS= read -r line; '
                               '_append_dispatch_run_receipt "$line"', 'bash', str(LIB)],
                              env=dict(PATH=str(tmp_path / writer),
                                       CLAVAIN_DISPATCH_RECEIPT_FILE=str(path), **env),
                              input=line + b'\n', capture_output=True, timeout=20)
    return path, append


@pytest.mark.parametrize('size', [1024, 262144])
def test_large_exact_records_and_private_modes(write, size):
    path, append = write
    row = json.dumps({'text': 'x' * size}).encode()
    assert append(row).returncode == 0
    assert path.read_bytes() == row + b'\n'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize('mixed', [False, True])
def test_overlapping_operation_ids_land_once_each(write, mixed):
    path, append = write
    rows = [json.dumps(dict(operation=i, data=str(i) * 160000)).encode() for i in range(10)]
    if mixed and not NATIVE:
        pytest.skip('mixed writers need the flock executable')
    with ThreadPoolExecutor(max_workers=10) as pool:
        writers = [pool.submit(append, row, 'utility' if mixed and i % 2 else 'python')
                   for i, row in enumerate(rows)]
        assert [job.result().returncode for job in writers] == [0] * len(rows)
    assert sorted(path.read_bytes().splitlines(keepends=True)) == sorted(row + b'\n' for row in rows)


@pytest.mark.parametrize('writer', ['python', 'utility'])
@pytest.mark.parametrize('suffix', [b'\n', b'', b'\0'])
def test_tail_integrity(write, writer, suffix):
    path, append = write
    path.parent.mkdir()
    before = b'{}' + suffix
    path.write_bytes(before)
    result = append(b'{"second":true}', writer)
    success = suffix == b'\n'
    assert (result.returncode == 0) == success
    assert path.read_bytes() == before + (b'{"second":true}\n' if success else b'')


@pytest.mark.parametrize('env', [dict(EXPERIMENT_ENTRY='true'), dict(HELD_MODE='true'),
                                 dict(HELD_CLAIMED='true'), dict(writer='neither')])
def test_no_unlocked_or_strict_fallback(write, env):
    path, append = write
    assert append(b'{}', **env).returncode != 0
    assert not path.exists()


@pytest.mark.parametrize('name', ['tail', 'cmp'])
def test_missing_tail_checker_preserves_file(write, name, tmp_path):
    path, append = write
    path.parent.mkdir()
    path.write_bytes(b'{}\n')
    (tmp_path / 'utility' / name).unlink()
    assert append(b'{}', 'utility').returncode == 1
    assert path.read_bytes() == b'{}\n'


@pytest.mark.parametrize('rollback', [True, False])
def test_native_partial_write(write, rollback, tmp_path):
    path, append = write
    path.parent.mkdir()
    path.write_bytes(b'{}\n')
    if not rollback:
        (tmp_path / 'utility/truncate').unlink(missing_ok=True)
    fault = """printf() {
        if [[ "$1" == '%s\\n' ]]; then builtin printf '{'; return 1; fi
        builtin printf "$@"
    }; """
    assert append(b'{}', 'utility', preamble=fault).returncode != 0
    assert path.read_bytes() == (b'{}\n' if rollback else b'{}\n{')
    if not rollback:
        assert append(b'{}', 'utility').returncode != 0
        assert append(b'{}').returncode != 0
        assert path.read_bytes() == b'{}\n{'


def test_same_lock_timeout_no_write(write):
    path, append = write
    path.parent.mkdir()
    with Path(str(path) + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert append(b'{}').returncode != 0
        assert not path.exists()
    assert append(b'{}').returncode == 0


def test_term_during_append_keeps_line_whole(tmp_path):
    # Send TERM after the first byte while the fallback holds the lock.
    path = tmp_path / 'events'
    for name in ['dirname', 'mkdir']:
        (tmp_path / name).symlink_to(shutil.which(name))
    adapter = tmp_path / 'python3'
    adapter.write_text("""#!/bin/sh
exec "$REAL_PYTHON" -I -c '
import os, runpy, signal, sys
write = os.write
def split(fd, data):
    os.write = write
    n = write(fd, data[:1])
    os.kill(os.getpid(), signal.SIGTERM)
    open(os.environ["SIGNALLED"], "xb").close()
    return n
os.write = split
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
' "$2" "$3"
""")
    adapter.chmod(0o700)
    proc = subprocess.run([BASH, '-c', 'source "./$1"; cd /; _append_dispatch_run_receipt "{}"',
                           'bash', LIB.name], cwd=LIB.parent, timeout=10, env=dict(PATH=str(tmp_path),
                           CLAVAIN_DISPATCH_RECEIPT_FILE=str(path), REAL_PYTHON=sys.executable,
                           SIGNALLED=str(tmp_path / 'signalled')))
    assert proc.returncode == 0
    assert (tmp_path / 'signalled').exists()
    assert path.read_bytes() == b'{}\n'


def test_unsupported_lock_never_appends(tmp_path, monkeypatch):
    import receipt_append

    def unavailable(*args):
        raise OSError('unsupported')

    monkeypatch.setattr(receipt_append.fcntl, 'flock', unavailable)
    path = tmp_path / 'events'
    with pytest.raises(OSError):
        receipt_append.append(str(path), b'{}\n')
    assert not path.exists()


@pytest.mark.parametrize('rollback', [False, True])
def test_partial_write_failure(write, monkeypatch, rollback):
    import receipt_append
    path, append = write
    path.parent.mkdir()
    path.write_bytes(b'{}\n')
    original = os.write
    failed = False

    def partial(fd, data):
        nonlocal failed
        if failed:
            raise OSError('write error')
        failed = True
        return original(fd, data[:2])

    def refuse(*args):
        raise OSError('rollback error')

    with monkeypatch.context() as ctx:
        ctx.setattr(receipt_append.os, 'write', partial)
        if not rollback:
            ctx.setattr(receipt_append.os, 'ftruncate', refuse)
        with pytest.raises(OSError):
            receipt_append.append(str(path), b'{"broken":true}\n')
    if rollback:
        assert path.read_bytes() == b'{}\n'
        assert append(b'{}').returncode == 0
    else:
        for writer in ['python'] + (['utility'] if NATIVE else []):
            assert append(b'{}', writer).returncode != 0
            assert path.read_bytes() == b'{}\n{"'
