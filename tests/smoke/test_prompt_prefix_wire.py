#!/usr/bin/env python3
"""Zero-API-cost loopback wire verifier for Claude and Codex prompt-prefix stability.

Runs real `claude` (`-p`/`--resume` and persistent `stream-json` with a dynamic
timestamped UserPromptSubmit hook, loading this repo via `--plugin-dir`) and
real `codex` (`exec`/`exec resume` and persistent `app-server`) against local
127.0.0.1 mock servers in isolated temporary directories.

Never copies credentials, never contacts external APIs, and never mutates live
user configuration. Exits 0 only if every consecutive turn keeps its serialized
prompt opening byte-identical according to `prompt_prefix_helpers`.

Usage:
  python3 tests/smoke/test_prompt_prefix_wire.py
  python3 tests/smoke/test_prompt_prefix_wire.py --claude-only
  python3 tests/smoke/test_prompt_prefix_wire.py --codex-only
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import select
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "structural"))
from prompt_prefix_helpers import compare_claude_prefix, compare_codex_prefix  # noqa: E402


class _LineReader:
    """Deadline-bounded line reader over an unbuffered binary pipe fd.

    Avoids TextIOWrapper's internal read-ahead buffer (which can hide already-buffered
    lines from select.select) while guaranteeing reads never block past `deadline`.
    """

    def __init__(self, stream) -> None:
        self._fd = stream.fileno()
        self._buf = bytearray()
        self._eof = False

    def readline(self, deadline: float) -> str | None:
        """Return next UTF-8 line, `""` on EOF, or `None` on timeout."""
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw = bytes(self._buf[: nl + 1])
                del self._buf[: nl + 1]
                return raw.decode("utf-8", errors="replace")
            if self._eof:
                if self._buf:
                    raw = bytes(self._buf)
                    self._buf.clear()
                    return raw.decode("utf-8", errors="replace")
                return ""
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready, _, _ = select.select([self._fd], [], [], remaining)
            if not ready:
                return None
            chunk = os.read(self._fd, 4096)
            if not chunk:
                self._eof = True
                continue
            self._buf.extend(chunk)


def _stop_process(proc: subprocess.Popen) -> None:
    """Close stdin and ensure a child CLI process is terminated before returning."""
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
    except OSError:
        pass
    if proc.poll() is not None:
        return
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _claude_sse(msg_id: str, model: str, blocks: list[dict], stop_reason: str) -> bytes:
    lines = []

    def emit(ev: str, payload: dict) -> None:
        lines.append(f"event: {ev}\ndata: {json.dumps(payload)}\n\n")

    emit(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 100,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                    "output_tokens": 1,
                },
            },
        },
    )
    for idx, blk in enumerate(blocks):
        if blk["type"] == "text":
            emit("content_block_start", {"type": "content_block_start", "index": idx, "content_block": {"type": "text", "text": ""}})
            emit("content_block_delta", {"type": "content_block_delta", "index": idx, "delta": {"type": "text_delta", "text": blk["text"]}})
            emit("content_block_stop", {"type": "content_block_stop", "index": idx})
        elif blk["type"] == "tool_use":
            emit("content_block_start", {"type": "content_block_start", "index": idx, "content_block": {"type": "tool_use", "id": blk["id"], "name": blk["name"], "input": {}}})
            emit("content_block_delta", {"type": "content_block_delta", "index": idx, "delta": {"type": "input_json_delta", "partial_json": json.dumps(blk["input"])}})
            emit("content_block_stop", {"type": "content_block_stop", "index": idx})
    emit("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop_reason, "stop_sequence": None}, "usage": {"output_tokens": 12}})
    emit("message_stop", {"type": "message_stop"})
    return "".join(lines).encode("utf-8")


def _codex_sse(resp_id: str, model: str, output_items: list[dict]) -> bytes:
    lines = []

    def emit(ev: str, payload: dict) -> None:
        lines.append(f"event: {ev}\ndata: {json.dumps(payload)}\n\n")

    base_resp = {
        "id": resp_id,
        "object": "response",
        "created_at": int(time.time()),
        "status": "in_progress",
        "model": model,
        "output": [],
    }
    emit("response.created", {"type": "response.created", "response": base_resp})
    emit("response.in_progress", {"type": "response.in_progress", "response": base_resp})
    for idx, item in enumerate(output_items):
        if item["type"] == "function_call":
            emit("response.output_item.added", {"type": "response.output_item.added", "output_index": idx, "item": {**item, "status": "in_progress"}})
            emit("response.function_call_arguments.done", {"type": "response.function_call_arguments.done", "item_id": item["id"], "output_index": idx, "arguments": item["arguments"]})
            emit("response.output_item.done", {"type": "response.output_item.done", "output_index": idx, "item": {**item, "status": "completed"}})
        elif item["type"] == "message":
            txt = item["content"][0]["text"]
            emit("response.output_item.added", {"type": "response.output_item.added", "output_index": idx, "item": {**item, "status": "in_progress", "content": []}})
            emit("response.content_part.added", {"type": "response.content_part.added", "item_id": item["id"], "output_index": idx, "content_index": 0, "part": {"type": "output_text", "text": "", "annotations": []}})
            emit("response.output_text.delta", {"type": "response.output_text.delta", "item_id": item["id"], "output_index": idx, "content_index": 0, "delta": txt})
            emit("response.output_text.done", {"type": "response.output_text.done", "item_id": item["id"], "output_index": idx, "content_index": 0, "text": txt})
            emit("response.content_part.done", {"type": "response.content_part.done", "item_id": item["id"], "output_index": idx, "content_index": 0, "part": {"type": "output_text", "text": txt, "annotations": []}})
            emit("response.output_item.done", {"type": "response.output_item.done", "output_index": idx, "item": {**item, "status": "completed"}})
    done_resp = {
        **base_resp,
        "status": "completed",
        "output": [{**it, "status": "completed"} for it in output_items],
        "usage": {
            "input_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 900},
            "output_tokens": 20,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 1020,
        },
    }
    emit("response.completed", {"type": "response.completed", "response": done_resp})
    return "".join(lines).encode("utf-8")


class _ReusableServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True


def _run_claude_capture(mode: str, model: str) -> list[str]:
    tmp = Path(tempfile.mkdtemp(prefix="clavain-prefix-claude-"))
    try:
        cfg = tmp / "cfg"
        cfg.mkdir()
        work = tmp / "work"
        work.mkdir()
        sample = work / "note.txt"
        sample.write_text("prefix stability check\n", encoding="utf-8")

        hook = tmp / "dynamic-hook.py"
        hook.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys, time\n"
            "sys.stdin.read()\n"
            "json.dump({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', "
            "'additionalContext': f'hook-ts={time.time_ns()}'}}, sys.stdout)\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        (cfg / "settings.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "UserPromptSubmit": [
                            {"matcher": "", "hooks": [{"type": "command", "command": f"{sys.executable} {hook}"}]}
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (cfg / "CLAUDE.md").write_text("# Test instructions\nKeep opening steady.\n", encoding="utf-8")

        mains: list[dict] = []
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                if self.path.split("?")[0] == "/v1/messages/count_tokens":
                    resp = b'{"input_tokens":100}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                    return

                req_model = body.get("model", model)
                is_main = bool(body.get("tools")) and "haiku" not in req_model.lower()
                with lock:
                    n = len(mains) + 1 if is_main else -1
                    if is_main:
                        mains.append(body)

                if is_main and n == 1:
                    blocks = [{"type": "tool_use", "id": "toolu_wire_01", "name": "Read", "input": {"file_path": str(sample)}}]
                    stop = "tool_use"
                else:
                    blocks = [{"type": "text", "text": f"ok call {n}"}]
                    stop = "end_turn"

                if body.get("stream"):
                    payload = _claude_sse(f"msg_wire_{n:03d}", req_model, blocks, stop)
                    ctype = "text/event-stream"
                else:
                    payload = json.dumps(
                        {
                            "id": f"msg_wire_{n:03d}",
                            "type": "message",
                            "role": "assistant",
                            "model": req_model,
                            "content": blocks,
                            "stop_reason": stop,
                            "stop_sequence": None,
                            "usage": {"input_tokens": 100, "output_tokens": 12},
                        }
                    ).encode("utf-8")
                    ctype = "application/json"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        srv = _ReusableServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            fakehome = tmp / "fakehome"
            fakehome.mkdir()
            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(fakehome),
                "USER": os.environ.get("USER", "tester"),
                "CLAUDE_CONFIG_DIR": str(cfg),
                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
                "ANTHROPIC_API_KEY": "loopback-dummy",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            }

            common = [
                "claude",
                "-p",
                "--model",
                model,
                "--plugin-dir",
                str(REPO_ROOT),
                "--allowedTools",
                "Read",
            ]

            if mode == "resume":
                try:
                    t1 = subprocess.run(
                        [*common, "--output-format", "json", "--", "Read note.txt and reply ok."],
                        cwd=str(work),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=90,
                    )
                except subprocess.TimeoutExpired:
                    return ["claude resume turn 1 timed out after 90s"]
                if t1.returncode != 0:
                    return [f"claude resume turn 1 failed (rc={t1.returncode}): {t1.stderr[:300]}"]
                sid = json.loads(t1.stdout)["session_id"]
                time.sleep(1.5)
                try:
                    t2 = subprocess.run(
                        [*common, "--resume", sid, "--output-format", "json", "--", "Now reply ok again."],
                        cwd=str(work),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=90,
                    )
                except subprocess.TimeoutExpired:
                    return ["claude resume turn 2 timed out after 90s"]
                if t2.returncode != 0:
                    return [f"claude resume turn 2 failed (rc={t2.returncode}): {t2.stderr[:300]}"]
            else:
                proc = subprocess.Popen(
                    [*common, "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"],
                    cwd=str(work),
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                assert proc.stdin and proc.stdout
                reader = _LineReader(proc.stdout)
                try:
                    def wait_result() -> bool:
                        deadline = time.monotonic() + 60.0
                        while True:
                            line = reader.readline(deadline)
                            if line is None or line == "":
                                return False
                            try:
                                if json.loads(line).get("type") == "result":
                                    return True
                            except ValueError:
                                continue

                    proc.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": "Read note.txt and reply ok."}}) + "\n").encode("utf-8"))
                    proc.stdin.flush()
                    ok1 = wait_result()
                    time.sleep(1.5)
                    proc.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": "Now reply ok again."}}) + "\n").encode("utf-8"))
                    proc.stdin.flush()
                    ok2 = wait_result()
                finally:
                    _stop_process(proc)
                if not (ok1 and ok2):
                    return [f"claude stream-json did not complete both turns (ok1={ok1}, ok2={ok2})"]
        finally:
            srv.shutdown()
            srv.server_close()

        if len(mains) < 3:
            return [f"claude {mode}: expected >=3 main calls, captured {len(mains)}"]

        # Confirm the repo's SessionStart hook actually loaded into Call 1's opening.
        if "Clavain startup" not in json.dumps(mains[0]):
            return [f"claude {mode}: expected Clavain SessionStart hook context in Call 1"]

        errors: list[str] = []
        for label, a, b in (
            ("1->2", mains[0], mains[1]),
            ("2->3", mains[1], mains[2]),
            ("1->3", mains[0], mains[2]),
        ):
            for diff in compare_claude_prefix(a, b):
                errors.append(f"claude {mode} ({label}): {diff}")
        return errors
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _find_codex_tool_names(body: dict) -> set[str]:
    names: set[str] = set()
    for t in body.get("tools", []):
        if isinstance(t, dict) and t.get("name"):
            names.add(t["name"])
    for item in body.get("input", []):
        if isinstance(item, dict) and item.get("type") == "additional_tools":
            for ns in item.get("tools", []):
                if isinstance(ns, dict):
                    for st in ns.get("tools", []):
                        if isinstance(st, dict) and st.get("name"):
                            names.add(st["name"])
    return names


def _run_codex_capture(mode: str, model: str) -> list[str]:
    # Prefer ~/.cache (outside /tmp and outside the git worktree) so Codex helper
    # binaries stay executable without ever dirtying the repository.
    cache_base = Path(os.environ.get("CLAVAIN_WIRE_TMPDIR") or (Path.home() / ".cache"))
    cache_base.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="clavain-prefix-codex-", dir=str(cache_base)))
    try:
        chome = tmp / "codex-home"
        chome.mkdir()
        work = tmp / "work"
        work.mkdir()
        (chome / "AGENTS.md").write_text("# Test AGENTS.md\nKeep opening steady.\n", encoding="utf-8")

        captured: list[dict] = []
        lock = threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                with lock:
                    idx = len(captured) + 1
                    captured.append(body)
                req_model = body.get("model", model)
                tool_names = _find_codex_tool_names(body)
                if idx == 1 and "list_agent_models" in tool_names:
                    items = [{"type": "function_call", "id": "fc_wire_01", "call_id": "call_wire_01", "name": "list_agent_models", "arguments": "{}"}]
                else:
                    items = [{"type": "message", "id": f"msg_wire_{idx:03d}", "role": "assistant", "content": [{"type": "output_text", "text": f"ok call {idx}", "annotations": []}]}]
                payload = _codex_sse(f"resp_wire_{idx:03d}", req_model, items)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        srv = _ReusableServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            (chome / "config.toml").write_text(
                f'model = "{model}"\n'
                'model_provider = "localmock"\n'
                "\n"
                "[model_providers.localmock]\n"
                'name = "localmock"\n'
                f'base_url = "http://127.0.0.1:{port}/v1"\n'
                'env_key = "OPENAI_API_KEY"\n'
                'wire_api = "responses"\n',
                encoding="utf-8",
            )

            fakehome = tmp / "fakehome"
            fakehome.mkdir()
            (fakehome / ".agents").mkdir()
            os.symlink(str(REPO_ROOT / "skills"), fakehome / ".agents" / "skills")

            env = {
                "PATH": os.environ["PATH"],
                "HOME": str(fakehome),
                "USER": os.environ.get("USER", "tester"),
                "CODEX_HOME": str(chome),
                "OPENAI_API_KEY": "loopback-dummy",
            }
            base_flags = [
                "-c", "mcp_servers={}",
                "-c", 'sandbox_mode="read-only"',
                "-c", "features.plugins=false",
                "-c", "analytics.enabled=false",
            ]

            if mode == "resume":
                try:
                    t1 = subprocess.run(
                        ["codex", "exec", *base_flags, "--skip-git-repo-check", "--json", "Check models and reply ok."],
                        cwd=str(work),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                except subprocess.TimeoutExpired:
                    return ["codex exec turn 1 timed out after 60s"]
                if t1.returncode != 0:
                    return [f"codex exec turn 1 failed (rc={t1.returncode}): {t1.stderr[:300]}"]
                sid = None
                for line in t1.stdout.splitlines():
                    try:
                        ev = json.loads(line)
                        if ev.get("type") == "thread.started":
                            sid = ev.get("thread_id")
                    except ValueError:
                        continue
                if not sid:
                    return ["codex exec turn 1 emitted no thread_id"]
                time.sleep(1.5)
                try:
                    t2 = subprocess.run(
                        ["codex", "exec", "resume", *base_flags, "--skip-git-repo-check", "--json", sid, "Now reply ok again."],
                        cwd=str(work),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                except subprocess.TimeoutExpired:
                    return ["codex exec resume turn 2 timed out after 60s"]
                if t2.returncode != 0:
                    return [f"codex exec resume turn 2 failed (rc={t2.returncode}): {t2.stderr[:300]}"]
            else:
                proc = subprocess.Popen(
                    ["codex", "app-server", *base_flags],
                    cwd=str(work),
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                assert proc.stdin and proc.stdout
                reader = _LineReader(proc.stdout)
                try:
                    def send_rpc(obj: dict) -> None:
                        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
                        proc.stdin.flush()

                    def read_until(pred, timeout_s: float = 30.0):
                        deadline = time.monotonic() + timeout_s
                        while True:
                            line = reader.readline(deadline)
                            if line is None or line == "":
                                return None
                            try:
                                ev = json.loads(line)
                            except ValueError:
                                continue
                            if pred(ev):
                                return ev

                    send_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "clavain-wire-test", "version": "1.0"}, "capabilities": {"experimentalApi": True}}})
                    read_until(lambda e: e.get("id") == 1)
                    send_rpc({"jsonrpc": "2.0", "method": "initialized", "params": {}})
                    send_rpc({"jsonrpc": "2.0", "id": 2, "method": "thread/start", "params": {"cwd": str(work), "model": model, "approvalPolicy": "never", "sandbox": "read-only"}})
                    th = read_until(lambda e: e.get("id") == 2)
                    tid = ((th or {}).get("result") or {}).get("thread", {}).get("id")
                    if not tid:
                        return ["codex app-server thread/start returned no thread id"]
                    send_rpc({"jsonrpc": "2.0", "id": 3, "method": "turn/start", "params": {"threadId": tid, "input": [{"type": "text", "text": "Check models and reply ok."}]}})
                    ok1 = read_until(lambda e: e.get("method") == "turn/completed") is not None
                    time.sleep(1.5)
                    send_rpc({"jsonrpc": "2.0", "id": 4, "method": "turn/start", "params": {"threadId": tid, "input": [{"type": "text", "text": "Now reply ok again."}]}})
                    ok2 = read_until(lambda e: e.get("method") == "turn/completed") is not None
                finally:
                    _stop_process(proc)
                if not (ok1 and ok2):
                    return [f"codex app-server did not complete both turns (ok1={ok1}, ok2={ok2})"]
        finally:
            srv.shutdown()
            srv.server_close()

        if len(captured) < 3:
            return [f"codex {mode}: expected >=3 calls, captured {len(captured)}"]

        # Confirm AGENTS.md and skills catalog were loaded into Call 1's opening.
        first_blob = json.dumps(captured[0])
        if "Keep opening steady." not in first_blob or "<skills_instructions>" not in first_blob:
            return [f"codex {mode}: expected AGENTS.md and <skills_instructions> in Call 1"]

        errors: list[str] = []
        for label, a, b in (
            ("1->2", captured[0], captured[1]),
            ("2->3", captured[1], captured[2]),
            ("1->3", captured[0], captured[2]),
        ):
            for diff in compare_codex_prefix(a, b):
                errors.append(f"codex {mode} ({label}): {diff}")
        return errors
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Claude & Codex wire prompt-prefix stability.")
    parser.add_argument("--claude-only", action="store_true")
    parser.add_argument("--codex-only", action="store_true")
    parser.add_argument("--claude-model", default="claude-opus-5-6")
    parser.add_argument("--codex-model", default="gpt-6.3-astra")
    args = parser.parse_args(argv)

    run_claude = not args.codex_only
    run_codex = not args.claude_only
    all_errors: list[str] = []

    if run_claude:
        if not shutil.which("claude"):
            all_errors.append("claude CLI not found in PATH")
        else:
            for mode in ("resume", "stream-json"):
                errs = _run_claude_capture(mode, args.claude_model)
                print(f"claude {mode}: {'PASS' if not errs else 'FAIL'}")
                all_errors.extend(errs)

    if run_codex:
        if not shutil.which("codex"):
            all_errors.append("codex CLI not found in PATH")
        else:
            for mode in ("resume", "app-server"):
                errs = _run_codex_capture(mode, args.codex_model)
                print(f"codex {mode}: {'PASS' if not errs else 'FAIL'}")
                all_errors.extend(errs)

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
