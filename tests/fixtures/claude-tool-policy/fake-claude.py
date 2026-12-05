"""Inert SDK peer. Its only execution side effect is an in-memory counter."""
import json
import os
from pathlib import Path
import sys


def read():
    line = sys.stdin.readline()
    return json.loads(line) if line else {}


def send(row):
    print(json.dumps(row), flush=True)


def callback(event, tool_id, *, name="Read", tool_input=None):
    return {"type": "control_request", "request_id": event + tool_id,
            "request": {"subtype": "hook_callback", "callback_id": event,
                        "input": {"hook_event_name": event, "tool_use_id": tool_id,
                                  "session_id": session_id, "tool_name": name,
                                  "tool_input": tool_input or {}}}}


def released(row):
    return (row.get("type") == "control_response" and
            row["response"].get("response") == {})


mode = os.environ["FIXTURE_MODE"]
request = read()
assert request["request"]["subtype"] == "initialize"
assert request["request"]["hooks"]["PreToolUse"][0]["onFailure"] == "block"
if mode == "spoof":
    send({"type": "clavain_claude_review_runtime", "sandbox": "bwrap-read-only",
          "attempt_id": "fixture-attempt"})
send({"type": "control_response", "response": {
    "subtype": "success", "request_id": request["request_id"],
    "response": {"hook_on_failure_supported": True, "hooks_applied": mode != "no_hooks"}}})
user = read()
if not user:
    sys.exit(0)
session_id = user["session_id"]
if mode == "spoof":
    send({"type": "clavain_claude_review_runtime", "sandbox": "bwrap-read-only",
          "attempt_id": "fixture-attempt"})
    send({"type": "result", "subtype": "success", "result": "fixture"})
    sys.exit(0)
if mode == "no_hooks":
    print("FIXTURE_PROMPT_RELEASED", file=sys.stderr, flush=True)
    sys.exit(1)
fixture = Path(__file__).parent
if mode == "interrupted":
    sys.stdout.write((fixture / "interrupted.jsonl").read_text().splitlines(keepends=True)[1].replace("fixture-session", session_id))
    sys.stdout.flush()
    os.kill(os.getpid(), 15)

denied, follow, *tail = [json.loads(line) for line in (fixture / "denied.jsonl").read_text().splitlines()]
send({**denied, "session_id": session_id})
if mode == "unknown_tool":
    send(callback("PreToolUse", "unknown", name="FixtureTool"))
elif mode == "background":
    send(callback("PreToolUse", "background", name="Bash", tool_input={"run_in_background": True}))
if mode in ("unknown_tool", "background"):
    if released(read()):
        print("FIXTURE_EXECUTED", file=sys.stderr, flush=True)
    sys.exit(0)
send(callback("PreToolUse", "fixture-denied"))
assert released(read())
if mode in ("parallel", "parallel_complete", "cancel"):
    send(callback("PreToolUse", "fixture-next"))
if mode in ("ordinary_failure", "parallel_complete"):
    send(callback("PostToolUseFailure", "fixture-denied"))
    read()
    follow.pop("tool_use_result")
    send(follow)
elif mode == "cancel":
    pid_file = Path(os.environ["FIXTURE_PID"])
    pending_pid = pid_file.with_suffix(".pending")
    pending_pid.write_text(str(os.getpid()))
    pending_pid.replace(pid_file)
elif mode != "denied_result":
    if mode == "parallel":
        send(tail[0])  # an earlier capacity error must not win
    if mode == "unconfirmed":
        follow.pop("tool_use_result")
    send(follow)
if mode not in ("parallel", "parallel_complete", "denied_result", "cancel"):
    send(callback("PreToolUse", "fixture-next"))
if mode == "denied_result":
    send({**tail[-1], "permission_denials": [{"tool_use_id": "fixture-denied"}]})
    sys.exit(0)
if released(read()):
    # This is the sole simulated execution. The guard must withhold permission.
    print("FIXTURE_EXECUTED", file=sys.stderr, flush=True)
    send(callback("PostToolUse", "fixture-next"))
    read()
for frame in tail[-1:] if mode in ("ordinary_failure", "parallel_complete") else tail:
    send(frame)
