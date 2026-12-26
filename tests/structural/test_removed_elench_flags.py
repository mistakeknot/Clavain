"""The Elench launch options are gone: refuse them, but keep reading old records."""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("task_delivery_removed", ROOT / "scripts/task-delivery.py")
delivery = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(delivery)

CASES = [
    ["--elench-decision", "d.json", "hello"],
    ["--elench-decision=d.json", "hello"],
    ["--elench-lane", "shadow", "hello"],
    ["--neon-scan-receipt", "r.json", "hello"],
    ["--neon-scan-receipt=r.json", "hello"],
    ["hello", "--elench-decision", "d.json"],
    ["--", "--elench-decision"],
    ["--name", "--elench-decision", "hello"],
    ["--name=--elench-decision=d.json", "hello"],
]


@pytest.mark.parametrize("args", CASES)
def test_dispatch_refuses_removed_flags_before_launch(args, tmp_path):
    marker = tmp_path / "launched"
    for name in ("codex", "claude", "kimi"):
        fake = tmp_path / name
        fake.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    run = subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), "-C", str(tmp_path), *args],
                         env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 2, run.stderr
    assert "removed_launch_flag" in run.stderr
    assert not marker.exists()


def test_dispatch_allows_text_that_only_mentions_a_removed_flag(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path)}
    run = subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), "--dry-run", "-C", str(tmp_path),
                          "Explain what --elench-decision did"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert "removed_launch_flag" not in run.stderr


@pytest.mark.parametrize("args", CASES)
def test_enrolled_dispatch_refuses_removed_flags(args, monkeypatch):
    monkeypatch.setattr(delivery, "dispatch_environment", dict)
    with pytest.raises(ValueError, match="removed launch flag"):
        delivery.prepare_dispatch([], "made-up", "routine-execution", args)


@pytest.mark.parametrize("kind", ["dispatch-request", "binding", "execution"])
def test_old_records_with_elench_fields_still_validate(kind):
    delivery.validate_elench_metadata(kind, {"elench_decision_digest": "a" * 64, "elench_lane": "primary"})


def test_old_records_keep_their_blinding_check():
    with pytest.raises(ValueError, match="blinding"):
        delivery.validate_elench_metadata("acceptance", {"funes_injection_digest": "a" * 64})
