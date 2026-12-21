"""Bounded JSON, private files and subprocesses shared by both adapters (Linux)."""

import json
import math
import os
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import time
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

MAX = 4 << 20
FRAME = 65536


class Hold(Exception):
    """Only fixed local reason codes may cross the adapter boundary."""


def require(ok, reason="provider_unavailable"):
    if not ok:
        raise Hold(reason)


def natural(n):
    require(type(n) is int and 0 <= n < 2**63)
    return n


def instant_ns(value):
    match = re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.([0-9]{1,9}))?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    )
    require(match)
    seconds = int(datetime.fromisoformat(value).replace(microsecond=0).timestamp())
    return seconds * 1_000_000_000 + int((match.group(1) or "").ljust(9, "0"))


def stamp(value):
    return instant_ns(value) // 1_000_000


def now_ms():
    return time.time_ns() // 1000000


def dumps(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(data):
    return sha256(data).hexdigest()


def loads(data):
    def unique(pairs):
        out = dict(pairs)
        require(len(out) == len(pairs))
        return out

    def number(value):
        require(len(value) <= 40 and math.isfinite(float(value)))
        return Decimal(value)

    def check(obj, depth):
        if isinstance(obj, (dict, list)):
            require(depth <= 64)
            for v in obj.values() if isinstance(obj, dict) else obj:
                check(v, depth + 1)

    require(len(data) <= MAX)
    obj = json.loads(
        data.decode("utf-8"),
        object_pairs_hook=unique,
        parse_float=number,
        parse_constant=number,
    )
    require(type(obj) is dict)
    check(obj, 1)
    return obj


def trusted(path, *, directory=False, private=False, executable=False):
    """Walk from /, inspecting each component and the opened inode."""
    path = Path(path)
    require(path.is_absolute() and ".." not in path.parts and len(path.parts) > 1)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open("/", flags | os.O_DIRECTORY)
    try:
        for i, name in enumerate(path.parts[1:], 2):
            folder = directory or i < len(path.parts)
            before = os.lstat(name, dir_fd=fd)
            require((stat.S_ISDIR if folder else stat.S_ISREG)(before.st_mode))
            new = os.open(name, flags | (os.O_DIRECTORY if folder else 0), dir_fd=fd)
            os.close(fd)
            fd = new
            s = os.fstat(fd)
            require(os.path.samestat(s, before) and s.st_uid in {0, os.geteuid()})
            mode = stat.S_IMODE(s.st_mode)
            require(
                not mode & 0o022
                or (
                    i < len(path.parts)
                    and folder
                    and s.st_uid == 0
                    and mode & stat.S_ISVTX
                )
            )
        if private:
            require(
                s.st_uid == os.geteuid() and mode == (0o700 if directory else 0o600)
            )
        if not directory:
            require(s.st_nlink == 1)
            if executable:
                require(mode & 0o111 and not mode & 0o6000)
                return str(path)
            require(s.st_size <= MAX)
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(MAX + 1)
            require(len(data) == s.st_size)
            return data
    finally:
        os.close(fd)


def sync_dir(parent):
    fd = os.open(parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, data):
    require(len(data) <= MAX)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        sync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def run(argv, timeout, env=None):
    deadline = time.monotonic() + timeout
    argv = [trusted(argv[0], executable=True), *argv[1:]]
    with selectors.DefaultSelector() as sel:
        p = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            close_fds=True,
            cwd="/",
            env={
                "PATH": "/usr/bin:/bin",
                "PYTHONDONTWRITEBYTECODE": "1",
                **(env or {}),
            },
        )
        out = bytearray()
        try:
            sel.register(p.stdout, selectors.EVENT_READ, out)
            sel.register(p.stderr, selectors.EVENT_READ, bytearray())
            while sel.get_map():
                ready = sel.select(deadline - time.monotonic())
                require(ready and time.monotonic() < deadline)
                for key, _ in ready:
                    chunk = os.read(key.fd, 8192)
                    if chunk:
                        key.data.extend(chunk)
                        require(len(key.data) <= FRAME)
                    else:
                        sel.unregister(key.fileobj)
            code = p.wait(timeout=deadline - time.monotonic())
            require(time.monotonic() <= deadline)
            return code, bytes(out)
        finally:
            if p.returncode is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
            p.stdout.close()
            p.stderr.close()
