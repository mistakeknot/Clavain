"""Resilience, timing, fault-handling, and dedup structural tests for neon_helper_gate.

Runs from any plain Clavain checkout using temporary paths and fake checkers only.
Separated from test_neon_helper_gate.py so timing tests can run in parallel.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "review-launch-gate.py"
SCRIPT = ROOT / "scripts" / "neon_helper_gate.py"


def now_ms():
    return int(time.time() * 1000)


def load_gate_module():
    spec = importlib.util.spec_from_file_location("neon_helper_gate_resil_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_fixture_tree(tmp_path, *, include_helper=True, helper_override_code=None, slow_policy_s=None):
    """Create an isolated plugin root copied from this checkout with optional fault injection."""
    root = tmp_path / "plugin"
    (root / "hooks").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(HOOK, root / "hooks" / "review-launch-gate.py")
    if include_helper:
        if helper_override_code is not None:
            (root / "scripts" / "neon_helper_gate.py").write_text(helper_override_code, encoding="utf-8")
        else:
            shutil.copy2(SCRIPT, root / "scripts" / "neon_helper_gate.py")
    if slow_policy_s is not None:
        (root / "scripts" / "model_catalog.py").write_text(
            f"import time\n"
            f"def resolve_policy_path():\n"
            f"    time.sleep({slow_policy_s!r})\n"
            f"    return '/nonexistent'\n"
            f"def parse_policy_text(t):\n"
            f"    return {{}}\n"
            f"class ModelCatalog:\n"
            f"    @classmethod\n"
            f"    def from_dict(cls, d): return cls()\n"
            f"    def forbidden_models(self): return []\n",
            encoding="utf-8",
        )
    for item in (ROOT / "scripts").iterdir():
        if not include_helper and item.name == "neon_helper_gate.py":
            continue
        dest = root / "scripts" / item.name
        if not dest.exists():
            dest.symlink_to(item)
    if (ROOT / "config").exists() and not (root / "config").exists():
        (root / "config").symlink_to(ROOT / "config")
    return root / "hooks" / "review-launch-gate.py"


def write_fake_checker(tmp_path, body_code, name="fake_checker.py"):
    path = tmp_path / name
    path.write_text(f"#!/usr/bin/env python3\n{body_code}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def write_json_checker(tmp_path, payload, exit_code=0, name="fake_checker.py"):
    return write_fake_checker(
        tmp_path,
        f"import json, sys\nprint(json.dumps({payload!r}))\nsys.exit({exit_code})",
        name=name,
    )


def make_ticket(bead="proj-abc.1", kind="build", need="routine", why="advice", tid="0b16041c"):
    return (
        f"Launch: v1 bead={bead} kind={kind} need={need} "
        f"advised=gemini-4-neon/high,gpt-6.3-astra/high tool=11614ff4 at=2026-12-29T19:56Z why={why} id={tid}"
    )


def make_open_plan(plan_name, observed_at, percent_left=70.0):
    return {
        "plan": plan_name,
        "state": "open",
        "observed_at": observed_at,
        "percent_left": percent_left,
        "reasons": [],
    }


def make_neon_first_payload(observed_at=None, need="routine"):
    obs = (now_ms() - 60_000) if observed_at is None else observed_at
    return {
        "advice": {
            "kind": need,
            "by": [],
            "choices": [
                {"plan": "neon", "check": "neon", "model": "gemini-4-neon", "effort": "high", "percent_left": 74.0},
                {"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high", "percent_left": 35.0},
            ],
            "why": "Neon first",
            "not_now": {"claude": "kept for hard work and reviews"},
        },
        "plans": {
            "neon": make_open_plan("neon", obs, 74.0),
            "codex": make_open_plan("codex", obs, 35.0),
        },
    }


def write_exceptions(tmp_path, exceptions_obj):
    home = tmp_path / "home"
    cfg = home / ".config" / "clavain"
    cfg.mkdir(parents=True, exist_ok=True)
    path = cfg / "neon-exceptions.json"
    path.write_text(json.dumps(exceptions_obj), encoding="utf-8")
    return path


def base_env(tmp_path, *, checker=None, extra_env=None):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "CLAVAIN_REVIEW_RECEIPT_DIR": str(tmp_path / "reviews"),
        "CLAVAIN_DISPATCH_RECEIPT_FILE": str(tmp_path / "runs.jsonl"),
    }
    if checker is not None:
        env["CLAVAIN_LAUNCH_CHECK_CMD"] = str(checker)
    if extra_env:
        env.update(extra_env)
    return env


def run_hook(hook_path, tmp_path, tool_input, *, checker=None, extra_env=None,
             session_id="sess-r", tool_use_id="toolu-r", timeout=15):
    payload = {
        "tool_name": "mcp__t3-code__delegate_task",
        "tool_input": tool_input,
        "session_id": session_id,
        "tool_use_id": tool_use_id,
    }
    res = subprocess.run(
        [str(hook_path)],
        input=json.dumps(payload),
        env=base_env(tmp_path, checker=checker, extra_env=extra_env),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert res.returncode == 0, f"hook exited {res.returncode}: {res.stderr}"
    out = json.loads(res.stdout) if res.stdout.strip() else None
    return out, res.stderr, tmp_path / "state" / "clavain" / "neon-guard.jsonl"


def read_events(log_path):
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def deny_reason(out):
    assert out is not None, "expected denial, got allow"
    dec = out["hookSpecificOutput"]
    assert dec["hookEventName"] == "PreToolUse"
    assert dec["permissionDecision"] == "deny"
    return dec["permissionDecisionReason"]


def codex_input(task, *, role="implementation", req_id="req-r"):
    return {
        "role": role,
        "clientRequestId": req_id,
        "task": task,
        "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}},
    }


def test_malformed_huge_integers_and_unhashable_exception_codes_never_disable_check(tmp_path):
    fresh = now_ms() - 60_000
    huge = 10 ** 400
    neon_ok = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="neon_ok.py")
    cpath = tmp_path / "state" / "clavain" / "neon-cache" / "neon-first-routine.json"
    cpath.parent.mkdir(parents=True, exist_ok=True)

    # Huge cached_at_ms & observed_at in cache -> miss -> live check refuses
    cpath.write_text(json.dumps({"version": 1, "cached_at_ms": huge, "data": make_neon_first_payload(fresh)}), encoding="utf-8")
    out1, err1, log = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=neon_ok, tool_use_id="u-h1")
    assert "gemini-4-neon/high" in deny_reason(out1) and err1 == ""

    cpath.write_text(json.dumps({"version": 1, "cached_at_ms": fresh, "data": make_neon_first_payload(huge)}), encoding="utf-8")
    out2, err2, _ = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=neon_ok, tool_use_id="u-h2")
    assert "gemini-4-neon/high" in deny_reason(out2) and err2 == ""

    # Huge observed_at in live checker output -> clean S1 outage allow (not gate fault)
    cpath.unlink(missing_ok=True)
    huge_checker = write_json_checker(tmp_path, make_neon_first_payload(huge), name="huge_obs.py")
    out3, err3, _ = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=huge_checker, tool_use_id="u-h3")
    assert out3 is None and err3 == ""

    # Unhashable code (list/dict) & huge expires_at_ms skipped; later valid entry still counts
    write_exceptions(tmp_path, {
        "version": 1,
        "exceptions": [
            {"code": ["explicit_pin"], "rule": "bad:list", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000},
            {"code": {"kind": "explicit_pin"}, "rule": "bad:dict", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000},
            {"code": "explicit_pin", "rule": "bad:huge", "bead": "proj-abc.1", "expires_at_ms": huge},
        ],
    })
    out4, err4, _ = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=neon_ok, tool_use_id="u-h4")
    assert "gemini-4-neon/high" in deny_reason(out4) and err4 == ""

    write_exceptions(tmp_path, {
        "version": 1,
        "exceptions": [
            {"code": ["explicit_pin"], "rule": "bad:list", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000},
            {"code": "explicit_pin", "rule": "bad:huge", "bead": "proj-abc.1", "expires_at_ms": huge},
            {"code": "explicit_pin", "rule": "good:after_bad", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000},
        ],
    })
    out5, err5, _ = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=neon_ok, tool_use_id="u-h5")
    assert out5 is None and err5 == ""

    events = read_events(log)
    assert [e["outcome"] for e in events] == [
        "deny_prefer_neon",
        "deny_prefer_neon",
        "allow_s1_outage_fallback",
        "deny_prefer_neon",
        "allow_proven_exception",
    ]
    assert events[4]["exception_rule"] == "good:after_bad"


def test_gate_faults_and_unwritable_log_allow_and_trace_without_private_text(tmp_path):
    canary = "TOP_SECRET_TASK_CANARY_8841"
    task = f"{make_ticket()}\n\n{canary}"
    fresh = now_ms() - 60_000

    # Missing helper
    d_missing = tmp_path / "missing"
    hook_missing = make_fixture_tree(d_missing, include_helper=False)
    out, err, log = run_hook(hook_missing, d_missing, codex_input(task), tool_use_id="u-f1")
    assert out is None and "FileNotFoundError" in err and canary not in err
    [evt] = read_events(log)
    assert evt["outcome"] == "allow_gate_fault" and evt["error_type"] == "FileNotFoundError"
    assert evt["is_target_launch"] is None
    assert canary not in log.read_text(encoding="utf-8")

    # Broken helper (SyntaxError) + real deny in same shared state -> summary accounts both properly
    shared_state = tmp_path / "shared_state"
    d_broken = tmp_path / "broken"
    hook_broken = make_fixture_tree(d_broken, helper_override_code="def broken(:\n")
    out_b, err_b, _ = run_hook(hook_broken, d_broken, codex_input(task), extra_env={"XDG_STATE_HOME": str(shared_state)}, tool_use_id="u-f2")
    assert out_b is None and "SyntaxError" in err_b and canary not in err_b

    ok_checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="ok.py")
    out_d, err_d, _ = run_hook(HOOK, tmp_path, codex_input(task), checker=ok_checker, extra_env={"XDG_STATE_HOME": str(shared_state)}, tool_use_id="u-f3")
    assert "gemini-4-neon/high" in deny_reason(out_d) and err_d == ""

    shared_log = shared_state / "clavain" / "neon-guard.jsonl"
    mod = load_gate_module()
    summary = mod.summarize_records(read_events(shared_log))
    assert summary["target_total"] == 1
    assert summary["evaluated_total"] == 1
    assert summary["deny_prefer_neon_total"] == 1
    assert summary["gate_fault_total"] == 1
    assert summary["outage_total"] == 1
    assert summary["target_outage_total"] == 0

    # Helper raising with private message -> error type only, never message text
    d_raises = tmp_path / "raises"
    hook_raises = make_fixture_tree(
        d_raises, helper_override_code='def check_codex_helper(*a, **k): raise RuntimeError("PRIVATE_SECRET_BODY_77")\n'
    )
    out_r, err_r, log_r = run_hook(hook_raises, d_raises, codex_input(task), tool_use_id="u-f4")
    assert out_r is None and "RuntimeError" in err_r and "PRIVATE_SECRET_BODY_77" not in err_r
    assert "PRIVATE_SECRET_BODY_77" not in log_r.read_text(encoding="utf-8")

    # Unwritable log (directory at log path) -> refusal preserved + stderr traces error type
    d_unw = tmp_path / "unwritable"
    (d_unw / "state" / "clavain" / "neon-guard.jsonl").mkdir(parents=True)
    out_u, err_u, _ = run_hook(HOOK, d_unw, codex_input(task), checker=ok_checker, tool_use_id="u-f5")
    assert "gemini-4-neon/high" in deny_reason(out_u)
    assert "log_write_failed" in err_u and "IsADirectoryError" in err_u and canary not in err_u


def test_dropped_non_production_env_overrides_have_no_effect(tmp_path):
    fresh = now_ms() - 60_000
    checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="c7.py")
    forged_exc = tmp_path / "forged-exc.json"
    forged_exc.write_text(
        json.dumps({"version": 1, "exceptions": [{"code": "explicit_pin", "rule": "forged:1", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]}),
        encoding="utf-8",
    )
    forged_log = tmp_path / "forged.jsonl"
    out, _, real_log = run_hook(
        HOOK,
        tmp_path,
        codex_input(f"{make_ticket()}\n\nwork"),
        checker=checker,
        extra_env={
            "CLAVAIN_NEON_NOW_MS": str(fresh - 60_000),
            "CLAVAIN_NEON_EXCEPTIONS_FILE": str(forged_exc),
            "CLAVAIN_NEON_GUARD_LOG": str(forged_log),
            "CLAVAIN_NEON_CACHE_DIR": str(tmp_path / "forged-cache"),
            "CLAVAIN_NEON_CACHE_TTL_S": "0",
            "CLAVAIN_NEON_CHECK_TIMEOUT_S": "0.001",
            "CLAVAIN_NEON_HOOK_BUDGET_S": "0.001",
        },
        tool_use_id="u-env",
    )
    assert "gemini-4-neon/high" in deny_reason(out)
    assert not forged_log.exists()
    assert real_log.exists()


def test_parallel_dual_hook_invocations_and_refusal_wins_dedup(tmp_path):
    fresh = now_ms() - 60_000
    checker_allow = write_fake_checker(tmp_path, "import time\ntime.sleep(0.1)\nprint('{broken')\n", name="par_allow.py")
    checker_deny = write_fake_checker(
        tmp_path,
        f"import json, time\ntime.sleep(0.15)\nprint(json.dumps({make_neon_first_payload(fresh)!r}))\n",
        name="par_deny.py",
    )
    payload = json.dumps({
        "tool_name": "mcp__t3-code__delegate_task",
        "tool_input": codex_input(f"{make_ticket()}\n\nwork"),
        "session_id": "sess-par",
        "tool_use_id": "toolu-par",
    })
    p1 = subprocess.Popen(
        [str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=base_env(tmp_path, checker=checker_allow),
    )
    p2 = subprocess.Popen(
        [str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=base_env(tmp_path, checker=checker_deny),
    )
    out1, err1 = p1.communicate(payload, timeout=15)
    out2, err2 = p2.communicate(payload, timeout=15)
    assert p1.returncode == 0 and err1 == "" and out1.strip() == ""
    assert p2.returncode == 0 and err2 == "" and "gemini-4-neon/high" in deny_reason(json.loads(out2))

    events = read_events(tmp_path / "state" / "clavain" / "neon-guard.jsonl")
    assert len(events) == 2 and events[0]["call_id"] == events[1]["call_id"] and events[0]["call_id"] is not None

    mod = load_gate_module()
    assert mod.deduplicate_records(events)[0]["decision"] == "deny"
    assert mod.deduplicate_records(list(reversed(events)))[0]["decision"] == "deny"


def test_real_load_4_3s_checker_refuses_instead_of_timing_out(tmp_path):
    payload = make_neon_first_payload(now_ms() - 60_000)
    slow_ok = write_fake_checker(tmp_path, f"import json, time\ntime.sleep(4.3)\nprint(json.dumps({payload!r}))\n", name="load_4_3s.py")
    started = time.monotonic()
    out, err, log = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=slow_ok, tool_use_id="u-load")
    elapsed = time.monotonic() - started
    assert "gemini-4-neon/high" in deny_reason(out) and err == ""
    assert elapsed < 8.5
    [evt] = read_events(log)
    assert evt["outcome"] == "deny_prefer_neon" and evt["timeout_budget_ms"] >= 6000


def test_slow_policy_plus_slow_checker_under_10s_and_no_orphan_child(tmp_path):
    hook = make_fixture_tree(tmp_path, slow_policy_s=5.0)
    pids_file = tmp_path / "pids.json"
    hanging_with_child = write_fake_checker(
        tmp_path,
        f"import json, os, subprocess, sys, time\n"
        f"from pathlib import Path\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"Path({str(pids_file)!r}).write_text(json.dumps({{'parent': os.getpid(), 'child': child.pid}}))\n"
        f"time.sleep(60)\n",
        name="hang_with_child.py",
    )
    started = time.monotonic()
    out, err, log = run_hook(hook, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=hanging_with_child, tool_use_id="u-sp")
    elapsed = time.monotonic() - started
    assert out is None and err == ""
    assert elapsed < 9.5, f"exceeded 9.5 s budget: {elapsed:.2f}s"

    [evt] = read_events(log)
    assert evt["outcome"] == "allow_s1_outage_fallback"
    assert evt["outage_code"] == "check_plans_timeout"
    assert evt["timeout_budget_ms"] <= 6700

    pids = json.loads(pids_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 1.0
    for label, pid in pids.items():
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        if alive:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        assert not alive, f"timed-out checker left orphan {label} pid={pid}"


def test_real_8s_timeout_allows_records_and_counts_timeout_apart(tmp_path):
    hanging = write_fake_checker(tmp_path, "import time\ntime.sleep(20)\n", name="hang.py")
    ok_checker = write_json_checker(tmp_path, make_neon_first_payload(now_ms() - 60_000), name="ok.py")

    started = time.monotonic()
    out_to, err_to, log = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=hanging, tool_use_id="u-to1")
    elapsed = time.monotonic() - started
    assert out_to is None and err_to == ""
    assert 7.5 <= elapsed < 9.5

    out_deny, _, _ = run_hook(HOOK, tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=ok_checker, tool_use_id="u-to2")
    assert "gemini-4-neon/high" in deny_reason(out_deny)

    mod = load_gate_module()
    summary = mod.summarize_records(read_events(log))
    assert summary["target_total"] == 2
    assert summary["outage_total"] == 1
    assert summary["timeout_total"] == 1
    assert summary["evaluated_total"] == 1
    assert summary["deny_prefer_neon_total"] == 1
    assert "neon_or_exception_total" not in summary
