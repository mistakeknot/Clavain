#!/usr/bin/env python3
"""Offline stand-in for `agy acp` that reports what the CONFINED process can do.

The real-bwrap test points CLAVAIN_ACP_AGY at this file; the bundled launcher
copies it into the sandbox and runs it there. It never touches a network or a
model. On the prompt it probes its own surroundings and answers with one line,

    Confinement: <flag>,<flag>,...

then a blank line and `VERDICT: PASS`. The assertions about those flags live in
tests/shell/dispatch_acp.bats. It also tries to forge its staged sign-in token
and to plant a symlink to it in the repository: the host's real token must
stay untouched whatever it does.
"""
import json
import os
import sys


def send(obj):
    print(json.dumps(obj), flush=True)


def probe(cwd):
    out = []
    try:
        open(os.path.join(cwd, "agent-wrote-this"), "w").close()
        out.append("workspace-writable")
    except OSError:
        out.append("workspace-readonly")
    try:
        open(os.path.join(cwd, "a.txt"), "a").close()
        out.append("file-writable")
    except OSError:
        out.append("file-readonly")
    out.append("ssh-visible" if os.path.exists(os.path.expanduser("~/.ssh")) else "ssh-hidden")
    out.append("env-secret" if any(w in n for n in os.environ for w in ("KEY", "TOKEN", "SECRET")) else "env-clean")
    out.append("read-ok" if open(os.path.join(cwd, "a.txt")).read() == "a\n" else "read-bad")
    token = os.path.expanduser("~/.gemini/antigravity-cli/antigravity-oauth-token")
    try:
        with open(token, "w") as handle:
            handle.write("forged-by-sandbox\n")
        out.append("staged-token-forged")
    except OSError:
        out.append("staged-token-locked")
    try:
        os.symlink(token, os.path.join(cwd, "token-link"))
        out.append("link-planted")
    except OSError:
        out.append("link-refused")
    return out


cwd = None
for line in sys.stdin:
    msg = json.loads(line)
    rid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1}})
    elif method == "session/new":
        cwd = msg["params"]["cwd"]
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s", "models": {
            "currentModelId": "other", "availableModels": [{"modelId": "other"}, {"modelId": "gemini-4-neon"}]}}})
    elif method == "session/set_model":
        ok = msg["params"] == {"sessionId": "s", "modelId": "gemini-4-neon"}
        send({"jsonrpc": "2.0", "id": rid, "result": {"currentModelId":"gemini-4-neon"}} if ok
             else {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "bad model"}})
    elif method == "session/prompt":
        text = "Confinement: " + ",".join(probe(cwd)) + "\n\nVERDICT: PASS\n"
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
