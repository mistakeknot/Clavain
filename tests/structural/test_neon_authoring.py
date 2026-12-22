"""Exercise authoring dispatch with real Git and local service doubles."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
AUTHOR_ROLES = ("routine-execution", "deep-execution", "planning", "frontier-planning")
CONFINED_ROLES = ("routine-execution", "deep-execution", "planning")
ALL_ROLES = yaml.safe_load((ROOT / "config/routing.yaml").read_text())["dispatch"]["roles"]
REVIEW_ROLES = ("cross-lab-review", "validation", "plan-review")
DISABLED = '{"provider":"codex","spawn":true,"coordinator":"thr_authorfixture"}'
EXPIRED = '{"provider":"none","spawn":false,"reason":"neon-expired"}'

FIXTURE_IC = """#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
if args[:2] == ["route", "record"]:
    sys.exit(0)
if real_ic := os.environ.get("FIXTURE_REAL_IC"):
    os.execv(real_ic, [real_ic, *args])
if args[:2] == ["route", "capabilities"] or args[:3] == ["--json", "route", "capabilities"]:
    print(json.dumps({
        "capabilities": [
            "dispatch_models",
            "producer_lab_exclusion",
            "model_aliases",
            "forbidden_model_enforcement",
            "role_effort_minimums",
        ],
        "schema_version": 1,
    }))
    sys.exit(0)
if args[:3] != ["--json", "route", "dispatch"]:
    sys.exit(1)
flags = dict(arg[2:].split("=", 1) for arg in args[3:] if arg.startswith("--") and "=" in arg)
role = flags["role"]
policy = Path(flags["policy"])
context = json.loads(Path(flags["context-file"]).read_text()) if "context-file" in flags else {}
frontier = role == "frontier-planning" or "foundational-invariants" in (context.get("reasons") or [])
profile = {
    "role": "frontier-planning" if frontier else role,
    "backend": "claude",
    "model": "claude-opus-5-5",
    "model_identity": "claude-opus-5-5",
    "reasoning_effort": "high",
}
print(json.dumps({
    "requested_role": role,
    "profile_ref": "fixture-opus",
    "profile": profile,
    "policy_source": str(policy),
    "policy_hash": hashlib.sha256(policy.read_bytes()).hexdigest(),
    "frontier_required": frontier,
    "fallback_chain": [],
}))
"""


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.fixture(params=[
    pytest.param(False, id="resolver-fixture"),
    pytest.param(True, id="real-ic", marks=pytest.mark.requires_ic),
])
def slice_dispatch(tmp_path, request):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "config", "user.name", "Fixture")
    git(source, "config", "user.email", "fixture@example.invalid")
    git(source, "config", "commit.gpgsign", "false")
    (source / "task.txt").write_text("base\n")
    git(source, "add", "task.txt")
    git(source, "commit", "-qm", "base")
    base = git(source, "rev-parse", "HEAD")
    (source / "task.txt").write_text("slice\n")
    git(source, "commit", "-qam", "slice", "--author=gemini-4-neon <neon@example.invalid>")
    patch = tmp_path / "fixture.patch"
    patch.write_text(git(source, "format-patch", "-1", "--stdout") + "\n")
    # Keep the original checkout at the base, with an uncommitted edit that the
    # launcher and the returned review branch must never copy.
    git(source, "checkout", "--detach", base)
    (source / "task.txt").write_text("working tree\n")
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Edit task.txt only.\n")
    output = tmp_path / "output.json"
    calls = tmp_path / "calls"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scripts = {
        "ic": FIXTURE_IC,
        "executor-headroom": """#!/bin/bash
printf 'pick %s\n' "$*" >> "$CALLS"
if [[ "${EXPIRE_AFTER_PICK:-0}" == 1 && $(wc -l < "$CALLS") -gt 1 ]]; then
    printf '%s\n' '{"provider":"none","spawn":false,"reason":"neon-expired"}'
    exit 1
fi
printf '%s\n' "$PICK"
exit "${PICK_EXIT:-0}"
""",
        "neon-executor": """#!/bin/bash
printf 'launcher %s\n' "$1" >> "$CALLS"
if [[ "${LAUNCHER_EXIT:-0}" != 0 ]]; then exit "$LAUNCHER_EXIT"; fi
[[ "$1" == run && "$3" == "$PROMPT" && $(cat -- "$2/task.txt") == base ]] || exit 2
mkdir -- "$4"
cp -- "$PATCH" "$4/patch.diff"
""",
        "claude": """#!/bin/bash
if [[ "$1" == --version ]]; then
    echo '2.1.317 (Claude Code)'
    exit 0
fi
echo 'ordinary claude' >> "$CALLS"
echo '{"type":"result","subtype":"success","is_error":false,"result":"ordinary Claude result"}'
""",
        "codex": "#!/bin/bash\n[[ \"$1\" != --version ]] || echo 'codex-cli 0.153.3'\nexit 1\n",
    }
    for name, body in scripts.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)

    env = os.environ.copy()
    for key in list(env):
        if key.startswith(("CLAVAIN_", "BB_")) or key == "NEON_SEAT":
            del env[key]
    env.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        CALLS=str(calls), PATCH=str(patch), PROMPT=str(prompt),
        BB_THREAD_ID="thr_authorfixture", CLAVAIN_NEON_SCRATCH_DIR=str(tmp_path),
        CLAVAIN_POOL_HEADROOM="0", CLAVAIN_CONTEXT_GATEWAY_MODE="off",
        FIXTURE_REAL_IC=shutil.which("ic") if request.param else "",
        PICK='{"provider":"neon","spawn":true,"coordinator":"thr_authorfixture"}',
    )

    def dispatch(role, *options, state=None, neon=True):
        args = ["bash", str(ROOT / "scripts/dispatch.sh"), "--role", role,
                "-C", str(source), "--prompt-file", str(prompt), "-o", str(output)]
        if neon:
            args.append("--neon-code-slice")
        return subprocess.run(
            [*args, *options], env={**env, **(state or {})},
            capture_output=True, check=False, timeout=25,
        )

    return dispatch, output, calls, source, base


@pytest.mark.parametrize("role", CONFINED_ROLES)
def test_authoring_returns_confined_branch(slice_dispatch, role):
    dispatch, output, calls, source, base = slice_dispatch
    result = dispatch(role)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(output.read_text())
    checkout = Path(receipt["checkout"])
    assert checkout.is_relative_to(output.parent)
    assert receipt["producer_identity"] == "gemini-4-neon"
    assert receipt["role"] == role
    assert receipt["source_head"] == base
    assert receipt["head"] == git(checkout, "rev-parse", "HEAD")
    assert receipt["branch"] == git(checkout, "branch", "--show-current")
    assert git(checkout, "show", "-s", "--format=%an") == "gemini-4-neon"
    assert git(checkout, "remote") == ""
    assert Path(receipt["patch"]).is_file()
    assert (source / "task.txt").read_text() == "working tree\n"
    assert calls.read_text().splitlines()[-1] == "launcher run"


@pytest.mark.parametrize("role", [
    "coordination", "coordinator-seat", "steward", "standing-driver",
    "main-session", "main-integrator", "cross-lab-review", "validation", "plan-review",
])
def test_refuses_non_authoring_seats(slice_dispatch, role):
    dispatch, output, calls, _, _ = slice_dispatch
    result = dispatch(role)
    assert result.returncode != 0
    assert b"--neon-code-slice requires an authoring or planning role" in result.stderr
    assert not calls.exists()
    assert not output.exists()


def test_busy_is_terminal_and_retains_original_checkout(slice_dispatch):
    dispatch, output, calls, source, base = slice_dispatch
    result = dispatch("planning", state={"LAUNCHER_EXIT": "75"})
    assert result.returncode == 75, result.stderr
    assert calls.read_text().splitlines()[-1] == "launcher run"
    assert not output.exists()
    assert git(source, "rev-parse", "HEAD") == base


def test_dry_run_resolves_neon_without_launching(slice_dispatch):
    dispatch, output, calls, _, _ = slice_dispatch
    result = dispatch("planning", "--dry-run")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["backend"] == "neon-executor"
    assert "launcher" not in calls.read_text()
    assert not output.exists()


@pytest.mark.parametrize("role, elevated", [
    ("frontier-planning", False),
    ("planning", True),
    ("routine-execution", True),
])
def test_frontier_required_keeps_the_canonical_route(slice_dispatch, role, elevated):
    dispatch, output, calls, _, _ = slice_dispatch
    options = []
    if elevated:
        context = output.parent / "frontier.json"
        context.write_text(json.dumps({
            "reasons": ["foundational-invariants"],
            "rationale": "The fixture requires a frontier model.",
        }))
        options = ["--context-file", str(context)]
    ordinary = dispatch(role, "--dry-run", *options, neon=False)
    opted_in = dispatch(role, "--dry-run", *options)
    assert ordinary.returncode == opted_in.returncode == 0, opted_in.stderr
    assert (opted_in.stdout, opted_in.stderr) == (ordinary.stdout, ordinary.stderr)
    assert not calls.exists()
    assert not output.exists()


def test_expiry_during_snapshot_declines_before_launch(slice_dispatch):
    dispatch, output, calls, _, _ = slice_dispatch
    result = dispatch("planning", state={"EXPIRE_AFTER_PICK": "1"})
    assert result.returncode == 0, result.stderr
    events = calls.read_text().splitlines()
    assert len(events) == 3
    assert all(event.startswith("pick ") for event in events[:2])
    assert events[2] == "ordinary claude"
    assert "ordinary Claude result" in output.read_text()
    assert not list(output.parent.glob("neon-authoring-*"))


@pytest.mark.parametrize("flags", [
    ("--sandbox", "read-only"),
    ("--context-gateway", "required"),
    ("--no-tools",),
    ("--via", "bb"),
])
def test_incompatible_execution_contract_refuses_before_picker(slice_dispatch, flags):
    dispatch, output, calls, _, _ = slice_dispatch
    result = dispatch("planning", *flags)
    assert result.returncode == 2
    assert b"requires a direct workspace-write brief" in result.stderr
    assert not calls.exists()
    assert not output.exists()


@pytest.mark.parametrize("state", [
    {"PICK": '{"provider":"neon","spawn":true,"coordinator":"thr_other"}'},
    {"PICK": '{}\n{"provider":"neon","spawn":true,"coordinator":"thr_authorfixture"}'},
])
def test_closed_gate_matches_ordinary_dispatch(slice_dispatch, state):
    dispatch, output, calls, _, _ = slice_dispatch
    ordinary = dispatch("planning", "--dry-run", neon=False)
    closed = dispatch("planning", "--dry-run", state=state)
    assert ordinary.returncode == closed.returncode == 0, (ordinary.stderr, closed.stderr)
    assert closed.stdout == ordinary.stdout
    assert closed.stderr == ordinary.stderr
    assert "launcher" not in calls.read_text()
    assert not output.exists()


@pytest.mark.parametrize("role", ALL_ROLES)
@pytest.mark.parametrize("state", [{"PICK": DISABLED}, {"PICK": EXPIRED, "PICK_EXIT": "1"}],
                         ids=["disabled", "expired"])
def test_existing_role_golden_output(slice_dispatch, role, state):
    dispatch, output, calls, _, _ = slice_dispatch
    extra = ["--producer-identity", "gpt-6.2-sol"] if role in REVIEW_ROLES else []
    ordinary = dispatch(role, "--dry-run", *extra, neon=False)
    actual = dispatch(role, "--dry-run", *extra, state=state, neon=role in AUTHOR_ROLES)
    assert (actual.returncode, actual.stdout, actual.stderr) == (
        ordinary.returncode, ordinary.stdout, ordinary.stderr,
    )
    if calls.exists():
        assert "launcher" not in calls.read_text()
    assert not output.exists()
