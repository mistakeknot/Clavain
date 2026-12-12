"""Locked append for ordinary dispatch receipts on POSIX hosts without flock(1)."""
import fcntl
import os
import stat
import sys
import time


def append(path, record):
    if not record.endswith(b'\n') or record.count(b'\n') != 1:
        raise ValueError('expected one complete receipt')
    lock = os.open(path + '.lock', os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError('not a regular receipt store')
            if info.st_size:
                os.lseek(fd, -1, os.SEEK_END)
                if os.read(fd, 1) != b'\n':
                    raise OSError('incomplete receipt requires repair')
            remaining = memoryview(record)
            try:
                while remaining:
                    written = os.write(fd, remaining)
                    if not written:
                        raise OSError('short receipt write')
                    remaining = remaining[written:]
            except OSError:
                # Both writers reject a damaged tail if rollback itself fails.
                os.ftruncate(fd, info.st_size)
                raise
        finally:
            os.close(fd)
    finally:
        os.close(lock)


if __name__ == '__main__':
    try:
        append(sys.argv[1], sys.stdin.buffer.read())
    except (OSError, ValueError):
        sys.exit(1)
