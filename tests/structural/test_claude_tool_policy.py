"""Exercise governed tool admission over a wholly inert control stream."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures/claude-tool-policy"


@pytest.mark.parametrize("mode", ["denied", "parallel", "ordinary_failure", "parallel_complete", "no_hooks",
                                  "interrupted", "unknown_tool", "background", "denied_result", "unconfirmed",
                                  "spoof"])
def test_inert_claude_transport(mode, tmp_path):
    capture = tmp_path / "events.jsonl"
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts/claude_guard.py"), "--",
         sys.executable, str(FIXTURES / "fake-claude.py"), "--session-id", "fixture-session"],
        input="fixture prompt", text=True, capture_output=True, timeout=10,
        env={**os.environ, "FIXTURE_MODE": mode, "CLAVAIN_CLAUDE_GUARD_EVENTS": str(capture)},
    )
    events = [json.loads(line) for line in capture.read_text().splitlines()]
    assert not any(event.get("type") == "clavain_claude_review_runtime" for event in events)
    if mode == "spoof":
        assert run.returncode == 0
        assert [event["type"] for event in events] == ["result"]
        return
    if mode in ("ordinary_failure", "parallel_complete"):
        assert run.returncode == 0
        assert run.stderr.count("FIXTURE_EXECUTED") == 1
    else:
        assert run.returncode != 0
        assert "FIXTURE_EXECUTED" not in run.stderr
        assert not any(e.get("type") == "result" for e in events)
    if mode in ("denied", "parallel", "unknown_tool", "background", "denied_result"):
        assert events[-1]["error"]["code"] == "permission_denied"
    if mode == "no_hooks":
        assert "FIXTURE_PROMPT_RELEASED" not in run.stderr
    if mode == "unconfirmed":
        assert events[-1]["error"]["code"] == "tool_guard_unavailable"
    if mode == "interrupted":
        result = subprocess.check_output(
            [sys.executable, str(ROOT / "scripts/claude_observed_model.py"), str(capture),
             "--requested-model", "claude-sonnet-5-5"], text=True,
        )
        observed = json.loads(result)
        assert observed["observed_model"] == "claude-opus-5-5"
        assert observed["observed_model_matches_requested"] is False
        assert observed["observed_request_evidence_complete"] is False
        assert observed["observed_requests"] == [{"message_id": "msg_fixture_1", "model": "claude-opus-5-5"}]


@pytest.mark.parametrize("extra, expected_reason", [
    ({"id": "msg_fixture_2", "model": "claude-sonnet-5-5"}, "multiple observed request models"),
    ({"id": "msg_fixture_2"}, "missing, conflicting or unsupported request model evidence"),
    ({"id": "msg_fixture_2", "model": "claude-unsupported"}, "missing, conflicting or unsupported request model evidence"),
    ({"id": "msg_fixture_1", "model": "claude-sonnet-5-5"}, "missing, conflicting or unsupported request model evidence"),
])
def test_request_receipt_handles_mixed_missing_and_conflicting_identity(tmp_path, extra, expected_reason):
    capture = tmp_path / "events.jsonl"
    lines = (FIXTURES / "interrupted.jsonl").read_text().splitlines()
    lines[-1] = json.dumps({"type": "assistant", "session_id": "fixture-session", "message": extra})
    capture.write_text("\n".join(lines) + "\n")
    observed = json.loads(subprocess.check_output(
        [sys.executable, str(ROOT / "scripts/claude_observed_model.py"), str(capture)], text=True,
    ))
    assert observed["observed_model"] == "unknown"
    assert observed["observed_reason"] == expected_reason
    assert observed["observed_model_matches_requested"] is None
    assert observed["observed_request_count"] == (1 if extra["id"] == "msg_fixture_1" else 2)


@pytest.mark.parametrize("mode", ["parallel", "interrupted", "cancel"])
def test_governed_dispatch_receipt_without_live_provider(mode, tmp_path):
    path = tmp_path / "bin"
    path.mkdir()
    for name, body in {
        "claude": f'exec {sys.executable} "{FIXTURES / "fake-claude.py"}" "$@"',
        "codex": 'printf "UNEXPECTED_FALLBACK\\n" >&2; exit 1',
        "ic": "exit 0",
        "bb": "exit 1",
    }.items():
        entry = path / name
        entry.write_text("#!/bin/bash\n" + body + "\n")
        entry.chmod(0o700)
    policy = ROOT / "config/routing.yaml"
    from hashlib import sha256
    route = json.dumps({"policy_hash": sha256(policy.read_bytes()).hexdigest()})
    output = tmp_path / "out.md"
    receipts = tmp_path / "dispatch.jsonl"
    pid_file = tmp_path / "fake-provider.pid"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("CLAVAIN_", "BB_", "CLAUDE_"))}
    env.update(PATH=f"{path}:{os.environ['PATH']}", FIXTURE_MODE=mode,
               CLAVAIN_BB_DIRECT_POOL="0", CLAVAIN_CONTEXT_GATEWAY_MODE="off",
               CLAVAIN_DISPATCH_RECEIPT_FILE=str(receipts), FIXTURE_PID=str(pid_file))
    cmd = ["bash", str(ROOT / "scripts/dispatch.sh"), "--role", "validation", "--role-resolved",
           "--resolved-profile-ref", "fixture", "--resolved-profile-json", '{"profile_ref":"fixture"}',
           "--resolved-route-json", route, "--producer-identity", "fixture-model", "--to", "claude",
           "--model", "claude-sonnet-5-5", "-o", str(output), "-C", str(tmp_path), "inert fixture"]
    if mode == "cancel":
        with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and proc.poll() is None and not pid_file.exists():
                    time.sleep(0.05)
                provider_pid = int(pid_file.read_text())
                os.kill(provider_pid, 0)
                proc.send_signal(signal.SIGTERM)
                stdout, stderr = proc.communicate(timeout=10)
                run = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
                assert run.returncode == 143
                with pytest.raises(ProcessLookupError):
                    os.kill(provider_pid, 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
    else:
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=20)
    assert run.returncode != 0, run.stderr
    assert "FIXTURE_EXECUTED" not in run.stderr
    receipt, = [json.loads(line) for line in receipts.read_text().splitlines()]
    assert receipt["outcome"] == "failed"
    assert receipt["observed_model"] == "claude-opus-5-5"
    assert not receipt["observed_model_matches_requested"]
    assert not receipt["observed_request_evidence_complete"]
    assert len(receipt["observed_requests"]) == 1
    assert receipt["tokens_in"] is None and receipt["tokens_out"] is None
    assert receipt.get("verdict_class") not in {"PASS", "FAIL"}
    assert "STATUS: error" in output.with_suffix(".md.verdict").read_text()
    if mode == "parallel":
        assert receipt["failure_class"] == "terminal_policy"
