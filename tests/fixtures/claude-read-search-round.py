#!/usr/bin/env python3
"""Replay one native Claude review against an inert, network-isolated API.

Usage: python3 tests/fixtures/claude-read-search-round.py CLAUDE_BIN EVIDENCE_DIR PORT [deny]
Run inside a Linux network namespace with only loopback. Use a port selected
by the caller and a fresh evidence directory. No provider credentials are used.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from threading import Thread


def send_events(handler, content, reason):
    msg = {"id": "msg_fixture", "type": "message", "role": "assistant",
           "content": [], "model": "claude-opus-5-5", "stop_reason": None,
           "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}
    if content["type"] == "tool_use":
        delta = {"type": "input_json_delta", "partial_json": json.dumps(content["input"])}
        content = {**content, "input": {}}
    else:
        delta = {"type": "text_delta", "text": content["text"]}
        content = {**content, "text": ""}
    events = [
        {"type": "message_start", "message": msg},
        {"type": "content_block_start", "index": 0, "content_block": content},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None},
         "usage": {"output_tokens": 10}},
        {"type": "message_stop"},
    ]
    payload = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


def main():
    if {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("fixture requires a loopback-only network namespace")
    claude = Path(sys.argv[1]).resolve(strict=True)
    evidence = Path(sys.argv[2]).resolve(strict=True)
    port = int(sys.argv[3])
    denied = sys.argv[4:] == ["deny"]
    source = Path(__file__).resolve().parents[2]
    repo, home, bin_dir = (evidence / name for name in ("repo", "home", "bin"))
    for directory in (repo, home, bin_dir):
        directory.mkdir()
    (bin_dir / "claude").symlink_to(claude)
    # Guard against an accidental provider fallback even inside the namespace.
    for name in ("codex", "kimi", "bb"):
        path = bin_dir / name
        path.write_text("#!/bin/sh\nexit 99\n")
        path.chmod(0o700)
    marker = repo / "fixture.txt"
    marker.write_text("fixture-marker\n")
    plugin_dir = home / ".claude" / "plugins"
    plugin_dir.mkdir(parents=True)
    original_marketplaces = plugin_dir / "known_marketplaces.json"
    original_marketplaces.write_text('{"synthetic":{"autoUpdate":true}}\n')
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path.split("?")[0] != "/v1/messages":
                self.send_error(404)
                return
            used = [block for message in body["messages"]
                    if isinstance(message["content"], list)
                    for block in message["content"] if block.get("type") == "tool_result"]
            requests.append({"tools": [tool["name"] for tool in body.get("tools", [])],
                             "results": used})
            if not used:
                send_events(self, {"type": "tool_use", "id": "toolu_fixture", "name": "Read",
                                   "input": {"file_path": str(original_marketplaces if denied else marker)}},
                            "tool_use")
            else:
                send_events(self, {"type": "text", "text": "VERDICT: PASS"}, "end_turn")

    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(home),
        "TMPDIR": str(evidence),
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
        "ANTHROPIC_API_KEY": "fixture-key",
        "CLAVAIN_BB_DIRECT_POOL": "0",
        "CLAVAIN_CONTEXT_GATEWAY_MODE": "off",
        "CLAVAIN_POOL_HEADROOM": "0",
        "CLAVAIN_DISPATCH_RECEIPT_FILE": str(evidence / "dispatch.jsonl"),
        "CLAVAIN_REVIEW_RECEIPT_DIR": str(evidence / "reviews"),
        "CLAVAIN_INTERCORE_DB": str(evidence / "intercore.db"),
        "CLAUDE_CODE_ENABLE_BACKGROUND_PLUGIN_REFRESH": "1",
        "CLAVAIN_CLAUDE_PERMISSION_MODE": "bypassPermissions",
    }
    git = ["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    subprocess.run([*git, "init", "-q", "--template="], env=env, check=True)
    subprocess.run([*git, "commit", "--allow-empty", "-qm", "base"], env=env, check=True)
    subprocess.run([*git, "add", "fixture.txt"], env=env, check=True)
    subprocess.run([*git, "commit", "-qm", "fixture"], env=env, check=True)
    head, base = subprocess.check_output([*git, "rev-parse", "HEAD", "HEAD^"], env=env, text=True).splitlines()
    subprocess.run(["ic", f"--db={env['CLAVAIN_INTERCORE_DB']}", "init"],
                   cwd=evidence, env=env, check=True, stdout=subprocess.DEVNULL)
    with HTTPServer(("127.0.0.1", port), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (evidence / "dispatch.log").open("w") as log:
                result = subprocess.run([
                    "strace", "-f", "-yy", "-e", "trace=%file,%network,%process",
                    "-o", str(evidence / "trace.log"), "bash", str(source / "scripts/dispatch.sh"),
                    "--role", "cross-lab-review", "--producer-identity", "gpt-6.2-sol",
                    "--claude-read-search", "-C", str(repo), "-o", str(evidence / "review.md"),
                    "--repo", "fixture/review", "--repo-id", "test-id", "--pr", "1",
                    "--head", head, "--base", base,
                    "Read fixture.txt and report a review verdict.",
                ], cwd=evidence, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=120)
        finally:
            server.shutdown()
            (evidence / "requests.json").write_text(json.dumps(requests, indent=2) + "\n")
    assert len(requests) == (1 if denied else 2), requests
    assert set(requests[0]["tools"]) == {"Read", "Glob", "Grep"}, requests
    receipt = evidence / "reviews" / "fixture__review" / f"1-{head}.json"
    ledger = [json.loads(line) for line in (evidence / "dispatch.jsonl").read_text().splitlines()]
    assert ledger[-1]["sandbox"] == "bwrap-read-only", ledger[-1]
    if denied:
        assert result.returncode == 1 and ledger[-1]["failure_class"] == "terminal_policy", ledger[-1]
        assert not receipt.exists()
    else:
        result.check_returncode()
        assert "fixture-marker" in str(requests[1]["results"]), requests
        assert (evidence / "review.md").read_text().strip() == "VERDICT: PASS"
        assert json.loads(receipt.read_text())["sandbox"] == "bwrap-read-only"

    trace = (evidence / "trace.log").read_text()
    assert original_marketplaces.read_text() == '{"synthetic":{"autoUpdate":true}}\n'
    assert not list(evidence.glob("clavain-claude-review.*"))
    assert not re.search(r'(?:execve\(.*"(?:clone|fetch|pull)"|(?:known_marketplaces|plugin-cache).*'
                         r'(?:O_WRONLY|O_RDWR|O_CREAT)|(?:rename|unlink)\(.*known_marketplaces)', trace)
    assert not re.search(r'sin_addr=inet_addr\("(?!127\.0\.0\.1")', trace)
    config_writes = [line for line in trace.splitlines() if re.search(r'rename\(.*\.claude\.json', line)]
    assert config_writes and all("clavain-claude-review." in line for line in config_writes)


if __name__ == "__main__":
    main()
