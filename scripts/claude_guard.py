#!/usr/bin/env python3
"""Host a governed Claude stream with synchronous pre-tool admission.

The Claude Agent SDK initialize protocol attests registration and fail-closed
callback handling. Withhold the prompt until both are confirmed. Keep at most
one unresolved native execution and continue reading completion and denial
frames while other tool admissions wait.
"""

from collections import deque
from contextlib import suppress
import json
import os
import selectors
import signal
import subprocess
import sys
import time
import uuid

from claude_tool_policy import ToolPermissionDenied, ToolPolicy, ToolPolicyError, permission_denied

HOOKS = ("PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionDenied")
WAIT_SECONDS = 120
HOOK_TIMEOUT = 150
INIT_TIMEOUT = 60
MAX_FRAME = 8 << 20
MAX_WAITING = 64
RESULT_TEARDOWN_TIMEOUT = 30


def send(pipe, event):
    pipe.write(json.dumps(event).encode() + b"\n")
    pipe.flush()


def reply(pipe, request_id):
    send(pipe, {"type": "control_response", "response": {
        "subtype": "success", "request_id": request_id, "response": {},
    }})


def stop_group(child):
    with suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGTERM)
    with suppress(subprocess.TimeoutExpired):
        child.wait(timeout=2)
    with suppress(ProcessLookupError):
        os.killpg(child.pid, signal.SIGKILL)
    child.wait(timeout=2)


def supervise(child, prompt, session_id, publish):
    policy = ToolPolicy()
    waiting = deque()
    init_id = str(uuid.uuid4())
    hooks = {hook: [{"hookCallbackIds": [hook], "timeout": HOOK_TIMEOUT, "onFailure": "block"}]
             for hook in HOOKS}
    send(child.stdin, {"type": "control_request", "request_id": init_id,
                       "request": {"subtype": "initialize", "hooks": hooks}})
    init_deadline = time.monotonic() + INIT_TIMEOUT
    initialized = False
    pending = b""
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        while True:
            now = time.monotonic()
            if not initialized and now >= init_deadline:
                raise ValueError("Claude did not attest synchronous tool guards")
            if waiting and now >= waiting[0][2]:
                raise ToolPolicyError("previous tool has no execution completion")
            if not selector.select(0.1):
                if child.poll() is not None:
                    break
                continue
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk:
                break
            lines = (pending + chunk).split(b"\n")
            pending = lines.pop()
            if len(pending) > MAX_FRAME:
                raise ValueError("Claude control frame exceeds limit")
            for line in lines:
                if len(line) > MAX_FRAME:
                    raise ValueError("Claude control frame exceeds limit")
                frame = json.loads(line)
                kind = frame["type"]
                if not initialized:
                    if kind != "control_response":
                        # Keep startup provider errors available for dispatch's classifier.
                        publish(frame)
                        if permission_denied(frame):
                            raise ToolPermissionDenied("native permission denial")
                        continue
                    response = frame["response"]
                    support = response.get("response", {})
                    if (response.get("request_id") != init_id or response.get("subtype") != "success"
                            or support.get("hooks_applied") is not True
                            or support.get("hook_on_failure_supported") is not True):
                        raise ValueError("Claude did not attest synchronous tool guards")
                    initialized = True
                    send(child.stdin, {"type": "user", "session_id": session_id,
                                      "parent_tool_use_id": None,
                                      "message": {"role": "user", "content": prompt}})
                elif kind == "control_request":
                    request = frame["request"]
                    data = request["input"]
                    hook, tool_id = data.get("hook_event_name"), data.get("tool_use_id")
                    if (request.get("subtype") != "hook_callback" or hook not in HOOKS
                            or request.get("callback_id") != hook or data.get("session_id") != session_id
                            or not isinstance(tool_id, str) or not tool_id):
                        raise ToolPolicyError("unexpected tool control request")
                    request_id = frame["request_id"]
                    if hook == "PermissionDenied":
                        raise ToolPermissionDenied("native permission denial")
                    if hook == "PreToolUse":
                        if len(waiting) >= MAX_WAITING:
                            raise ToolPolicyError("too many pending tool requests")
                        policy.validate_request(tool_id, data.get("tool_name"), data.get("tool_input"))
                        waiting.append((request_id, tool_id, time.monotonic() + WAIT_SECONDS))
                    else:
                        policy.complete(tool_id)
                        reply(child.stdin, request_id)
                    if policy.active_tool is None and waiting:
                        request_id, tool_id, deadline = waiting.popleft()
                        if time.monotonic() >= deadline:
                            raise ToolPolicyError("previous tool has no execution completion")
                        policy.admit(tool_id)
                        reply(child.stdin, request_id)
                elif kind.startswith("control_"):
                    raise ToolPolicyError("tool control request was cancelled or invalid")
                else:
                    if permission_denied(frame):
                        raise ToolPermissionDenied("native permission denial")
                    if policy.unconfirmed_error(frame):
                        raise ToolPolicyError("tool error lacks execution completion")
                    if kind == "result":
                        if policy.active_tool is not None or waiting:
                            raise ToolPolicyError("tool result lacks execution completion")
                        publish(frame)
                        child.stdin.close()
                        try:
                            return child.wait(timeout=RESULT_TEARDOWN_TIMEOUT)
                        except subprocess.TimeoutExpired:
                            # The result is already final. The caller stops a
                            # hanging teardown without reclassifying the result.
                            return int(frame.get("is_error") is not False)
                    publish(frame)
    if policy.active_tool is not None or waiting:
        raise ToolPolicyError("tool result lacks execution completion")
    rc = child.wait(timeout=5)
    if rc:
        return rc
    raise ValueError("Claude stream ended without a final result")


class Interrupted(Exception):
    pass


def main():
    command = sys.argv[2:]
    if sys.argv[1:2] != ["--"] or not command:
        return 2
    if "--include-partial-messages" not in command:
        command.append("--include-partial-messages")
    command.extend(["--input-format", "stream-json"])
    if "--session-id" in command:
        session_id = command[command.index("--session-id") + 1]
    else:
        session_id = str(uuid.uuid4())
        command.extend(["--session-id", session_id])
    prompt = sys.stdin.buffer.read().decode("utf-8")
    with open(os.environ.pop("CLAVAIN_CLAUDE_GUARD_EVENTS"), "a", encoding="utf-8",
              opener=lambda path, flags: os.open(path, flags, 0o600)) as capture:
        def publish(frame):
            line = json.dumps(frame, separators=(",", ":"))
            print(line, file=capture, flush=True)
            print(line, flush=True)

        def interrupt(signum, _frame):
            raise Interrupted(signum)

        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, interrupt)
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              start_new_session=True) as child:
            try:
                rc = supervise(child, prompt, session_id, publish)
                return rc if rc >= 0 else 128 - rc
            except ToolPermissionDenied as exc:
                publish({"type": "error", "error": {"code": "permission_denied", "message": str(exc)}})
                return 1
            except ToolPolicyError as exc:
                publish({"type": "error", "error": {"code": "tool_guard_unavailable", "message": str(exc)}})
                return 1
            except Interrupted as exc:
                return 128 + exc.args[0]
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
                publish({"type": "error", "error": {"code": "invalid_request_error",
                                                    "message": "Claude tool-control protocol unavailable"}})
                return 1
            finally:
                for sig in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(sig, signal.SIG_IGN)
                stop_group(child)


if __name__ == "__main__":
    raise SystemExit(main())
