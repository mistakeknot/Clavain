"""Offline prompt-opening stability checks for Clavain's local content producers.

Runs each shipped opening producer twice via plain `subprocess.run` with
distinct `PYTHONHASHSEED` values (1 vs 2) separated by a clock-second tick
(1.1 s), using a temporary home and `0700` state directory, and compares raw
stdout bytes before decoding:
- `scripts/startup.py render` and `hooks/session-start.sh` (explicit SessionStart stdin)
- `scripts/sync-agent-instructions.py --render --portable-policy` (`claude` and `codex`)
- `scripts/gen-catalog.py` `build_expected_files(ROOT)[CATALOG_PATH]`
- `hooks/context-gateway.sh` (`claude` and `codex`, default off path)

What this test no longer checks: leftover child processes on timeout and its
own isolation machinery. It also does not run live Claude/Codex CLIs, inspect
wire request framing, or measure provider prompt-cache behavior.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SESSION_ID = "sess-prefix-stability-01"
SESSION_PAYLOAD = json.dumps({"session_id": SESSION_ID, "source": "startup"}).encode("utf-8")
ALLOWED_ENV = ("PATH", "LANG", "LC_ALL")
TIMEOUT_SECONDS = 30

_CATALOG_SNIPPET = (
    "import importlib.util, sys; from pathlib import Path; "
    "spec = importlib.util.spec_from_file_location('gen_catalog', sys.argv[1]); "
    "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
    "expected = mod.build_expected_files(Path(sys.argv[2])); "
    "sys.stdout.buffer.write(expected[mod.CATALOG_PATH].encode('utf-8'))"
)


def _setup_dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    home, state, proj = tmp_path / "home", tmp_path / "state", tmp_path / "project"
    for d in (home, state):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    proj.mkdir(exist_ok=True)
    (proj / "README.md").write_text("# sample\n", encoding="utf-8")
    return home, state, proj


def _run_twice(
    cmd: list[str],
    tmp_path: Path,
    *,
    input_bytes: bytes | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[bytes], subprocess.CompletedProcess[bytes]]:
    home, state, proj = _setup_dirs(tmp_path)
    env = {k: os.environ[k] for k in ALLOWED_ENV if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("LC_ALL", "C.UTF-8")
    env.update({
        "HOME": str(home),
        "TMPDIR": str(home),
        "CLAVAIN_STARTUP_STATE_DIR": str(state),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    if extra_env:
        env.update(extra_env)

    r1 = subprocess.run(cmd, input=input_bytes, cwd=str(proj), env={**env, "PYTHONHASHSEED": "1"},
                        capture_output=True, text=False, timeout=TIMEOUT_SECONDS)
    time.sleep(1.1)
    r2 = subprocess.run(cmd, input=input_bytes, cwd=str(proj), env={**env, "PYTHONHASHSEED": "2"},
                        capture_output=True, text=False, timeout=TIMEOUT_SECONDS)
    return r1, r2


def test_startup_render_and_hook_bytes_steady(tmp_path):
    _, state, proj = _setup_dirs(tmp_path)
    r1, r2 = _run_twice(
        [sys.executable, "-B", str(ROOT / "scripts" / "startup.py"), "render", "--project", str(proj), "--telemetry"],
        tmp_path,
        input_bytes=SESSION_PAYLOAD,
    )
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stderr == b"" and r2.stderr == b""
    assert r1.stdout and r1.stdout == r2.stdout

    h1, h2 = _run_twice(
        ["bash", str(ROOT / "hooks" / "session-start.sh")],
        tmp_path,
        input_bytes=SESSION_PAYLOAD,
        extra_env={"CLAUDE_PROJECT_DIR": str(proj)},
    )
    assert h1.returncode == 0 and h2.returncode == 0
    assert h1.stderr == b"" and h2.stderr == b""
    assert h1.stdout == h2.stdout == r1.stdout

    parsed = json.loads(r1.stdout.decode("utf-8"))["hookSpecificOutput"]
    ctx = parsed["additionalContext"]
    assert parsed["hookEventName"] == "SessionStart"
    assert f"Native session identity: {SESSION_ID}" in ctx
    assert f"DISPATCH_SESSION_ID={SESSION_ID}" in ctx
    assert "Startup telemetry unavailable" not in ctx

    rows = [json.loads(line) for line in (state / "hook-health.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 4 and all(row.get("session_id") == SESSION_ID for row in rows)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_agent_instructions_render_bytes_steady(tmp_path, host):
    r1, r2 = _run_twice(
        [sys.executable, "-B", str(ROOT / "scripts" / "sync-agent-instructions.py"),
         "--source", str(ROOT), "--host", host, "--render", "--portable-policy"],
        tmp_path,
    )
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stderr == b"" and r2.stderr == b""
    assert r1.stdout and r1.stdout == r2.stdout
    decoded = r1.stdout.decode("utf-8")
    assert f"Host: {host};" in decoded and "contract SHA256:" in decoded


def test_catalog_expected_bytes_steady(tmp_path):
    r1, r2 = _run_twice(
        [sys.executable, "-B", "-c", _CATALOG_SNIPPET, str(ROOT / "scripts" / "gen-catalog.py"), str(ROOT)],
        tmp_path,
    )
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stderr == b"" and r2.stderr == b""
    assert r1.stdout and r1.stdout == r2.stdout
    catalog = json.loads(r1.stdout.decode("utf-8"))
    skill_names = [entry["name"] for entry in catalog["skills"]]
    assert skill_names and "using-clavain" in skill_names


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_context_gateway_hook_silent(tmp_path, harness):
    r1, r2 = _run_twice(
        ["bash", str(ROOT / "hooks" / "context-gateway.sh"), harness],
        tmp_path,
        input_bytes=b'{"prompt":"check status"}',
    )
    for res in (r1, r2):
        assert res.returncode == 0 and res.stdout == b"" and res.stderr == b""
