#!/usr/bin/env bash
# lib-flock.sh: util-linux flock(1) fallback for hosts that lack it (macOS).
#
# Without flock, dispatch writes no run receipts (lib-dispatch-audit.sh), review
# receipts fail (lib-review-receipt.sh) and hold/submit refuses, so on a Mac
# the review-round budget and model attribution silently record nothing.
#
# Sourcing this defines `flock` as a shell function only when no flock command
# exists, so `command -v flock` succeeds and existing call sites run unchanged.
# It supports the descriptor form every call site uses:
#     flock [-n] [-w SECONDS] [-E CODE] [-u] FD
# The lock is taken by a short-lived python3 process on the inherited
# descriptor. flock(2) locks belong to the open file description, which the
# shell still holds after the helper exits, so the lock stays held until the
# shell closes FD or runs `flock -u FD`: the same reason util-linux `flock FD`
# works. Exit status: 0 locked/unlocked, 1 (or CODE) on conflict or timeout,
# 64 on a usage error.

_clavain_flock_py() {
    python3 -I -c '
import errno, fcntl, sys, time
args = sys.argv[1:]
nonblock, unlock, wait, conflict = False, False, None, 1
try:
    while len(args) > 1:
        a = args.pop(0)
        if a in ("-n", "--nb", "--nonblock"): nonblock = True
        elif a in ("-u", "--unlock"): unlock = True
        elif a in ("-x", "-e", "--exclusive"): pass
        elif a in ("-w", "--wait", "--timeout"): wait = float(args.pop(0))
        elif a in ("-E", "--conflict-exit-code"): conflict = int(args.pop(0))
        else: raise ValueError(a)
    fd = int(args[0])
except (ValueError, IndexError):
    sys.stderr.write("flock (clavain fallback): usage: flock [-n] [-w s] [-E code] [-u] FD\n")
    sys.exit(64)
try:
    if unlock:
        fcntl.flock(fd, fcntl.LOCK_UN); sys.exit(0)
    if not nonblock and wait is None:
        fcntl.flock(fd, fcntl.LOCK_EX); sys.exit(0)
    deadline = time.monotonic() + (wait or 0)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); sys.exit(0)
        except OSError as e:
            if e.errno not in (errno.EWOULDBLOCK, errno.EAGAIN): raise
            if nonblock or time.monotonic() >= deadline: sys.exit(conflict)
            time.sleep(0.05)
except OSError as e:
    sys.stderr.write("flock (clavain fallback): %s\n" % e.strerror)
    sys.exit(1)
' "$@"
}

# CLAVAIN_FLOCK_FALLBACK=0 leaves flock undefined, so callers that require a
# lock refuse exactly as they would with no lock primitive at all.
if [[ "${CLAVAIN_FLOCK_FALLBACK:-1}" != 0 ]] && ! command -v flock >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
    flock() { _clavain_flock_py "$@"; }
fi
