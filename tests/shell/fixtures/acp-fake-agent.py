#!/usr/bin/env python3
"""Offline stand-in for `agy acp`: speaks ACP on stdio, never touches a network or model.

CLAVAIN_ACP_FAKE_MODE selects the behaviour, CLAVAIN_ACP_FAKE_LOG a directory
for what the agent saw. Modes: ok, hang, bad-stop, empty, no-verdict-gap,
perm-probe (asks permission for several commands and logs each decision),
die (exits after the prompt arrives), malformed.
"""
import json
import os
import sys
import time

mode = os.environ.get("CLAVAIN_ACP_FAKE_MODE", "ok")
log = os.environ.get("CLAVAIN_ACP_FAKE_LOG", "")


def note(name, value):
    if log:
        with open(os.path.join(log, name), "a") as handle:
            handle.write(value if isinstance(value, str) else json.dumps(value, sort_keys=True))
            handle.write("\n")


def send(obj):
    print(json.dumps(obj), flush=True)


def update(update_kind, **fields):
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": "s1", "update": {"sessionUpdate": update_kind, **fields}}})


def chunk(text):
    update("agent_message_chunk", content={"type": "text", "text": text})


def read():
    line = sys.stdin.readline()
    return json.loads(line) if line else None


note("argv", sys.argv[1:])
note("pid", str(os.getpid()))
note("env", sorted(os.environ))
while True:
    msg = read()
    if msg is None:
        break
    method, rid = msg.get("method"), msg.get("id")
    if method == "initialize":
        note("initialize", msg["params"])
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        note("session_new", msg["params"])
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s1"}})
    elif method == "session/prompt":
        note("prompt", msg["params"]["prompt"][0]["text"])
        if mode == "die":
            sys.exit(3)
        if mode == "hang":
            time.sleep(300)
        if mode == "malformed":
            print("not json", flush=True)
            continue
        update("agent_thought_chunk", content={"type": "text", "text": "private reasoning"})
        if mode == "perm-probe":
            for index, command in enumerate(json.loads(os.environ["CLAVAIN_ACP_FAKE_COMMANDS"])):
                send({"jsonrpc": "2.0", "id": 100 + index, "method": "session/request_permission",
                      "params": {"sessionId": "s1",
                                 "toolCall": {"toolCallId": f"t{index}", "rawInput": {"command": command}},
                                 "options": [{"optionId": "always", "kind": "allow_always", "name": "Always"},
                                             {"optionId": "yes", "kind": "allow_once", "name": "Yes"},
                                             {"optionId": "no", "kind": "reject_once", "name": "No"}]}})
                answer = read()
                note("decisions", {"command": command, "answer": answer.get("result")})
            send({"jsonrpc": "2.0", "id": 200, "method": "fs/read_text_file", "params": {"path": "/etc/passwd"}})
            note("fs_answer", read())
        if mode == "empty":
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            continue
        chunk("Reading the change.")
        update("tool_call", toolCallId="t9", title="grep", kind="search")
        if mode == "no-verdict-gap":
            chunk("Findings: none\nVERDICT: PASS\n")
        else:
            chunk("Findings: none\n\nVERDICT: " + os.environ.get("CLAVAIN_ACP_FAKE_VERDICT", "PASS") + "\n")
        send({"jsonrpc": "2.0", "id": rid,
              "result": {"stopReason": "refusal" if mode == "bad-stop" else "end_turn"}})
