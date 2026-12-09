"""Tests for the confined Neon cross-lab review route in scripts/dispatch.sh.

Uses only fake ic, fake claude, fake codex, fake neon-executor, and fake gate
commands under tmp_path. No network, no real Neon binary, and no ambient host
state are used.
"""
from __future__ import annotations

import datetime
import json
import os
import hashlib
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
    home = Path(env["HOME"])
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    fixture_bin = Path(env["PATH"].split(os.pathsep)[0])
    for tool in ("ic", "neon-executor"):
        source = fixture_bin / tool
        dest = local_bin / tool
        if source.is_file() and not dest.exists():
            dest.symlink_to(source)
    wrapper = target.with_name("neon-review.sh")
    original = wrapper.read_text()
    pinned, count = re.subn(
        r"(?ms)^_neon_operator_home\(\) \{\n.*?^\}",
        lambda _: "_neon_operator_home() { printf '%s\\n' " + shlex.quote(str(home)) + "; }",
        original,
        count=1,
    )
    assert count == 1
    wrapper.write_text(pinned)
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
            "_neon_load_helpers",
            "_neon_gate_path",
            "_neon_gate_offered",
            "_neon_producer_excluded",
            "_neon_bound_producer_admitted",
            "_neon_inject_candidates",
        ],
    )
    if env.get("TEST_NEON_GATE_PIN"):
        defs = _patch_gate_pin(defs + "\n", env["TEST_NEON_GATE_PIN"])
    script = (
        "set -euo pipefail\n"
        f"DISPATCH_SCRIPT_DIR={shlex.quote(str(dispatch_path.parent))}\n"
        f"source {shlex.quote(str(dispatch_path.with_name('neon-review.sh')))}\n"
        f"{defs}\n{bash_body}\n"
    )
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

if "list" in args:
    evidence = Path(__file__).resolve().with_name("producer-record.json")
    print(json.dumps([{{"context_json": evidence.read_text()}}] if evidence.is_file() else []))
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
    prior_output: Path | None = None,
) -> Path:
    script = f"""#!/usr/bin/env python3
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
checkout = Path(args[1])
old_output = {str(prior_output) if prior_output else None!r}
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
        "prior_output": Path(old_output).read_text() if old_output else None,
        "head": subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip(),
        "remote": subprocess.check_output(["git", "-C", str(checkout), "remote"], text=True).strip(),
        "template_marker": (checkout / ".git/template-marker").exists(),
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
# Mutation checks for (a) and (c)
# ---------------------------------------------------------------------------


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


def test_r3_round_budget_reader_ignores_neon_rows():
    import importlib.util
    spec = importlib.util.spec_from_file_location("review_round_limit_t", ROOT / "scripts" / "review-round-limit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.eligible({"verdict": "FAIL"})
    assert not mod.eligible({"verdict": "FAIL", "reviewer_route": "neon-confined"})
    assert not mod.eligible({"verdict": "FAIL", "gate_review_eligible": False})


def test_resolved_neon_requires_producer_evidence_before_gate(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "gate-calls"
    gate = _make_gate(tmp_path / "gate.py", '{"offered":true}', count_file=calls)
    _install_fake_ic(bindir)
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(gate))
    result = subprocess.run(
        ["bash", str(_dispatch_for(env)), "--role-resolved", "--role", "cross-lab-review",
         "--to", "neon", "--producer-identity", "gpt-6.2-sol", "-o", str(tmp_path / "review.md"), "Review"],
        env=env, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "verified producer evidence" in result.stderr
    assert not calls.exists(), "unverified producer called the review gate"


def _write_producer_packet(case, *, backend="codex", model="gpt-6.2-sol", actual_head=None):
    profile = {
        "role": "routine-execution",
        "backend": backend,
        "model": model,
        "model_identity": model,
        "reasoning_effort": "high",
    }
    record = {
        "state": "completed",
        "terminal": True,
        "result": {"exit_code": 0},
        "dispatch_id": "producer",
        "attempt_id": "producer-attempt",
        "checkout": {"before": case["base"], "after": actual_head or case["head"]},
        "execution": profile,
        "resolved_route": {"policy_hash": "a" * 64},
        "resolved_profile": {"profile_ref": "author", "profile": profile},
    }
    source = case["bin"] / "producer-record.json"
    source.write_text(json.dumps(record))
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    packet = case["packet"]
    packet.write_text("Review only the exact change.\n")
    packet.with_name("manifest.json").write_text(json.dumps({
        "packet_sha256": hashlib.sha256(packet.read_bytes()).hexdigest(),
        "sources": [{"role": "producer_receipt", "path": str(source), "sha256": source_sha}],
        "producer_receipt_sha256": source_sha,
        "producer_identity": dict(profile, attempt_id=record["attempt_id"]),
        "changes": [{"repo": str(case["repo"]), "base": case["base"], "head": case["head"]}],
    }))


@pytest.fixture
def neon_case(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    repo = tmp_path / "repo"
    base, head = _init_git_repo(repo)
    invoke_log = tmp_path / "invocations.jsonl"
    gate = _make_gate(tmp_path / "gate.py", '{"offered":true}', count_file=tmp_path / "gate-count")
    _install_fake_ic(bindir)
    _install_fake_claude(bindir, invoke_log)
    _install_fake_codex(bindir, invoke_log)
    _install_fake_neon_executor(bindir, invoke_log)
    case = {
        "dir": tmp_path, "bin": bindir, "repo": repo, "base": base, "head": head,
        "packet": tmp_path / "packet.md", "output": tmp_path / "review.md",
        "calls": invoke_log, "gate_count": tmp_path / "gate-count",
        "env": _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(gate)),
    }
    _write_producer_packet(case)
    return case


def _run_review(case, *, extra=(), resolved=False, output=None, producer="gpt-6.2-sol"):
    engine = ["--role-resolved", "--to", "neon"] if resolved else []
    return subprocess.run(
        ["bash", str(_dispatch_for(case["env"])), *engine,
         "--role", "cross-lab-review", "--producer-identity", producer,
         "-C", str(case["repo"]), "-o", str(output or case["output"]),
         "--repo", "owner/proj", "--repo-id", "42", "--pr", "9",
         "--head", case["head"], "--base", case["base"], "--review-packet", str(case["packet"]),
         *extra],
        env=case["env"], capture_output=True, text=True, timeout=60,
    )


def test_verified_neon_review_writes_only_advisory_receipt(neon_case):
    case = neon_case
    result = _run_review(case)
    assert result.returncode == 0, result.stderr
    [call] = _read_jsonl(case["calls"])
    assert call["tool"] == "neon-executor"
    assert call["head"] == case["head"]
    assert call["remote"] == ""
    assert case["gate_count"].read_text() == "2"
    assert case["output"].stat().st_mode & 0o777 == 0o600
    store = Path(case["env"]["CLAVAIN_REVIEW_RECEIPT_DIR"])
    assert not (store / "owner__proj").exists()
    [receipt] = (store / "advisory" / "owner__proj").glob("*.json")
    data = json.loads(receipt.read_text())
    assert data["reviewer_identity"] == "gemini-4-neon"
    assert data["reviewer_route"] == "neon-confined"
    assert data["gate_review_eligible"] is False
    assert data["head_sha"] == case["head"]
    [run] = _read_jsonl(Path(case["env"]["CLAVAIN_DISPATCH_RECEIPT_FILE"]))
    assert (run["backend"], run["model"], run["gate_review_eligible"]) == ("neon", "gemini-4-neon", False)


def test_closed_gate_with_valid_evidence_preserves_claude_route(neon_case):
    case = neon_case
    case["env"]["CLAVAIN_NEON_ROUTE"] = "0"
    result = _run_review(case)
    assert result.returncode == 0, result.stderr
    assert [call["tool"] for call in _read_jsonl(case["calls"])] == ["claude"]
    assert not case["gate_count"].exists()


@pytest.mark.parametrize("problem", ["wrong-head", "google", "missing-authority", "mismatched-authority"])
def test_resolved_child_rejects_wrong_producer_evidence_before_gate(neon_case, problem):
    case = neon_case
    producer = "gpt-6.2-sol"
    if problem == "wrong-head":
        _write_producer_packet(case, actual_head=case["base"])
    elif problem == "google":
        producer = "gemini-4-neon"
        _write_producer_packet(case, backend="neon", model=producer)
    else:
        path = case["bin"] / "producer-record.json"
        authoritative = path.with_name("authoritative-route.json")
        record = json.loads(path.read_text())
        if problem == "mismatched-authority":
            record["checkout"]["after"] = case["base"]
        authoritative.write_text(json.dumps(record))
        fake_ic = case["bin"] / "ic"
        fixture = fake_ic.read_text()
        if problem == "missing-authority":
            fake_ic.write_text(fixture.replace('evidence.is_file()', 'False', 1))
        else:
            fake_ic.write_text(fixture.replace('producer-record.json', authoritative.name, 1))
    result = _run_review(case, resolved=True, producer=producer)
    assert result.returncode != 0
    assert "verified producer evidence" in result.stderr or "not independent" in result.stderr
    assert not case["gate_count"].exists()
    assert _read_jsonl(case["calls"]) == []


def test_terminal_neon_result_never_uses_other_runs_quota(neon_case):
    case = neon_case
    case["output"].write_text("Prior output\n")
    _install_fake_neon_executor(
        case["bin"], case["calls"], exit_code=1, prior_output=case["output"],
        quota_row={"ts": "__NOW__", "refusal_class": "quota_exhausted"},
    )
    result = _run_review(case)
    assert result.returncode != 0
    assert "fallback suppressed" in result.stderr
    [call] = _read_jsonl(case["calls"])
    assert call["tool"] == "neon-executor"
    assert call["prior_output"] == case["output"].read_text() == "Prior output\n"


@pytest.mark.parametrize("reason", ["secret", "scanner-error"])
def test_neon_does_not_publish_unscanned_output(neon_case, reason):
    case = neon_case
    case["output"].write_text("Prior output\n")
    canary = "synthetic-bearer-for-scan-test"
    case["env"]["ANTHROPIC_AUTH_TOKEN"] = canary
    body = f"Review {canary if reason == 'secret' else 'completed'}\n\nVERDICT: PASS\n"
    _install_fake_neon_executor(case["bin"], case["calls"], review_body=body)
    if reason == "scanner-error":
        scanner = _dispatch_for(case["env"]).with_name("token-leak-scan.py")
        scanner.write_text(
            "import sys\n"
            "sys.exit(2 if any(p.endswith('staged-review.md') for p in sys.argv) else 0)\n"
        )
    result = _run_review(case)
    assert result.returncode != 0, result.stderr
    [call] = _read_jsonl(case["calls"])
    assert call["tool"] == "neon-executor" and not call["seen_tokens"]
    assert case["output"].read_text() == "Prior output\n"
    assert canary not in result.stderr + result.stdout


def test_neon_snapshot_ignores_host_git_configuration(neon_case):
    case = neon_case
    template = case["dir"] / "template"
    template.mkdir()
    (template / "template-marker").touch()
    case["env"].update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="init.templateDir",
                       GIT_CONFIG_VALUE_0=str(template))
    result = _run_review(case)
    assert result.returncode == 0, result.stderr
    [call] = _read_jsonl(case["calls"])
    assert call["head"] == case["head"] and call["remote"] == ""
    assert not call["template_marker"]


def test_neon_round_admission_checks_without_consuming(neon_case):
    case = neon_case
    flags = case["dir"] / "round-flags"
    checker = _dispatch_for(case["env"]).with_name("review-round-limit.py")
    checker.write_text(
        f"from pathlib import Path\nimport sys\n"
        f"with Path({str(flags)!r}).open('a') as f:\n"
        "    f.write(('check-only' if '--check-only' in sys.argv else 'consume') + '\\n')\n"
    )
    result = _run_review(case, extra=("--bead", "example-bead"))
    assert result.returncode == 0, result.stderr
    assert flags.read_text().splitlines() == ["check-only", "check-only"]
    assert [call["tool"] for call in _read_jsonl(case["calls"])] == ["neon-executor"]


def test_neon_refuses_unsafe_output_before_execution(neon_case):
    case = neon_case
    victim = case["dir"] / "victim"
    victim.write_text("preserve\n")
    link = case["dir"] / "link"
    link.symlink_to(victim)
    result = _run_review(case, output=link)
    assert result.returncode != 0
    assert "output path is not a plain file" in result.stderr
    assert case["gate_count"].read_text() == "2"
    assert _read_jsonl(case["calls"]) == []
    assert victim.read_text() == "preserve\n"


def test_neon_ignores_caller_executor_override(neon_case):
    case = neon_case
    caller_log = case["dir"] / "caller-executor"
    fake = _install_fake_neon_executor(case["bin"], caller_log, name="caller-neon")
    case["env"]["CLAVAIN_NEON_EXECUTOR"] = str(fake)
    result = _run_review(case)
    assert result.returncode == 0, result.stderr
    assert [call["tool"] for call in _read_jsonl(case["calls"])] == ["neon-executor"]
    assert not caller_log.exists()


@pytest.mark.parametrize("flags", [["--review-scratch"], ["-s", "workspace-write"]])
def test_resolved_neon_refuses_write_capable_mode_before_gate(neon_case, flags):
    result = _run_review(neon_case, resolved=True, extra=flags)
    assert result.returncode != 0
    assert "requires read-only review" in result.stderr
    assert not neon_case["gate_count"].exists()
    assert not neon_case["calls"].exists()


def test_snapshot_rejects_checkout_that_moved(neon_case):
    case = neon_case
    subprocess.run(
        ["git", "-C", str(case["repo"]), "checkout", "--detach", case["base"]],
        check=True, capture_output=True,
    )
    result = _run_review(case)
    assert result.returncode != 0
    assert "not the receipted --head" in result.stderr
    assert not case["calls"].exists()


def test_disabled_neon_preserves_candidate_bytes_for_every_role(tmp_path):
    import yaml

    bindir = tmp_path / "bin"
    bindir.mkdir()
    gate = _make_gate(tmp_path / "gate", '{"offered":true}', count_file=tmp_path / "gate-count")
    env = _clean_env(tmp_path, bindir, TEST_NEON_GATE_PIN=str(gate), CLAVAIN_NEON_ROUTE="0")
    roles = yaml.safe_load(POLICY_PATH.read_text())["dispatch"]["roles"]
    golden = '{ "profile_ref": "original", "profile": { "model": "claude-opus-5-5" } }'
    checks = "\n".join(
        f'[[ "$(_neon_inject_candidates {shlex.quote(role)} "$original" gpt-6.2-sol)" == "$original" ]]'
        for role in roles
    )
    result = _run_neon_helper(DISPATCH_SH, f"original={shlex.quote(golden)}\n{checks}", env)
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "gate-count").exists()
