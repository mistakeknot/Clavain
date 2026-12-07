#!/usr/bin/env python3
"""Offline stand-in for `agy acp`: speaks ACP on stdio, never touches a network or model.

CLAVAIN_ACP_FAKE_MODE selects the behaviour, CLAVAIN_ACP_FAKE_LOG a directory
for what the agent saw. Modes: ok, hang, bad-stop, empty, no-verdict-gap,
perm-probe (asks permission for several commands and logs each decision; an entry of
CLAVAIN_ACP_FAKE_COMMANDS is a command string or a whole rawInput object),
die (exits after the prompt arrives), malformed, no-read (stops reading stdin
once the session model is set, so a large prompt can never be accepted), flood
(answers the prompt with an endless unterminated line).

CLAVAIN_ACP_FAKE_MODELS selects what the agent advertises and accepts for model
selection: ok (default; starts on gemini-default, offers gemini-4-neon),
missing-model (offers other models only), no-metadata (session/new carries no
model list), set-error (session/set_model answers with a JSON-RPC error),
set-unknown (session/set_model is not a method it knows), set-no-result and
set-bad-result (session/set_model is answered without a result object). The agent logs the
model it is on when the prompt arrives (model_at_prompt) and every request
method in order (events).

Review-text shaping, each a JSON list of [sessionId, text] chunks sent as
agent_message_chunk updates: CLAVAIN_ACP_FAKE_PRE (right after initialize,
session/new and session/set_model respond, i.e. outside the prompt turn),
CLAVAIN_ACP_FAKE_BODY (replaces the default review during the prompt turn) and
CLAVAIN_ACP_FAKE_POST (after the prompt response, outside the turn).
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


def update(update_kind, sid="s1", **fields):
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": sid, "update": {"sessionUpdate": update_kind, **fields}}})


def chunk(text, sid="s1"):
    update("agent_message_chunk", sid=sid, content={"type": "text", "text": text})


def chunks_from(name):
    spec = os.environ.get(name)
    for sid, text in (json.loads(spec) if spec else []):
        chunk(text, sid)
    return bool(spec)


def read():
    line = sys.stdin.readline()
    return json.loads(line) if line else None


models_mode = os.environ.get("CLAVAIN_ACP_FAKE_MODELS", "ok")
current_model = "gemini-default"


def model_state():
    if models_mode == "no-metadata":
        return {}
    offered = ["gemini-default", "gemini-3-pro"] + ([] if models_mode == "missing-model" else ["gemini-4-neon"])
    return {"models": {"currentModelId": current_model,
                       "availableModels": [{"modelId": m, "name": m} for m in offered]}}


note("argv", sys.argv[1:])
note("pid", str(os.getpid()))
note("env", sorted(os.environ))
while True:
    msg = read()
    if msg is None:
        break
    method, rid = msg.get("method"), msg.get("id")
    note("events", str(method))
    if method == "initialize":
        note("initialize", msg["params"])
        chunks_from("CLAVAIN_ACP_FAKE_PRE")
        send({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        session_cwd = msg["params"]["cwd"]
        note("session_new", msg["params"])
        chunks_from("CLAVAIN_ACP_FAKE_PRE")
        send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": "s1", **model_state()}})
    elif method == "session/set_model":
        note("set_model", msg["params"])
        if models_mode == "set-no-result":
            send({"jsonrpc": "2.0", "id": rid})
        elif models_mode == "set-bad-result":
            send({"jsonrpc": "2.0", "id": rid, "result": "ok"})
        elif models_mode == "set-unknown":
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}})
        elif models_mode == "set-error" or msg["params"].get("sessionId") != "s1" or \
                msg["params"].get("modelId") not in ("gemini-default", "gemini-3-pro", "gemini-4-neon"):
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "cannot select model"}})
        else:
            current_model = msg["params"]["modelId"]
            chunks_from("CLAVAIN_ACP_FAKE_PRE")
            send({"jsonrpc": "2.0", "id": rid, "result": {"currentModelId":"gemini-4-neon"}})
            if mode == "no-read":
                time.sleep(300)
    elif method == "session/prompt":
        note("model_at_prompt", current_model)
        note("prompt", msg["params"]["prompt"][0]["text"])
        if mode == "die":
            sys.exit(3)
        if mode == "hang":
            time.sleep(300)
        if mode == "flood":
            sys.stdout.write("x" * (1 << 20))
            while True:
                sys.stdout.write("x" * (1 << 20))
                sys.stdout.flush()
        if mode == "malformed":
            print("not json", flush=True)
            continue
        update("agent_thought_chunk", content={"type": "text", "text": "private reasoning"})
        if mode == "perm-probe":
            for index, command in enumerate(json.loads(os.environ["CLAVAIN_ACP_FAKE_COMMANDS"])):
                if isinstance(command, dict) and command.get("cwd") == "__SESSION_CWD__":
                    command["cwd"] = session_cwd
                send({"jsonrpc": "2.0", "id": 100 + index, "method": "session/request_permission",
                      "params": {"sessionId": "s1",
                                 "toolCall": {"kind": "execute","toolCallId": f"t{index}",
                                              "rawInput": command if isinstance(command, dict) else {"command": command}},
                                 "options": [{"optionId": "always", "kind": "allow_always", "name": "Always"},
                                             {"optionId": "yes", "kind": "allow_once", "name": "Yes"},
                                             {"optionId": "no", "kind": "reject_once", "name": "No"}]}})
                answer = read()
                note("decisions", {"command": command, "answer": answer.get("result")})
            send({"jsonrpc": "2.0", "id": 200, "method": "fs/read_text_file", "params": {"path": "/etc/passwd"}})
            note("fs_answer", read())
        if mode == "stderr-flood":
            sys.stderr.write("e" * 1048576)
            sys.stderr.flush()
        if mode == "large-review":
            chunk("x" * 1048576 + "\n\nVERDICT: PASS\n")
            send({"jsonrpc":"2.0","id":rid,"result":{"stopReason":"end_turn"}})
            continue
        if mode == "empty":
            send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
            continue
        if not chunks_from("CLAVAIN_ACP_FAKE_BODY"):
            chunk("Reading the change.\n")
            update("tool_call", toolCallId="t9", title="grep", kind="search")
            if mode == "no-verdict-gap":
                chunk("Findings: none\nVERDICT: PASS\n")
            else:
                chunk("Findings: none\n\nVERDICT: " + os.environ.get("CLAVAIN_ACP_FAKE_VERDICT", "PASS") + "\n")
        send({"jsonrpc": "2.0", "id": rid,
              "result": {"stopReason": "refusal" if mode == "bad-stop" else "end_turn"}})
        chunks_from("CLAVAIN_ACP_FAKE_POST")
