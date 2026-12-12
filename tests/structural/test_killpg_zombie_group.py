"""Group cleanup must survive a group whose only member is an unreaped zombie.

Darwin's killpg returns EPERM, not ESRCH, for such a group. Under load a
leader can exit before the TERM arrives, so cleanup met EPERM and crashed
instead of reaping. On Linux the same signal succeeds, so these tests pass
there unchanged.
"""

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[2] / "scripts"


def _load(name, filename):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve their module through sys.modules
    spec.loader.exec_module(mod)
    return mod


def _zombie_leader():
    """A session leader that has exited and is not yet reaped."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(proc.pid)],
                               capture_output=True, text=True).stdout.strip()
        if state.startswith("Z"):
            return proc
        time.sleep(0.02)
    proc.wait()
    pytest.skip("leader never showed as a zombie")


def test_orchestrate_group_kill_reaps_a_zombie_only_group():
    orc = _load("orchestrate_killpg", "orchestrate.py")
    proc = _zombie_leader()
    orc._kill_process_group(proc, grace=0)
    assert proc.poll() is not None


def test_native_readiness_stop_group_reaps_a_zombie_only_group():
    native = _load("native_readiness_killpg", "native-readiness.py")
    proc = _zombie_leader()
    result = native.stop_group(proc)
    assert proc.returncode is not None
    assert result["group_termination_attempted"] is True


@pytest.mark.parametrize("module,filename", [
    ("orchestrate_killpg", "orchestrate.py"),
    ("native_readiness_killpg", "native-readiness.py"),
])
def test_a_live_member_keeps_eperm_fatal(module, filename, monkeypatch):
    mod = _load(module, filename)
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **_: subprocess.CompletedProcess(
        a, 0, stdout=f"{os.getpid()} S\n", stderr=""))
    assert mod._only_zombies_left(os.getpid()) is False
