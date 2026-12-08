"""Tests for the confined Neon cross-lab review route in scripts/dispatch.sh.

Uses only fake ic, fake claude, fake codex, fake neon-executor, and fake gate
commands under tmp_path. No network, no real Neon binary, and no ambient host
state are used.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCH_SH = ROOT / "scripts" / "dispatch.sh"
NEON_REVIEW_SH = ROOT / "scripts" / "neon-review.sh"
REVIEW_PREAMBLE = ROOT / "scripts" / "review-role-preamble.md"
POLICY_PATH = ROOT / "config" / "routing.yaml"

SYNTHETIC_NEON_CANDIDATE = {
    "profile_ref": "crosslab-neon",
    "profile": {
        "role": "cross-lab-review",
        "backend": "neon",
        "model": "gemini-4-neon",
        "model_identity": "gemini-4-neon",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "fallbacks": [],
        "description": "Confined Neon reviewer (pilot seat)",
    },
}

CAND_CROSSLAB_SOL = {
    "profile_ref": "crosslab-sol",
    "profile": {
        "role": "cross-lab-review",
        "backend": "codex",
        "model": "gpt-6.2-sol",
        "model_identity": "gpt-6.2-sol",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "minimum_codex_version": "0.153.1",
        "fallbacks": ["crosslab-astra", "crosslab-opus"],
        "description": "Cross-lab Sol seat",
    },
}

CAND_CROSSLAB_ASTRA = {
    "profile_ref": "crosslab-astra",
    "profile": {
        "role": "cross-lab-review",
        "backend": "codex",
        "model": "gpt-6.2-astra",
        "model_identity": "gpt-6.2-astra",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "minimum_codex_version": "0.153.1",
        "fallbacks": ["crosslab-opus"],
        "description": "Cross-lab Astra seat",
    },
}

CAND_CROSSLAB_OPUS = {
    "profile_ref": "crosslab-opus",
    "profile": {
        "role": "cross-lab-review",
        "backend": "claude",
        "model": "claude-opus-5-5",
        "model_identity": "claude-opus-5-5",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "fallbacks": ["crosslab-astra"],
        "description": "Cross-lab Opus seat",
    },
}

CAND_VALIDATION_OPUS = {
    "profile_ref": "validation-opus",
    "profile": {
        "role": "validation",
        "backend": "claude",
        "model": "claude-opus-5-5",
        "model_identity": "claude-opus-5-5",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "fallbacks": ["validation-astra"],
        "description": "Validation Opus seat",
    },
}

CAND_VALIDATION_ASTRA = {
    "profile_ref": "validation-astra",
    "profile": {
        "role": "validation",
        "backend": "codex",
        "model": "gpt-6.2-astra",
        "model_identity": "gpt-6.2-astra",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "minimum_codex_version": "0.153.1",
        "fallbacks": [],
        "description": "Validation Astra seat",
    },
}

CAND_PLAN_OPUS = {
    "profile_ref": "plan-review-opus",
    "profile": {
        "role": "plan-review",
        "backend": "claude",
        "model": "claude-opus-5-5",
        "model_identity": "claude-opus-5-5",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "fallbacks": ["plan-review-astra"],
        "description": "Plan-review Opus seat",
    },
}

CAND_PLAN_ASTRA = {
    "profile_ref": "plan-review-astra",
    "profile": {
        "role": "plan-review",
        "backend": "codex",
        "model": "gpt-6.2-astra",
        "model_identity": "gpt-6.2-astra",
        "reasoning_effort": "xhigh",
        "service_tier": "standard",
        "minimum_codex_version": "0.153.1",
        "fallbacks": [],
        "description": "Plan-review Astra seat",
    },
}


def _jsonl(items: list[dict]) -> str:
    return "\n".join(json.dumps(item, separators=(",", ":")) for item in items)


GATE_PIN_RE = re.compile(
    r"^_neon_gate_path\(\) \{ # NEON-GATE-PIN\n.*?^\}\n", re.S | re.M
)


def _patch_gate_pin(text: str, gate: str) -> str:
    """Return dispatch.sh text whose pinned gate location is `gate`.

    Production reads no variable to find the gate; the structural suite swaps
    the one marked function inside a copied tree instead.
    """
    repl = "_neon_gate_path() { # NEON-GATE-PIN\n  printf '%s\\n' " + shlex.quote(gate) + "\n}\n"
    new, n = GATE_PIN_RE.subn(lambda _m: repl, text, count=1)
    assert n == 1, "NEON-GATE-PIN function not found"
    return new


_TREE_CACHE: dict[str, Path] = {}


def _dispatch_for(env: dict[str, str]) -> Path:
    """dispatch.sh to run for `env`: the real one, or a copied tree whose
    pinned gate location is the fake named by the TEST_NEON_GATE_PIN carrier."""
    gate = env.get("TEST_NEON_GATE_PIN")
    if not gate:
        return DISPATCH_SH
    cached = _TREE_CACHE.get(gate)
    if cached is not None and cached.exists():
        return cached
    base = Path(gate).parent / ("tree-" + re.sub(r"\W", "_", Path(gate).name))
    skip_top = {".git", ".tldrs", "bin", "tests", "cmd", "docs", "galiana", "upstreams.json"}
    base.mkdir(parents=True, exist_ok=True)
    for entry in ROOT.iterdir():
        if entry.name in skip_top or entry.name.startswith(".tldrs"):
            continue
        dest = base / entry.name
        if entry.is_dir():
            shutil.copytree(
                entry, dest, symlinks=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        else:
            shutil.copy2(entry, dest, follow_symlinks=False)
    target = base / "scripts" / "dispatch.sh"
    target.write_text(_patch_gate_pin(DISPATCH_SH.read_text(), gate))
    _TREE_CACHE[gate] = target
    return target


def _extract_bash_functions(script_text: str, names: list[str]) -> str:
    """Extract top-level bash function definitions, handling heredocs."""
    wanted = set(names)
    found: dict[str, str] = {}
    lines = script_text.splitlines()
    idx = 0
    heredoc_re = re.compile(r"(?<!<)<<(?!<)-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
    while idx < len(lines):
        line = lines[idx]
        matched_name = None
        for name in wanted:
            if line.startswith(f"{name}() {{"):
                matched_name = name
                break
        if matched_name is None:
            idx += 1
            continue
        buf = [line]
        idx += 1
        heredoc_end = None
        while idx < len(lines):
            cur = lines[idx]
            buf.append(cur)
            if heredoc_end is not None:
                if cur == heredoc_end:
                    heredoc_end = None
            else:
                hm = heredoc_re.search(cur)
                if hm:
                    heredoc_end = hm.group(1)
                elif cur == "}":
                    break
            idx += 1
        found[matched_name] = "\n".join(buf)
        idx += 1
    missing = [n for n in names if n not in found]
    assert not missing, f"missing expected bash functions: {missing}"
    return "\n\n".join(found[n] for n in names)


def _run_neon_helper(
    dispatch_path: Path,
    bash_body: str,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    defs = _extract_bash_functions(
        dispatch_path.read_text(),
        [
            "_dispatch_model_lab",
            "_neon_operator_home",
            "_neon_gate_path",
            "_neon_trusted_executable",
            "_neon_gate_offered",
            "_neon_producer_excluded",
            "_neon_bound_producer_admitted",
            "_neon_inject_candidates",
            "_neon_quota_file",
            "_neon_quota_snapshot",
            "_neon_classify_failure",
        ],
    )
    if env.get("TEST_NEON_GATE_PIN"):
        defs = _patch_gate_pin(defs + "\n", env["TEST_NEON_GATE_PIN"])
    script = f"set -euo pipefail\n{defs}\n{bash_body}\n"
    return subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _init_git_repo(repo_dir: Path) -> tuple[str, str]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    git_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(repo_dir.parent),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }

    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "-c", "commit.gpgsign=false", *args],
            env=git_env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return proc.stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Test Reviewer")
    git("config", "user.email", "test@example.invalid")
    (repo_dir / "app.py").write_text("def greet():\n    return 'hello'\n")
    git("add", "app.py")
    git("commit", "-q", "-m", "base commit")
    base_sha = git("rev-parse", "HEAD")

    (repo_dir / "app.py").write_text("def greet(name='world'):\n    return f'hello {name}'\n")
    git("add", "app.py")
    git("commit", "-q", "-m", "update greeting")
    head_sha = git("rev-parse", "HEAD")
    return base_sha, head_sha


def _write_executable(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o755)
    return path


def _make_gate(
    path: Path,
    stdout_text: str,
    exit_code: int = 0,
    count_file: Path | None = None,
) -> Path:
    body = [
        "#!/usr/bin/env python3",
        "import sys",
        "from pathlib import Path",
    ]
    if count_file is not None:
        body.append(f"p = Path({str(count_file)!r})")
        body.append("n = int(p.read_text().strip()) if p.exists() else 0")
        body.append("p.write_text(str(n + 1))")
    body.append(f"sys.stdout.write({stdout_text!r})")
    body.append(f"sys.exit({exit_code})")
    return _write_executable(path, "\n".join(body) + "\n")


def _install_fake_ic(
    bindir: Path,
    *,
    record_log: Path | None = None,
) -> Path:
    script = f"""#!/usr/bin/env python3
import hashlib
import json
import sys
from pathlib import Path

args = sys.argv[1:]
if args and args[0] == "version":
    print("fake-ic 0.0.1")
    sys.exit(0)

if "record" in args:
    log_path = {(str(record_log) if record_log is not None else None)!r}
    if log_path is not None:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(args) + "\\n")
    sys.exit(0)

if "identity" in args:
    model = ""
    for a in args:
        if a.startswith("--model="):
            model = a.split("=", 1)[1]
    print(json.dumps({{"model_identity": model or "claude-opus-5-5"}}))
    sys.exit(0)

role = ""
producer = ""
policy = {str(POLICY_PATH)!r}
for a in args:
    if a.startswith("--role="):
        role = a.split("=", 1)[1]
    elif a.startswith("--producer-identity="):
        producer = a.split("=", 1)[1]
    elif a.startswith("--policy="):
        policy = a.split("=", 1)[1]

policy_hash = hashlib.sha256(Path(policy).read_bytes()).hexdigest()

CAND_SOL = {json.dumps(CAND_CROSSLAB_SOL)}
CAND_ASTRA = {json.dumps(CAND_CROSSLAB_ASTRA)}
CAND_OPUS = {json.dumps(CAND_CROSSLAB_OPUS)}
CAND_VAL_OPUS = {json.dumps(CAND_VALIDATION_OPUS)}
CAND_VAL_ASTRA = {json.dumps(CAND_VALIDATION_ASTRA)}
CAND_PLAN_OPUS = {json.dumps(CAND_PLAN_OPUS)}
CAND_PLAN_ASTRA = {json.dumps(CAND_PLAN_ASTRA)}

prod_model = producer.split("/")[-1] if producer else ""

if role == "cross-lab-review":
    if prod_model.startswith("claude-"):
        chain = [CAND_SOL, CAND_ASTRA, CAND_OPUS]
    elif prod_model.startswith("gpt-"):
        chain = [CAND_OPUS, CAND_ASTRA]
    else:
        chain = [CAND_OPUS, CAND_ASTRA]
elif role == "validation":
    chain = [CAND_VAL_OPUS, CAND_VAL_ASTRA]
elif role == "plan-review":
    chain = [CAND_PLAN_OPUS, CAND_PLAN_ASTRA]
else:
    sys.stderr.write(f"unknown role: {{role}}\\n")
    sys.exit(1)

primary = chain[0]
out = {{
    "requested_role": role,
    "policy_source": policy,
    "policy_hash": policy_hash,
    "profile_ref": primary["profile_ref"],
    "profile": primary["profile"],
    "fallback_chain": chain[1:],
    "producer_identity": producer,
    "producer_model": prod_model,
    "validator_relationship": "cross-lab",
    "excluded": [],
}}
print(json.dumps(out))
"""
    return _write_executable(bindir / "ic", script)


def _install_fake_claude(
    bindir: Path,
    invoke_log: Path,
    *,
    review_text: str = "Looks clean from Claude.\n\nVERDICT: PASS",
) -> Path:
    script = f"""#!/usr/bin/env python3
import json
import sys

prompt = sys.stdin.read()
with open({str(invoke_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"tool": "claude", "argv": sys.argv[1:], "prompt": prompt}}) + "\\n")

print(json.dumps({{"type": "result", "result": {review_text!r}}}))
"""
    return _write_executable(bindir / "claude", script)


def _install_fake_codex(
    bindir: Path,
    invoke_log: Path,
    *,
    review_text: str = "Looks clean from Codex.\n\nVERDICT: PASS\n",
) -> Path:
    script = f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.200.0")
    sys.exit(0)
if args and args[0] == "sandbox":
    sys.exit(0)

out_path = None
for i, a in enumerate(args):
    if a == "-o" and i + 1 < len(args):
        out_path = args[i + 1]

with open({str(invoke_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"tool": "codex", "argv": args}}) + "\\n")

if out_path:
    Path(out_path).write_text({review_text!r}, encoding="utf-8")

print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": {review_text!r}}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 12, "output_tokens": 6}}}}))
"""
    return _write_executable(bindir / "codex", script)


def _install_fake_neon_executor(
    bindir: Path,
    invoke_log: Path,
    *,
    exit_code: int = 0,
    review_body: str = "Confined Neon review completed cleanly.\n\nVERDICT: PASS\n",
    quota_row: dict | None = None,
    stderr_text: str = "",
    name: str = "neon-executor",
) -> Path:
    script = f"""#!/usr/bin/env python3
import datetime
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
prompt_text = ""
if len(args) >= 3 and Path(args[2]).is_file():
    prompt_text = Path(args[2]).read_text(encoding="utf-8")

seen_tokens = {{
    k: os.environ.get(k)
    for k in (
        "ANTHROPIC_AUTH_TOKEN",
        "CODEX_POOL_AUTH_TOKEN",
        "BB_ACCOUNT_POOL_PARENT_TOKEN",
        "CLAUDE_CODE_MESSAGING_TOKEN",
    )
    if k in os.environ
}}

with open({str(invoke_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "tool": "neon-executor",
        "argv": args,
        "prompt": prompt_text,
        "seen_tokens": seen_tokens,
    }}) + "\\n")

# Real neon-executor contract: it creates the output directory itself (mode
# 0700) and refuses a path that already exists.
if len(args) >= 4:
    try:
        Path(args[3]).mkdir(mode=0o700)
    except FileExistsError:
        sys.stderr.write("neon-executor: output directory already exists\\n")
        sys.exit(1)

quota_row = {quota_row!r}
if quota_row is not None:
    row = dict(quota_row)
    if row.get("ts") == "__NOW__":
        row["ts"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    state_home = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))
    qfile = state_home / "neon-executor" / "quota.jsonl"
    qfile.parent.mkdir(parents=True, exist_ok=True)
    with open(qfile, "a", encoding="utf-8") as qh:
        qh.write(json.dumps(row) + "\\n")

stderr_text = {stderr_text!r}
if stderr_text:
    sys.stderr.write(stderr_text + "\\n")

rc = {exit_code}
if rc == 0 and len(args) >= 4:
    out_dir = Path(args[3])
    (out_dir / "review.md").write_text({review_body!r}, encoding="utf-8")

sys.exit(rc)
"""
    return _write_executable(bindir / name, script)


def _clean_env(tmp_path: Path, bindir: Path, **extra: str) -> dict[str, str]:
    home = tmp_path / "home"
    state = tmp_path / "state"
    tmpdir = tmp_path / "tmp"
    home.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    tmpdir.mkdir(parents=True, exist_ok=True)

    scrub_keys = {
        "ANTHROPIC_AUTH_TOKEN",
        "CODEX_POOL_AUTH_TOKEN",
        "BB_ACCOUNT_POOL_PARENT_TOKEN",
        "CLAUDE_CODE_MESSAGING_TOKEN",
        "BB_SERVER_URL",
        "BB_THREAD_ID",
        "BB_PROJECT_ID",
        "BB_CLI",
        "CLAVAIN_NEON_ROUTE",
        "TEST_NEON_GATE_PIN",
        "CLAVAIN_NEON_EXECUTOR",
        "CLAVAIN_ROUTING_PRECHECK",
        "CLAVAIN_POLICY_PROFILE",
        "CLAVAIN_DECISION_CONTEXT",
        "CLAVAIN_BEAD_ID",
        "CLAVAIN_BEAD_SOURCE",
        "CLAVAIN_BEAD_CONTEXT_RESOLVED",
        "CLAVAIN_REQUIRE_USAGE",
        "CLAVAIN_REVIEW_EVENTS",
        "CLAVAIN_POOL_HEADROOM",
        "CLAVAIN_UI_REVIEW",
        "CLAVAIN_CONTEXT_GATEWAY_MODE",
        "CLAVAIN_DISPATCH_FAILURE_FILE",
        "CLAVAIN_DISPATCH_ID",
        "CLAVAIN_RETRY_ID",
    }
    env = {k: v for k, v in os.environ.items() if k not in scrub_keys}
    env.update(
        {
            "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(home),
            "XDG_STATE_HOME": str(state),
            "TMPDIR": str(tmpdir),
            "CLAVAIN_DISPATCH_RECEIPT_FILE": str(state / "clavain" / "dispatch-receipts.jsonl"),
            "CLAVAIN_REVIEW_RECEIPT_DIR": str(state / "clavain" / "reviews"),
            "CLAVAIN_CONTEXT_GATEWAY_MODE": "off",
            "CLAVAIN_UI_REVIEW": "off",
            "CLAVAIN_POOL_HEADROOM": "0",
            "CLAVAIN_ROUTING_PRECHECK": "0",
        }
    )
    env.update(extra)
    return env


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# (a) Gate closed -> candidate list byte-identical to golden
# ---------------------------------------------------------------------------

def test_a_gate_closed_candidates_byte_identical_to_golden(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    closed_gate = _make_gate(
        tmp_path / "gate-closed.py",
        json.dumps({"offered": False, "reason": "pilot closed", "expires_at": None}),
    )

    goldens = [
        ("cross-lab-review", "claude-opus-5-5", _jsonl([CAND_CROSSLAB_SOL, CAND_CROSSLAB_ASTRA, CAND_CROSSLAB_OPUS])),
        ("cross-lab-review", "gpt-6.2-sol", _jsonl([CAND_CROSSLAB_OPUS, CAND_CROSSLAB_ASTRA])),
        ("validation", "gpt-6.2-sol", _jsonl([CAND_VALIDATION_OPUS, CAND_VALIDATION_ASTRA])),
        ("plan-review", "gpt-6.2-sol", _jsonl([CAND_PLAN_OPUS, CAND_PLAN_ASTRA])),
    ]

    for extra_env in (
        {"TEST_NEON_GATE_PIN": str(closed_gate)},
        {"CLAVAIN_NEON_ROUTE": "0", "TEST_NEON_GATE_PIN": str(closed_gate)},
    ):
        env = _clean_env(tmp_path, bindir, **extra_env)
        for role, prod, golden in goldens:
            res = _run_neon_helper(
                DISPATCH_SH,
                f"existing={shlex.quote(golden)}\n"
                f'_neon_inject_candidates {shlex.quote(role)} "$existing" {shlex.quote(prod)} {shlex.quote(prod)}',
                env,
            )
            assert res.returncode == 0, res.stderr
            assert res.stdout == golden, f"role={role} producer={prod} changed under closed gate"

    # End-to-end dry-run with gate closed runs normal primary seat, never neon.
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _install_fake_ic(bindir)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_claude(bindir, invoke_log)
    _install_fake_codex(bindir, invoke_log)
    _install_fake_neon_executor(bindir, invoke_log)

    out = tmp_path / "dry-closed.md"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(closed_gate))
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "--dry-run",
            "Review this diff",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert "claude" in res.stdout
    assert "neon-review.sh" not in res.stdout


# ---------------------------------------------------------------------------
# (b) Gate open -> neon sits immediately before Astra or Opus (or appends)
# ---------------------------------------------------------------------------

def test_b_gate_open_injection_position_and_schema(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot active", "expires_at": "2099-01-01T00:00:00Z"}),
    )
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))

    cases = [
        # Claude producer: Sol -> Neon -> Astra -> Opus
        (
            "claude-opus-5-5",
            [CAND_CROSSLAB_SOL, CAND_CROSSLAB_ASTRA, CAND_CROSSLAB_OPUS],
            ["crosslab-sol", "crosslab-neon", "crosslab-astra", "crosslab-opus"],
        ),
        # Sol producer: Neon -> Opus -> Astra
        (
            "gpt-6.2-sol",
            [CAND_CROSSLAB_OPUS, CAND_CROSSLAB_ASTRA],
            ["crosslab-neon", "crosslab-opus", "crosslab-astra"],
        ),
        # Neither Astra nor Opus present: append Neon at end
        (
            "claude-opus-5-5",
            [CAND_CROSSLAB_SOL],
            ["crosslab-sol", "crosslab-neon"],
        ),
    ]

    for prod, existing_list, expected_refs in cases:
        existing_jsonl = _jsonl(existing_list)
        res = _run_neon_helper(
            DISPATCH_SH,
            f"existing={shlex.quote(existing_jsonl)}\n"
            f'_neon_inject_candidates "cross-lab-review" "$existing" {shlex.quote(prod)} {shlex.quote(prod)}',
            env,
        )
        assert res.returncode == 0, res.stderr
        parsed = [json.loads(ln) for ln in res.stdout.splitlines() if ln.strip()]
        assert [c["profile_ref"] for c in parsed] == expected_refs
        neon_entries = [c for c in parsed if c["profile_ref"] == "crosslab-neon"]
        assert neon_entries == [SYNTHETIC_NEON_CANDIDATE]


# ---------------------------------------------------------------------------
# (c) Producer gemini-4-neon / google -> no neon candidate injected
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "producer",
    [
        "gemini-4-neon",
        "gemini-4-neon-preview",
        "google/gemini-4-neon",
        "neon/gemini-4-neon",
        "gemini-2.5-pro",
        "google/gemini-3-pro",
    ],
)
def test_c_producer_gemini_or_google_excludes_neon(tmp_path: Path, producer: str):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot active", "expires_at": None}),
    )
    golden = _jsonl([CAND_CROSSLAB_OPUS, CAND_CROSSLAB_ASTRA])
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = _run_neon_helper(
        DISPATCH_SH,
        f"existing={shlex.quote(golden)}\n"
        f'_neon_inject_candidates "cross-lab-review" "$existing" {shlex.quote(producer)} {shlex.quote(producer.split("/")[-1])}',
        env,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout == golden


def test_c_end_to_end_gemini_producer_never_invokes_neon(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_neon_executor(bindir, invoke_log)
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    out = tmp_path / "review.md"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gemini-4-neon",
            "-C", str(repo),
            "-o", str(out),
            "Review this change",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    calls = _read_jsonl(invoke_log)
    assert [c["tool"] for c in calls] == ["claude"]


# ---------------------------------------------------------------------------
# (d) Gate failure modes all fail closed; called once per cross-lab-review
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "case_name, stdout_text, exit_code, route_kill_switch",
    [
        ("missing_command", None, 0, False),
        ("empty_command", "", 0, False),
        ("nonzero_exit_empty", "", 1, False),
        ("nonzero_exit_despite_offered_true", '{"offered":true,"reason":"bug","expires_at":null}', 1, False),
        ("bad_json", "{not valid json", 0, False),
        ("offered_false", '{"offered":false,"reason":"disabled","expires_at":null}', 0, False),
        ("offered_string_true", '{"offered":"true","reason":"wrong-type","expires_at":null}', 0, False),
        ("offered_int_one", '{"offered":1,"reason":"wrong-type","expires_at":null}', 0, False),
        ("empty_stdout", "", 0, False),
        ("multiple_json_objects", '{"offered":true}\n{"offered":true}\n', 0, False),
        ("kill_switch_overrides_open_gate", '{"offered":true,"reason":"open","expires_at":null}', 0, True),
    ],
)
def test_d_gate_failure_modes_all_fail_closed(
    tmp_path: Path,
    case_name: str,
    stdout_text: str | None,
    exit_code: int,
    route_kill_switch: bool,
):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    count_file = tmp_path / f"count-{case_name}.txt"
    extra: dict[str, str] = {}

    if case_name == "missing_command":
        extra["TEST_NEON_GATE_PIN"] = str(tmp_path / "definitely-missing-gate-cmd")
    elif case_name == "empty_command":
        extra["TEST_NEON_GATE_PIN"] = ""
    else:
        gate = _make_gate(
            tmp_path / f"gate-{case_name}.py",
            stdout_text or "",
            exit_code=exit_code,
            count_file=count_file,
        )
        extra["TEST_NEON_GATE_PIN"] = str(gate)

    if route_kill_switch:
        extra["CLAVAIN_NEON_ROUTE"] = "0"

    golden = _jsonl([CAND_CROSSLAB_OPUS, CAND_CROSSLAB_ASTRA])
    env = _clean_env(tmp_path, bindir, **extra)
    res = _run_neon_helper(
        DISPATCH_SH,
        f"existing={shlex.quote(golden)}\n"
        '_neon_inject_candidates "cross-lab-review" "$existing" "gpt-6.2-sol" "gpt-6.2-sol"',
        env,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout == golden, f"case {case_name} did not fail closed"
    if route_kill_switch:
        assert not count_file.exists(), "kill-switch must not invoke gate command"


def test_d_gate_called_exactly_once_per_cross_lab_review_dispatch(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    count_file = tmp_path / "gate-calls.txt"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_neon_executor(
        bindir,
        invoke_log,
        exit_code=1,
        quota_row={"ts": "__NOW__", "refusal_class": "quota_exhausted"},
    )
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
        count_file=count_file,
    )

    out = tmp_path / "review.md"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "Review this diff",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    # Once when the candidate is injected and once when the resolved child
    # re-admits it; fallback to later candidates never re-runs the gate.
    assert count_file.read_text().strip() == "2"


# ---------------------------------------------------------------------------
# (e) Full fake dispatch writes Neon receipt, mode 0600, cleans temp files
# ---------------------------------------------------------------------------

def test_e_full_fake_dispatch_writes_neon_receipt_and_cleans_up(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    base_sha, head_sha = _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    record_log = tmp_path / "ic-records.jsonl"
    _install_fake_ic(bindir, record_log=record_log)
    _install_fake_claude(bindir, invoke_log)
    review_body = "No blocking issues found in greeting update.\n\nVERDICT: PASS\n"
    _install_fake_neon_executor(bindir, invoke_log, exit_code=0, review_body=review_body)

    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": "2099-01-01T00:00:00Z"}),
    )

    out = tmp_path / "neon-review.md"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "--repo", "owner/proj",
            "--repo-id", "repo-42",
            "--pr", "9",
            "--head", head_sha,
            "--base", base_sha,
            "Review the greeting change carefully.",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, f"stderr:\n{res.stderr}\nstdout:\n{res.stdout}"

    # Verify neon-executor invocation contract
    calls = _read_jsonl(invoke_log)
    assert len(calls) == 1
    assert calls[0]["tool"] == "neon-executor"
    argv = calls[0]["argv"]
    assert len(argv) == 6
    assert argv[0] == "review"
    # the executor reviews a private pinned snapshot, never the caller's checkout
    assert argv[1] != str(repo)
    assert Path(argv[1]).name == "repo"
    assert Path(argv[1]).parent.name.startswith("clavain-neon-pin.")
    assert argv[4:] == ["--effort", "xhigh"]

    # Prompt includes review preamble + VERDICT rules, excludes governed host contract
    sent_prompt = calls[0]["prompt"]
    preamble_first_line = REVIEW_PREAMBLE.read_text().splitlines()[0]
    assert preamble_first_line in sent_prompt
    assert "VERDICT: PASS" in sent_prompt
    assert "VERDICT: FAIL" in sent_prompt
    assert "Review the greeting change carefully." in sent_prompt
    assert "This dispatch was resolved under the following decision." not in sent_prompt
    assert "policy selection:" not in sent_prompt

    # Output copied with mode 0600
    assert out.read_text() == review_body
    assert stat.S_IMODE(out.stat().st_mode) == 0o600

    # Temp prompt file and out dir cleaned up by _dispatch_cleanup_state
    tmpdir = Path(env["TMPDIR"])
    leftover = [
        p.name for p in tmpdir.iterdir()
        if p.name.startswith(("clavain-neon-prompt.", "clavain-neon-out."))
    ]
    assert leftover == [], f"leaked neon temp artifacts: {leftover}"
    assert not Path(argv[2]).exists()
    assert not Path(argv[3]).exists()

    # PR review receipt has gemini-4-neon + reviewer_route: neon-confined
    receipt_path = Path(env["CLAVAIN_REVIEW_RECEIPT_DIR"]) / "owner__proj" / f"9-{head_sha}.json"
    assert receipt_path.is_file(), f"missing receipt at {receipt_path}; stderr:\n{res.stderr}"
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    receipt = json.loads(receipt_path.read_text())
    assert receipt["reviewer_identity"] == "gemini-4-neon"
    assert receipt["reviewer_route"] == "neon-confined"
    assert receipt["gate_review_eligible"] is False
    assert receipt["sandbox"] == "read-only"
    assert receipt["verdict"] == "PASS"
    assert receipt["producer_identity"] == "gpt-6.2-sol"

    # Per-run dispatch receipt and ic route records never misrecord Neon as claude or codex
    run_receipts = _read_jsonl(Path(env["CLAVAIN_DISPATCH_RECEIPT_FILE"]))
    assert len(run_receipts) == 1
    assert run_receipts[0]["backend"] == "neon"
    assert run_receipts[0]["reviewer_route"] == "neon-confined"
    assert run_receipts[0]["gate_review_eligible"] is False
    assert run_receipts[0]["model"] == "gemini-4-neon"
    assert run_receipts[0]["effort"] == "xhigh"
    assert run_receipts[0]["verdict_class"] == "PASS"

    ic_records = _read_jsonl(record_log)
    assert len(ic_records) >= 2
    for rec_args in ic_records:
        assert "--model=gemini-4-neon" in rec_args
        assert "--profile=crosslab-neon" in rec_args
        assert not any(a in ("--model=claude-opus-5-5", "--model=gpt-6.2-astra", "--model=gpt-6.2-sol") for a in rec_args)

    # Non-Neon PR receipt omits reviewer_route (existing receipts byte-identical)
    closed_gate = _make_gate(
        tmp_path / "gate-closed.py",
        json.dumps({"offered": False, "reason": "off", "expires_at": None}),
    )
    out2 = tmp_path / "claude-review.md"
    env_closed = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(closed_gate))
    res2 = subprocess.run(
        [
            "bash", str(_dispatch_for(env_closed)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out2),
            "--repo", "owner/proj",
            "--repo-id", "repo-42",
            "--pr", "10",
            "--head", head_sha,
            "--base", base_sha,
            "Review the greeting change carefully.",
        ],
        env=env_closed,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res2.returncode == 0, res2.stderr
    receipt2 = json.loads(
        (Path(env_closed["CLAVAIN_REVIEW_RECEIPT_DIR"]) / "owner__proj" / f"10-{head_sha}.json").read_text()
    )
    assert receipt2["reviewer_identity"] == "claude-opus-5-5"
    assert "reviewer_route" not in receipt2


# ---------------------------------------------------------------------------
# (f) Failure classes: quota/rate_limited/missing fallback vs terminal stop
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("refusal_class", ["quota_exhausted", "rate_limited"])
def test_f_quota_or_rate_limited_falls_back_to_next_candidate(tmp_path: Path, refusal_class: str):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_neon_executor(
        bindir,
        invoke_log,
        exit_code=1,
        quota_row={"ts": "__NOW__", "refusal_class": refusal_class},
        stderr_text=f"neon refused: {refusal_class}",
    )
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    out = tmp_path / "review.md"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "Review this change",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    calls = _read_jsonl(invoke_log)
    assert [c["tool"] for c in calls] == ["neon-executor", "claude"]
    assert f"unavailable ({refusal_class})" in res.stderr
    assert "Looks clean from Claude." in out.read_text()


def test_f_confinement_failure_is_terminal_no_fallback(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_neon_executor(
        bindir,
        invoke_log,
        exit_code=1,
        quota_row={"ts": "__NOW__", "refusal_class": "confinement_violation"},
        stderr_text="confinement violation: attempted write",
    )
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    out = tmp_path / "review.md"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "Review this change",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode != 0
    calls = _read_jsonl(invoke_log)
    assert [c["tool"] for c in calls] == ["neon-executor"]
    assert "fallback suppressed" in res.stderr


def test_f_stale_or_backdated_quota_row_is_terminal(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    # Case 1: Pre-existing quota_exhausted row, neon-executor crashes without writing a new row
    _install_fake_neon_executor(bindir, invoke_log, exit_code=1, quota_row=None, stderr_text="crash")
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    qfile = Path(env["XDG_STATE_HOME"]) / "neon-executor" / "quota.jsonl"
    qfile.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    qfile.write_text(json.dumps({"ts": now_iso, "refusal_class": "quota_exhausted"}) + "\n")

    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(tmp_path / "out1.md"),
            "Review this change",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode != 0
    assert [c["tool"] for c in _read_jsonl(invoke_log)] == ["neon-executor"]

    # Case 2: Fresh write with backdated timestamp
    invoke_log.unlink()
    _install_fake_neon_executor(
        bindir,
        invoke_log,
        exit_code=1,
        quota_row={"ts": "2020-01-01T00:00:00Z", "refusal_class": "quota_exhausted"},
    )
    res2 = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(tmp_path / "out2.md"),
            "Review this change",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res2.returncode != 0
    assert [c["tool"] for c in _read_jsonl(invoke_log)] == ["neon-executor"]


def test_f_missing_neon_executor_emits_unsupported_adapter_and_falls_back(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    out = tmp_path / "review.md"
    env = _clean_env(
        tmp_path,
        bindir,
        TEST_NEON_GATE_PIN=str(open_gate),
        CLAVAIN_NEON_EXECUTOR=str(tmp_path / "missing-neon-executor"),
    )
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "Review this change",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert "unavailable (unsupported_adapter)" in res.stderr
    assert [c["tool"] for c in _read_jsonl(invoke_log)] == ["claude"]


# ---------------------------------------------------------------------------
# (g) --to neon rejected outside resolved cross-lab-review; wrapper guards
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "extra_args",
    [
        ["--to", "neon"],
        ["--engine", "neon"],
        ["--to", "neon", "--role", "cross-lab-review", "--producer-identity", "gpt-6.2-sol"],
        ["--to", "neon", "--role-resolved", "--role", "validation", "--producer-identity", "gpt-6.2-sol"],
        ["--to", "neon", "--role-resolved", "--role", "plan-review", "--producer-identity", "gpt-6.2-sol"],
        ["--to", "neon", "--role-resolved", "--role", "cross-lab-review", "--via", "zaka", "--producer-identity", "gpt-6.2-sol"],
        ["--to", "neon", "--role-resolved", "--role", "cross-lab-review", "--via", "bb", "--producer-identity", "gpt-6.2-sol"],
    ],
)
def test_g_to_neon_rejected_outside_resolved_cross_lab_review(tmp_path: Path, extra_args: list[str]):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    env = _clean_env(tmp_path, bindir)
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            *extra_args,
            "-C", str(repo),
            "-o", str(tmp_path / "out.md"),
            "Review prompt",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode != 0
    assert "--to neon" in res.stderr


def test_g_neon_review_wrapper_refuses_scratch_nongit_and_write_flags(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    non_git = tmp_path / "plain-dir"
    non_git.mkdir()
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Review this\n")
    out_file = tmp_path / "out.md"
    env = _clean_env(tmp_path, bindir)

    # --review-scratch flag refused
    r1 = subprocess.run(
        ["bash", str(NEON_REVIEW_SH), "-C", str(repo), "-o", str(out_file), "--prompt-file", str(prompt_file), "--review-scratch"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r1.returncode != 0
    assert "--review-scratch" in r1.stderr

    # REVIEW_SCRATCH=true env refused
    r2 = subprocess.run(
        ["bash", str(NEON_REVIEW_SH), "-C", str(repo), "-o", str(out_file), "--prompt-file", str(prompt_file)],
        env=dict(env, REVIEW_SCRATCH="true"),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r2.returncode != 0
    assert "--review-scratch" in r2.stderr

    # non-git checkout refused
    r3 = subprocess.run(
        ["bash", str(NEON_REVIEW_SH), "-C", str(non_git), "-o", str(out_file), "--prompt-file", str(prompt_file)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r3.returncode != 0
    assert "not a git checkout" in r3.stderr

    # unknown / write-capable flag refused
    r4 = subprocess.run(
        ["bash", str(NEON_REVIEW_SH), "-C", str(repo), "-o", str(out_file), "--prompt-file", str(prompt_file), "--write"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r4.returncode != 0
    assert "unsupported argument" in r4.stderr

    # dispatch.sh also refuses --review-scratch and non-git workdir for resolved Neon seat
    base_sha, head_sha = _init_git_repo(tmp_path / "repo-scratch")
    _install_fake_ic(bindir)
    open_gate = _make_gate(
        tmp_path / "gate-open-g.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )
    invoke_log = tmp_path / "invocations-g.jsonl"
    _install_fake_neon_executor(bindir, invoke_log)
    env_open = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))

    r5 = subprocess.run(
        [
            "bash", str(_dispatch_for(env_open)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "--review-scratch",
            "-C", str(tmp_path / "repo-scratch"),
            "-o", str(tmp_path / "scratch-out.md"),
            "--repo", "owner/proj",
            "--repo-id", "repo-42",
            "--pr", "12",
            "--head", head_sha,
            "--base", base_sha,
            "Review scratch",
        ],
        env=env_open,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r5.returncode != 0
    assert "--review-scratch" in r5.stderr
    assert not invoke_log.exists()

    r6 = subprocess.run(
        [
            "bash", str(_dispatch_for(env_open)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(non_git),
            "-o", str(tmp_path / "nongit-out.md"),
            "Review non-git",
        ],
        env=env_open,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r6.returncode != 0
    assert "git checkout" in r6.stderr
    assert not invoke_log.exists()


# ---------------------------------------------------------------------------
# (h) validation and plan-review unchanged when gate is open (and gate uncalled)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "role, golden_items",
    [
        ("validation", [CAND_VALIDATION_OPUS, CAND_VALIDATION_ASTRA]),
        ("plan-review", [CAND_PLAN_OPUS, CAND_PLAN_ASTRA]),
    ],
)
def test_h_other_roles_unchanged_with_gate_open(tmp_path: Path, role: str, golden_items: list[dict]):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    count_file = tmp_path / f"gate-{role}.count"
    open_gate = _make_gate(
        tmp_path / f"gate-{role}.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
        count_file=count_file,
    )
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))

    # Helper level: unchanged byte-for-byte, gate never called
    golden = _jsonl(golden_items)
    res_helper = _run_neon_helper(
        DISPATCH_SH,
        f"existing={shlex.quote(golden)}\n"
        f'_neon_inject_candidates {shlex.quote(role)} "$existing" "gpt-6.2-sol" "gpt-6.2-sol"',
        env,
    )
    assert res_helper.returncode == 0, res_helper.stderr
    assert res_helper.stdout == golden
    assert not count_file.exists()

    # End-to-end dispatch dry-run: unchanged, gate never called
    _install_fake_ic(bindir)
    res_dispatch = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", role,
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(tmp_path / f"{role}.md"),
            "--dry-run",
            "Check this artifact",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res_dispatch.returncode == 0, res_dispatch.stderr
    assert "neon-review.sh" not in res_dispatch.stdout
    assert not count_file.exists()


# ---------------------------------------------------------------------------
# Required-engine guards: CLAVAIN_REQUIRE_USAGE=1 and token-leak scan
# ---------------------------------------------------------------------------

def test_require_usage_skips_neon_with_usage_reporting_unavailable(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_neon_executor(bindir, invoke_log)
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    events = tmp_path / "review-events.jsonl"
    env = _clean_env(
        tmp_path,
        bindir,
        TEST_NEON_GATE_PIN=str(open_gate),
        CLAVAIN_REQUIRE_USAGE="1",
        CLAVAIN_REVIEW_EVENTS=str(events),
    )
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(tmp_path / "out.md"),
            "--dry-run",
            "Review under budget",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert "crosslab-neon" in res.stderr
    assert "cannot report usage" in res.stderr
    assert "claude_usage.py" in res.stdout
    assert not invoke_log.exists()


def test_token_leak_scan_covers_neon_output_and_scrubs_env(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    base_sha, head_sha = _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    canary = "dummy-neon-bearer-canary-987654321"
    codex_canary = "dummy-codex-bearer-canary-123456789"
    _install_fake_neon_executor(
        bindir,
        invoke_log,
        exit_code=0,
        review_body=f"Accidentally echoed {canary} in review.\n\nVERDICT: PASS\n",
    )
    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "pilot", "expires_at": None}),
    )

    out = tmp_path / "leaked-review.md"
    env = _clean_env(
        tmp_path,
        bindir,
        TEST_NEON_GATE_PIN=str(open_gate),
        ANTHROPIC_AUTH_TOKEN=canary,
        CODEX_POOL_AUTH_TOKEN=codex_canary,
    )
    res = subprocess.run(
        [
            "bash", str(_dispatch_for(env)),
            "--role", "cross-lab-review",
            "--producer-identity", "gpt-6.2-sol",
            "-C", str(repo),
            "-o", str(out),
            "--repo", "owner/proj",
            "--repo-id", "repo-42",
            "--pr", "11",
            "--head", head_sha,
            "--base", base_sha,
            "Review this diff",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode != 0
    calls = _read_jsonl(invoke_log)
    assert [c["tool"] for c in calls] == ["neon-executor"]
    assert calls[0]["seen_tokens"] == {}, f"bearer token leaked into neon-executor env: {calls[0]['seen_tokens']}"
    assert canary not in out.read_text()
    receipt_path = Path(env["CLAVAIN_REVIEW_RECEIPT_DIR"]) / "owner__proj" / f"11-{head_sha}.json"
    assert not receipt_path.exists()


# ---------------------------------------------------------------------------
# Mutation checks for (a) and (c)
# ---------------------------------------------------------------------------

def test_mutation_check_a_gate_closed_and_c_producer_excluded(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    src = DISPATCH_SH.read_text()
    golden = _jsonl([CAND_CROSSLAB_OPUS, CAND_CROSSLAB_ASTRA])

    # Mutation (a): invert gate check so a closed gate wrongly injects crosslab-neon
    gate_guard = "  if ! _neon_gate_offered; then\n    printf '%s' \"$existing\"\n    return 0\n  fi"
    assert gate_guard in src
    mutated_a = tmp_path / "dispatch-mutated-a.sh"
    mutated_a.write_text(src.replace(gate_guard, "  : # mutated: gate check disabled", 1))

    closed_gate = _make_gate(
        tmp_path / "gate-closed.py",
        json.dumps({"offered": False, "reason": "closed", "expires_at": None}),
    )
    env_a = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(closed_gate))
    res_a = _run_neon_helper(
        mutated_a,
        f"existing={shlex.quote(golden)}\n"
        '_neon_inject_candidates "cross-lab-review" "$existing" "gpt-6.2-sol" "gpt-6.2-sol"',
        env_a,
    )
    assert res_a.returncode == 0
    assert res_a.stdout != golden, "mutation (a) was not detected by byte-identical golden check"
    assert "crosslab-neon" in res_a.stdout

    # Mutation (c): disable producer exclusion so gemini-4-neon producer wrongly gets Neon
    prod_guard = '  if _neon_producer_excluded "$producer_identity" "$producer_model"; then\n    printf \'%s\' "$existing"\n    return 0\n  fi'
    assert prod_guard in src
    mutated_c = tmp_path / "dispatch-mutated-c.sh"
    mutated_c.write_text(src.replace(prod_guard, "  : # mutated: producer exclusion disabled", 1))

    open_gate = _make_gate(
        tmp_path / "gate-open.py",
        json.dumps({"offered": True, "reason": "open", "expires_at": None}),
    )
    env_c = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res_c = _run_neon_helper(
        mutated_c,
        f"existing={shlex.quote(golden)}\n"
        '_neon_inject_candidates "cross-lab-review" "$existing" "gemini-4-neon" "gemini-4-neon"',
        env_c,
    )
    assert res_c.returncode == 0
    assert res_c.stdout != golden, "mutation (c) was not detected by producer exclusion check"
    assert "crosslab-neon" in res_c.stdout


# ---------------------------------------------------------------------------
# Review round 1 follow-ups (PR 269): trust boundary, resolved-child admission,
# receipt exclusion, head pin, ambiguous quota rows
# ---------------------------------------------------------------------------

def _inject(tmp_path: Path, bindir: Path, gate: Path | str, **extra: str) -> str:
    golden = _jsonl([CAND_CROSSLAB_OPUS, CAND_CROSSLAB_ASTRA])
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(gate), **extra)
    res = _run_neon_helper(
        DISPATCH_SH,
        f"existing={shlex.quote(golden)}\n"
        '_neon_inject_candidates cross-lab-review "$existing" gpt-6.2-sol gpt-6.2-sol',
        env,
    )
    assert res.returncode == 0, res.stderr
    return res.stdout


def test_r1_gate_executable_must_be_trusted(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    open_json = json.dumps({"offered": True, "reason": "pilot", "expires_at": None})
    gate = _make_gate(tmp_path / "gate-open.py", open_json)
    assert "crosslab-neon" in _inject(tmp_path, bindir, gate)

    gate.chmod(0o777)  # group/other writable: refused
    assert "crosslab-neon" not in _inject(tmp_path, bindir, gate)
    gate.chmod(0o755)

    shared = tmp_path / "shared"
    shared.mkdir()
    shared_gate = _make_gate(shared / "gate-open.py", open_json)
    shared.chmod(0o777)  # writable parent directory: refused
    assert "crosslab-neon" not in _inject(tmp_path, bindir, shared_gate)

    # A bare name is never resolved through PATH.
    _make_gate(bindir / "path-only-gate", open_json)
    assert "crosslab-neon" not in _inject(tmp_path, bindir, "path-only-gate", PATH=f"{bindir}:{os.environ['PATH']}")


@pytest.mark.parametrize("producer", ["gemini-4-neon", "gemini-3-pro", "google/gemini-3"])
def test_r1_resolved_child_checks_producer_independence(tmp_path: Path, producer: str):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_neon_executor(bindir, invoke_log)
    open_gate = _make_gate(tmp_path / "gate.py", json.dumps({"offered": True, "reason": "pilot", "expires_at": None}))
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        ["bash", str(_dispatch_for(env)), "--to", "neon", "--role-resolved", "--role", "cross-lab-review",
         "--producer-identity", producer, "-C", str(repo), "-o", str(tmp_path / "out.md"), "Review"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode != 0
    assert "not independent" in res.stderr
    assert _read_jsonl(invoke_log) == []


@pytest.mark.parametrize("closure", ["kill-switch", "closed-gate"])
def test_r1_resolved_child_refuses_when_gate_is_closed(tmp_path: Path, closure: str):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_neon_executor(bindir, invoke_log)
    if closure == "kill-switch":
        gate = _make_gate(tmp_path / "gate.py", json.dumps({"offered": True, "reason": "x", "expires_at": None}))
        extra = {"CLAVAIN_NEON_ROUTE": "0"}
    else:
        gate = _make_gate(tmp_path / "gate.py", json.dumps({"offered": False, "reason": "x", "expires_at": None}))
        extra = {}
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(gate), **extra)
    res = subprocess.run(
        ["bash", str(_dispatch_for(env)), "--to", "neon", "--role-resolved", "--role", "cross-lab-review",
         "--producer-identity", "gpt-6.2-sol", "-C", str(repo), "-o", str(tmp_path / "out.md"), "Review"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode != 0
    assert "gate is closed" in res.stderr
    assert _read_jsonl(invoke_log) == []


def test_r1_neon_receipt_never_satisfies_the_gate(tmp_path: Path):
    receipt = tmp_path / "r.json"
    base = {"schema_version": 1, "kind": "cross-lab-review-receipt", "verdict": "PASS"}
    receipt.write_text(json.dumps({**base, "reviewer_route": "neon-confined"}))
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps(base))
    lib = ROOT / "scripts" / "lib-review-receipt.sh"
    def eligible(p: Path) -> bool:
        return subprocess.run(
            ["bash", "-c", f'source {shlex.quote(str(lib))}; _review_receipt_gate_eligible {shlex.quote(str(p))}'],
            capture_output=True, text=True, timeout=30,
        ).returncode == 0
    assert eligible(plain)
    assert not eligible(receipt)


def test_r1_checkout_head_must_match_receipted_head(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    base_sha, head_sha = _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_neon_executor(bindir, invoke_log)
    open_gate = _make_gate(tmp_path / "gate.py", json.dumps({"offered": True, "reason": "p", "expires_at": None}))
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    res = subprocess.run(
        ["bash", str(_dispatch_for(env)), "--to", "neon", "--role-resolved", "--role", "cross-lab-review",
         "--producer-identity", "gpt-6.2-sol", "-C", str(repo), "-o", str(tmp_path / "out.md"),
         "--repo", "owner/proj", "--repo-id", "repo-42", "--pr", "9", "--head", base_sha, "--base", base_sha, "Review"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert res.returncode != 0
    assert "not the receipted --head" in res.stderr
    assert not [c for c in _read_jsonl(invoke_log) if c["tool"] == "neon-executor"]


def test_r1_two_new_quota_rows_are_ambiguous_and_terminal(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    env = _clean_env(tmp_path, bindir)
    qfile = Path(env["XDG_STATE_HOME"]) / "neon-executor" / "quota.jsonl"
    qfile.parent.mkdir(parents=True, exist_ok=True)
    qfile.write_text("")
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    row_a = tmp_path / "row-a.json"
    row_a.write_text(json.dumps({"ts": now, "refusal_class": "quota_exhausted"}) + "\n")
    row_b = tmp_path / "row-b.json"
    row_b.write_text(json.dumps({"ts": now, "outcome": "success"}) + "\n")
    q = shlex.quote(str(qfile))
    snap = f'snap="$(_neon_quota_snapshot {q})"\n'
    one = _run_neon_helper(
        DISPATCH_SH,
        snap + f"cat {shlex.quote(str(row_a))} >> {q}\n" + f'_neon_classify_failure {q} "$snap"\n',
        env,
    )
    assert one.stdout.strip() == "quota_exhausted", one.stderr
    qfile.write_text("")
    two = _run_neon_helper(
        DISPATCH_SH,
        snap + f"cat {shlex.quote(str(row_a))} {shlex.quote(str(row_b))} >> {q}\n"
        + f'_neon_classify_failure {q} "$snap"\n',
        env,
    )
    assert two.stdout.strip() == "terminal_error", two.stderr


# ---------------------------------------------------------------------------
# Review round 3 follow-ups: pinned gate, bound producer, quota append rule,
# receipt exclusion, head pin, output validation
# ---------------------------------------------------------------------------

def _pw_home() -> str:
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_dir


def test_r3_gate_location_is_pinned_and_ignores_caller_environment(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake_home = tmp_path / "fakehome"
    (fake_home / ".local" / "bin").mkdir(parents=True)
    other = _make_gate(tmp_path / "other-gate.py", json.dumps({"offered": True, "reason": "x", "expires_at": None}))
    _make_gate(bindir / "executor-headroom", json.dumps({"offered": True, "reason": "x", "expires_at": None}))
    env = _clean_env(
        tmp_path, bindir,
        CLAVAIN_NEON_GATE_CMD=str(other), NEON_GATE_CMD=str(other), HOME=str(fake_home),
    )
    assert "TEST_NEON_GATE_PIN" not in env
    res = _run_neon_helper(DISPATCH_SH, "_neon_gate_path\n_neon_operator_home\n", env)
    assert res.returncode == 0, res.stderr
    gate_path, home = res.stdout.split("\n")[:2]
    assert home == _pw_home()
    assert gate_path == f"{_pw_home()}/.local/bin/executor-headroom"
    assert str(fake_home) not in res.stdout and str(other) not in res.stdout


def test_r3_missing_pinned_gate_is_closed_despite_path_and_env(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _make_gate(bindir / "executor-headroom", json.dumps({"offered": True, "reason": "x", "expires_at": None}))
    missing = tmp_path / "no-such-gate"
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(missing), CLAVAIN_NEON_GATE_CMD=str(bindir / "executor-headroom"))
    res = _run_neon_helper(DISPATCH_SH, "if _neon_gate_offered; then echo open; else echo closed; fi", env)
    assert res.stdout.strip() == "closed", res.stderr


@pytest.mark.parametrize(
    "producer,packet,expected",
    [
        ("gpt-6.2-sol", None, "admit"),
        ("", None, "refuse"),
        ("gpt-6.2-sol", {"producer_identity": {"model": "gemini-3-pro", "model_identity": "gemini-3-pro"}}, "refuse"),
        ("gpt-6.2-sol", {"producer_identity": {"model": "gpt-6.2-sol", "model_identity": "gemini-4-neon"}}, "refuse"),
        ("gpt-6.2-sol", {"producer_identity": {"model": "gpt-6.2-sol", "model_identity": "gpt-6.2-sol"}}, "admit"),
    ],
)
def test_r3_bound_producer_is_checked_against_the_packet(tmp_path: Path, producer: str, packet: dict | None, expected: str):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    env = _clean_env(tmp_path, bindir)
    body = (
        f"PRODUCER_IDENTITY={shlex.quote(producer)}\n"
        f"REVIEW_PACKET_JSON={shlex.quote(json.dumps(packet) if packet else '')}\n"
        "if _neon_bound_producer_admitted; then echo admit; else echo refuse; fi\n"
    )
    res = _run_neon_helper(DISPATCH_SH, body, env)
    assert res.stdout.strip() == expected, res.stderr


def _quota_case(tmp_path: Path, mutate) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    env = _clean_env(tmp_path, bindir)
    qfile = Path(env["XDG_STATE_HOME"]) / "neon-executor" / "quota.jsonl"
    qfile.parent.mkdir(parents=True, exist_ok=True)
    now_ms = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)
    old = json.dumps({"time": now_ms - 3_600_000, "outcome": "ok"}) + "\n"
    qfile.write_text(old * 3)
    q = shlex.quote(str(qfile))
    snap = _run_neon_helper(DISPATCH_SH, f"_neon_quota_snapshot {q}\n", env)
    assert snap.returncode == 0, snap.stderr
    new_row = json.dumps({"time": now_ms + 1000, "outcome": "refused", "refusal_class": "quota_exhausted"}) + "\n"
    mutate(qfile, old, new_row)
    res = _run_neon_helper(
        DISPATCH_SH, f"_neon_classify_failure {q} {shlex.quote(snap.stdout.strip())}\n", env
    )
    return res.stdout.strip()


def test_r3_quota_pure_append_is_classified(tmp_path: Path):
    def append(q, old, new):
        with open(q, "a") as fh:
            fh.write(new)
    assert _quota_case(tmp_path, append) == "quota_exhausted"


def test_r3_quota_truncate_then_write_is_terminal(tmp_path: Path):
    def trunc(q, old, new):
        q.write_text(new)
    assert _quota_case(tmp_path, trunc) == "terminal_error"


def test_r3_quota_same_inode_rewrite_is_terminal(tmp_path: Path):
    def rewrite(q, old, new):
        # same inode, grown, but the earlier bytes changed
        q.write_text(old.replace("ok", "xx") * 3 + new)
    assert _quota_case(tmp_path, rewrite) == "terminal_error"


def test_r3_quota_replaced_file_is_terminal(tmp_path: Path):
    def replace(q, old, new):
        # a different inode: build the replacement beside it, then rename over
        fresh = q.with_name("quota.jsonl.new")
        fresh.write_text(old * 3 + new)
        os.replace(fresh, q)
    assert _quota_case(tmp_path, replace) == "terminal_error"


def test_r3_quota_unchanged_prior_row_is_terminal(tmp_path: Path):
    def nothing(q, old, new):
        pass
    assert _quota_case(tmp_path, nothing) == "terminal_error"


def test_r3_round_budget_reader_ignores_neon_rows():
    import importlib.util
    spec = importlib.util.spec_from_file_location("review_round_limit_t", ROOT / "scripts" / "review-round-limit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.eligible({"verdict": "FAIL"})
    assert not mod.eligible({"verdict": "FAIL", "reviewer_route": "neon-confined"})
    assert not mod.eligible({"verdict": "FAIL", "gate_review_eligible": False})


def test_r3_output_path_is_validated_before_any_executor_spend(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    base_sha, head_sha = _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_ic(bindir)
    _install_fake_neon_executor(bindir, invoke_log)
    open_gate = _make_gate(tmp_path / "gate.py", json.dumps({"offered": True, "reason": "p", "expires_at": None}))
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(open_gate))
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me\n")
    link = tmp_path / "out-link.md"
    link.symlink_to(victim)
    directory = tmp_path / "out-dir"
    directory.mkdir()
    for bad in (link, directory, tmp_path / "missing-parent" / "out.md"):
        res = subprocess.run(
            ["bash", str(_dispatch_for(env)), "--to", "neon", "--role-resolved", "--role", "cross-lab-review",
             "--producer-identity", "gpt-6.2-sol", "-C", str(repo), "-o", str(bad),
             "--repo", "owner/proj", "--repo-id", "repo-42", "--pr", "9", "--head", head_sha, "--base", base_sha, "Review"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        assert res.returncode != 0, bad
    assert victim.read_text() == "keep me\n"
    assert not [c for c in _read_jsonl(invoke_log) if c["tool"] == "neon-executor"]


def test_r3_wrapper_pins_the_expected_head(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    base_sha, head_sha = _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    _install_fake_neon_executor(bindir, invoke_log)
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Review this\n")
    env = _clean_env(tmp_path, bindir)

    def run(expect: str, out: Path):
        return subprocess.run(
            ["bash", str(NEON_REVIEW_SH), "-C", str(repo), "-o", str(out), "--prompt-file", str(prompt_file),
             "--expect-head", expect],
            env=env, capture_output=True, text=True, timeout=30,
        )

    bad = run(base_sha, tmp_path / "bad.md")
    assert bad.returncode != 0
    assert "not the expected commit" in bad.stderr
    assert not (tmp_path / "bad.md").exists()
    assert _read_jsonl(invoke_log) == []

    notsha = run("HEAD", tmp_path / "bad2.md")
    assert notsha.returncode != 0
    assert "full lowercase commit id" in notsha.stderr

    good = run(head_sha, tmp_path / "good.md")
    assert good.returncode == 0, good.stderr
    argv = _read_jsonl(invoke_log)[0]["argv"]
    assert argv[1] != str(repo)
