"""Structural tests for the Neon-first Codex helper guard in review-launch-gate.py.

Runs from any plain Clavain checkout using temporary paths and fake checkers only.
Never touches installed plugins, live user configuration, or external state.
"""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "review-launch-gate.py"
SCRIPT = ROOT / "scripts" / "neon_helper_gate.py"


def now_ms():
    return int(time.time() * 1000)


def load_gate_module():
    spec = importlib.util.spec_from_file_location("neon_helper_gate_struct_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write_fake_checker(tmp_path, body_code, name="fake_checker.py", mode=0o644):
    path = tmp_path / name
    path.write_text(f"#!/usr/bin/env python3\n{body_code}\n", encoding="utf-8")
    path.chmod(mode)
    return path


def write_json_checker(tmp_path, payload, exit_code=0, name="fake_checker.py", mode=0o644):
    return write_fake_checker(
        tmp_path,
        f"import json, sys\nprint(json.dumps({payload!r}))\nsys.exit({exit_code})",
        name=name,
        mode=mode,
    )


def make_ticket(
    bead="proj-abc.1",
    kind="build",
    need="routine",
    advised="gemini-4-neon/high,gpt-6.3-astra/high",
    why="advice",
    tid="0b16041c",
):
    return (
        f"Launch: v1 bead={bead} kind={kind} need={need} "
        f"advised={advised} tool=11614ff4 at=2026-12-29T19:56Z why={why} id={tid}"
    )


def make_open_plan(plan_name, observed_at, percent_left=70.0):
    return {
        "plan": plan_name,
        "state": "open",
        "login": None,
        "governor_level": 0,
        "governor_ok": True,
        "provider_floor_ok": True,
        "pace": 0.4,
        "percent_left": percent_left,
        "net_points": {"weekly": percent_left},
        "observed_at": observed_at,
        "prior_hard_floor": False,
        "hard_floor_now": False,
        "windows": {
            "weekly": "supported",
            "five_hour": "supported" if plan_name == "neon" else "not_applicable",
        },
        "accounts": {},
        "counted_empty": [],
        "reasons": [],
    }


def make_hold_plan(plan_name, observed_at, reasons, *, omit_observed_at=False):
    row = {
        "plan": plan_name,
        "state": "hold",
        "governor_level": None,
        "pace": None,
        "percent_left": 5.0 if observed_at is not None else None,
        "counted_empty": [],
        "reasons": list(reasons),
    }
    if not omit_observed_at:
        row["observed_at"] = observed_at
    return row


def make_neon_first_payload(observed_at=None, need="routine", codex_plan=None, include_codex_choice=True):
    obs = (now_ms() - 60_000) if observed_at is None else observed_at
    choices = [
        {"plan": "neon", "check": "neon", "model": "gemini-4-neon", "effort": "high", "percent_left": 74.0},
    ]
    if include_codex_choice:
        choices.append(
            {"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high", "percent_left": 35.0}
        )
    plans = {
        "neon": make_open_plan("neon", obs, 74.0),
        "codex": codex_plan if codex_plan is not None else make_open_plan("codex", obs, 35.0),
    }
    not_now = {"claude": "kept for hard work and reviews"}
    if not include_codex_choice:
        not_now["codex"] = (
            "the check says hold"
            if plans["codex"].get("state") != "open"
            else "conserving, so its strongest model is kept for required reviews and hard architecture decisions"
        )
    return {
        "advice": {"kind": need, "by": [], "choices": choices, "why": "Neon first", "not_now": not_now},
        "plans": plans,
    }


def no_choice_payload(neon, codex, need="routine"):
    return {
        "advice": {"kind": need, "by": [], "choices": [], "why": None, "not_now": {"neon": "hold", "codex": "not now"}},
        "plans": {"neon": neon, "codex": codex},
    }


def write_guard_config(tmp_path, config_obj, *, home_dir=None):
    home = home_dir or (tmp_path / "home")
    cfg = home / ".config" / "clavain"
    cfg.mkdir(parents=True, exist_ok=True)
    path = cfg / "neon-guard.json"
    if path.is_symlink() or path.exists():
        path.unlink()
    if isinstance(config_obj, str):
        path.write_text(config_obj, encoding="utf-8")
    else:
        path.write_text(json.dumps(config_obj), encoding="utf-8")
    return path


def write_exceptions(tmp_path, exceptions_obj, *, home_dir=None):
    home = home_dir or (tmp_path / "home")
    cfg = home / ".config" / "clavain"
    cfg.mkdir(parents=True, exist_ok=True)
    path = cfg / "neon-exceptions.json"
    if path.is_symlink() or path.exists():
        path.unlink()
    path.write_text(json.dumps(exceptions_obj), encoding="utf-8")
    return path


def log_path_for(tmp_path, state_dir=None):
    return (state_dir or (tmp_path / "state")) / "clavain" / "neon-guard.jsonl"


def run_hook(
    tmp_path,
    tool_input,
    *,
    checker=None,
    state_dir=None,
    home_dir=None,
    extra_env=None,
    session_id="sess-1",
    tool_use_id="toolu-1",
    antigravity=False,
    lazy=False,
    timeout=15,
):
    home = home_dir or (tmp_path / "home")
    state = state_dir or (tmp_path / "state")
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_STATE_HOME": str(state),
        "CLAVAIN_REVIEW_RECEIPT_DIR": str(tmp_path / "reviews"),
        "CLAVAIN_DISPATCH_RECEIPT_FILE": str(tmp_path / "runs.jsonl"),
    }
    if checker is not None:
        env["CLAVAIN_LAUNCH_CHECK_CMD"] = str(checker)
    if extra_env:
        env.update(extra_env)

    if antigravity:
        if lazy:
            payload = {
                "toolCall": {
                    "name": "call_mcp_tool",
                    "args": {"ServerName": "t3-code", "ToolName": "delegate_task", "Arguments": tool_input},
                }
            }
        else:
            payload = {"toolCall": {"name": "delegate_task", "args": tool_input}}
    else:
        payload = {
            "tool_name": "mcp__t3-code__delegate_task",
            "tool_input": tool_input,
            "session_id": session_id,
            "tool_use_id": tool_use_id,
        }

    res = subprocess.run(
        [str(HOOK)],
        input=json.dumps(payload),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert res.returncode == 0, f"hook exited {res.returncode}: {res.stderr}"
    out = json.loads(res.stdout) if res.stdout.strip() else None
    return out, res.stderr, log_path_for(tmp_path, state_dir=state)


def read_events(log_path):
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def deny_reason(out, antigravity=False):
    assert out is not None, "expected denial, got allow"
    if antigravity:
        assert out["decision"] == "deny"
        return out["reason"]
    dec = out["hookSpecificOutput"]
    assert dec["hookEventName"] == "PreToolUse"
    assert dec["permissionDecision"] == "deny"
    return dec["permissionDecisionReason"]


def codex_input(task, *, role="implementation", req_id="req-1"):
    return {
        "role": role,
        "clientRequestId": req_id,
        "task": task,
        "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}},
    }


# --- Outside user: no checker configured ---

def test_without_a_setting_launches_the_rule_does_not_cover_start_and_leave_no_trace(tmp_path):
    state = tmp_path / "state"
    (state / "clavain" / "reviews").mkdir(parents=True)

    for idx, task in enumerate(("Unticketed routine work", f"{make_ticket(need='hard')}\n\nhard")):
        out, err, log = run_hook(tmp_path, codex_input(task), state_dir=state, tool_use_id=f"u-out-{idx}")
        assert out is None
        assert err == ""
        assert not log.exists(), "outside user must not create neon-guard.jsonl"

    out_ag, err_ag, log_ag = run_hook(
        tmp_path, codex_input("Unticketed work"), state_dir=state, antigravity=True
    )
    assert out_ag == {"decision": "allow"}
    assert err_ag == ""
    assert not log_ag.exists()
    assert not (state / "clavain" / "neon-guard-used").exists()
    assert not (state / "clavain" / "neon-cache").exists()


# --- Local checker configuration & precedence ---

def test_checker_configured_via_config_file_and_env_precedence(tmp_path):
    fresh = now_ms() - 60_000
    # 1. Config file pointing to readable non-executable .py script (mode 0644) -> refuses Neon-first
    py_checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="cfg_check.py", mode=0o644)
    write_guard_config(tmp_path, {"version": 1, "check_cmd": str(py_checker)})

    out1, err1, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), tool_use_id="u-cfg1")
    assert "gemini-4-neon at high" in deny_reason(out1)
    assert err1 == ""

    # 2. Config file pointing to non-.py executable script (mode 0755) -> runs directly and allows Codex-first
    codex_first = {
        "advice": {
            "kind": "routine",
            "by": [],
            "choices": [{"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high", "percent_left": 55.0}],
            "why": "Neon full",
            "not_now": {"neon": "the check says hold"},
        },
        "plans": {
            "neon": make_hold_plan("neon", fresh, ["below_provider_floor"]),
            "codex": make_open_plan("codex", fresh, 55.0),
        },
    }
    exec_checker = write_json_checker(tmp_path, codex_first, name="custom_checker_bin", mode=0o755)
    write_guard_config(tmp_path, {"version": 1, "check_cmd": str(exec_checker)})

    out2, err2, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), tool_use_id="u-cfg2")
    assert out2 is None
    assert err2 == ""

    # 3. CLAVAIN_LAUNCH_CHECK_CMD wins over neon-guard.json (overrides allow file with deny env checker)
    out3, err3, _ = run_hook(
        tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=py_checker, tool_use_id="u-cfg3"
    )
    assert "gemini-4-neon at high" in deny_reason(out3)
    assert err3 == ""

    # 4. Invalid/absent CLAVAIN_LAUNCH_CHECK_CMD wins over valid neon-guard.json (no silent fallback)
    out4, err4, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket()}\n\nwork"),
        checker=tmp_path / "does_not_exist.py",
        tool_use_id="u-cfg4",
    )
    assert "checker_absent" in deny_reason(out4)
    assert len(err4.strip().splitlines()) == 1
    assert "checker_absent" in err4

    events = read_events(log)
    assert [e["outcome"] for e in events] == [
        "deny_prefer_neon",
        "allow_neon_not_first",
        "deny_prefer_neon",
        "deny_check_broken",
    ]
    assert events[3]["outage_code"] == "checker_absent"


# --- No setting, no routine or small Codex helper ---

@pytest.mark.parametrize("before", ["new computer", "used before", "old log over 4 MiB", "state is a file", "state is a dead link", "state is locked", "settings are locked"])
def test_no_setting_refuses_whatever_ran_here_before(tmp_path, before):
    """The guard looks only at the setting, so what is left of its records changes nothing (reviews 9 and 10)."""
    state, home = tmp_path / "state" / "clavain", tmp_path / "home" / ".config" / "clavain"
    home.mkdir(parents=True)
    locked = None
    if before in ("used before", "old log over 4 MiB"):
        state.mkdir(parents=True)
        (state / "neon-guard-used").write_text("{}", encoding="utf-8")
        old = json.dumps({"advice_source": "live_check_plans"}) + "\n"
        (state / "neon-guard.jsonl").write_text(("{}\n" * 1_500_000 if "4 MiB" in before else "") + old, encoding="utf-8")
    elif before == "state is a file":
        state.parent.mkdir()
        state.write_text("x", encoding="utf-8")
    elif before == "state is a dead link":
        state.parent.mkdir()
        state.symlink_to(tmp_path / "gone")
    elif "locked" in before:
        locked = state if before.startswith("state") else home
        locked.mkdir(parents=True, exist_ok=True)
        locked.chmod(0)
    try:
        for need in ("routine", "small"):
            out, err, _ = run_hook(tmp_path, codex_input(f"{make_ticket(need=need)}\n\nSECRET_CANARY_MISS"))
            reason = deny_reason(out)
            assert "checker_config_missing" in reason and "neon-guard.json" in reason and "CLAVAIN_NEON_HELPER_GATE=0" in reason
            assert "checker_config_missing" in err and "SECRET_CANARY_MISS" not in err and str(tmp_path) not in err
        for task in (f"{make_ticket(need='hard')}\n\nhard", "Unticketed work"):
            assert run_hook(tmp_path, codex_input(task))[:2] == (None, "")
        off = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), extra_env={"CLAVAIN_NEON_HELPER_GATE": "0"})
        assert off[:2] == (None, "")
    finally:
        if locked:
            locked.chmod(0o755)


def test_a_setting_makes_the_checker_decide_and_leaves_no_marker(tmp_path):
    checker = write_json_checker(tmp_path, make_neon_first_payload())
    write_guard_config(tmp_path, {"version": 1, "check_cmd": str(checker)})
    out, _, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"))
    assert "gemini-4-neon at high" in deny_reason(out)
    assert [p.name for p in log.parent.iterdir()] == ["neon-guard.jsonl"]


def test_unusable_checker_config_file_or_command_refuses_records_and_warns_stderr(tmp_path):
    fresh = now_ms() - 60_000
    good_checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="good.py")
    nonexec_bin = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="not_exec_bin", mode=0o644)
    unreadable_py = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="unreadable.py", mode=0o000)
    subdir = tmp_path / "a_directory"
    subdir.mkdir()

    cases = []

    # Bad config file cases
    def prep_symlink(case_dir):
        real = case_dir / "real.json"
        real.write_text(json.dumps({"version": 1, "check_cmd": str(good_checker)}), encoding="utf-8")
        cfg = case_dir / "home" / ".config" / "clavain"
        cfg.mkdir(parents=True)
        (cfg / "neon-guard.json").symlink_to(real)

    def prep_broken_symlink(case_dir):
        cfg = case_dir / "home" / ".config" / "clavain"
        cfg.mkdir(parents=True)
        (cfg / "neon-guard.json").symlink_to(case_dir / "missing-target.json")

    def prep_fifo(case_dir):
        cfg = case_dir / "home" / ".config" / "clavain"
        cfg.mkdir(parents=True)
        os.mkfifo(cfg / "neon-guard.json")

    def prep_oversized(case_dir):
        write_guard_config(case_dir, "{" + (" " * (65 * 1024)) + "}")

    def prep_bad_json(case_dir):
        write_guard_config(case_dir, "{bad json")

    def prep_bad_version(case_dir):
        write_guard_config(case_dir, {"version": 10 ** 400, "check_cmd": str(good_checker)})

    def prep_non_string_cmd(case_dir):
        write_guard_config(case_dir, {"version": 1, "check_cmd": [str(good_checker)]})

    def prep_relative_cmd(case_dir):
        write_guard_config(case_dir, {"version": 1, "check_cmd": "relative/checker.py"})

    def prep_absent_cmd(case_dir):
        write_guard_config(case_dir, {"version": 1, "check_cmd": str(case_dir / "missing.py")})

    def prep_dir_cmd(case_dir):
        write_guard_config(case_dir, {"version": 1, "check_cmd": str(subdir)})

    def prep_nonexec_bin(case_dir):
        write_guard_config(case_dir, {"version": 1, "check_cmd": str(nonexec_bin)})

    def prep_unreadable_py(case_dir):
        write_guard_config(case_dir, {"version": 1, "check_cmd": str(unreadable_py)})

    cases.extend([
        ("symlink", prep_symlink, None, "checker_config_invalid"),
        ("broken_symlink", prep_broken_symlink, None, "checker_config_invalid"),
        ("fifo", prep_fifo, None, "checker_config_invalid"),
        ("oversized", prep_oversized, None, "checker_config_invalid"),
        ("bad_json", prep_bad_json, None, "checker_config_invalid"),
        ("huge_version", prep_bad_version, None, "checker_config_invalid"),
        ("non_string_cmd", prep_non_string_cmd, None, "checker_config_invalid"),
        ("relative_cmd", prep_relative_cmd, None, "checker_config_invalid"),
        ("empty_env", lambda _d: None, {"CLAVAIN_LAUNCH_CHECK_CMD": "   "}, "checker_config_invalid"),
        ("absent_cmd", prep_absent_cmd, None, "checker_absent"),
        ("dir_cmd", prep_dir_cmd, None, "checker_not_runnable"),
        ("nonexec_bin", prep_nonexec_bin, None, "checker_not_runnable"),
        ("unreadable_py", prep_unreadable_py, None, "checker_not_runnable"),
    ])

    try:
        for name, prep, extra_env, expected_code in cases:
            case_dir = tmp_path / f"case_{name}"
            case_dir.mkdir()
            prep(case_dir)
            canary = f"PRIVATE_CANARY_{name}"
            out, err, log = run_hook(
                case_dir,
                codex_input(f"{make_ticket()}\n\n{canary}"),
                extra_env=extra_env,
                tool_use_id=f"u-{name}",
            )
            assert expected_code in deny_reason(out), f"case {name} must refuse; got {out}"
            err_lines = [line for line in err.splitlines() if line.strip()]
            assert len(err_lines) == 1, f"case {name} expected 1 stderr line; got {err!r}"
            assert expected_code in err_lines[0], f"case {name} expected {expected_code} in {err_lines[0]!r}"
            assert canary not in err
            assert str(tmp_path) not in err
            [evt] = read_events(log)
            assert evt["decision"] == "deny"
            assert evt["outcome"] == "deny_check_broken"
            assert evt["outage_code"] == expected_code
            assert canary not in log.read_text(encoding="utf-8")
    finally:
        unreadable_py.chmod(0o644)


# --- Core refusal, ticket non-authority, exceptions & plan classification ---

def test_refuses_routine_and_small_codex_helpers_when_fresh_advice_lists_neon_first(tmp_path):
    for kind, need in [("build", "routine"), ("fix", "routine"), ("research", "small"), ("writing", "small")]:
        checker = write_json_checker(tmp_path, make_neon_first_payload(need=need), name=f"check_{need}.py")
        task = f"{make_ticket(kind=kind, need=need)}\n\nSECRET_PROMPT_CANARY_42 do {kind} work"
        out, err, log = run_hook(tmp_path, codex_input(task, req_id=f"req-{kind}"), checker=checker)
        reason = deny_reason(out)
        assert "gemini-4-neon at high" in reason
        assert "neon" in reason.lower()
        assert err == ""

    raw_log = log.read_text(encoding="utf-8")
    assert "SECRET_PROMPT_CANARY_42" not in raw_log
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    events = read_events(log)
    assert len(events) == 4
    assert all(e["decision"] == "deny" and e["outcome"] == "deny_prefer_neon" for e in events)


def test_ticket_text_is_not_authority_and_accepts_requester_asked_why(tmp_path):
    checker = write_json_checker(tmp_path, make_neon_first_payload(need="routine"))
    for why in ("advice", "plan-full", "user-asked", "lead-asked", "review-rule", "own-choice"):
        task = f"{make_ticket(advised='gpt-6.3-astra/high', why=why)}\n\nImplement helper"
        out, err, log = run_hook(
            tmp_path, codex_input(task, req_id=f"req-lie-{why}"), checker=checker, tool_use_id=f"u-why-{why}"
        )
        assert "gemini-4-neon at high" in deny_reason(out)
        assert err == ""

    events = read_events(log)
    assert [e["ticket_state"] for e in events] == ["matched"] * 6
    assert [e["ticket_why_claimed"] for e in events] == [
        "advice",
        "plan-full",
        "user-asked",
        "lead-asked",
        "review-rule",
        "own-choice",
    ]


def test_proven_exceptions_check_codex_open_and_refuse_when_codex_held(tmp_path):
    fresh = now_ms() - 60_000
    codes = [
        "neon_full",
        "neon_unavailable",
        "reviewer_independence",
        "role_restriction",
        "explicit_pin",
        "project_restriction",
    ]
    exp = now_ms() + 3_600_000
    write_exceptions(
        tmp_path,
        {
            "version": 1,
            "exceptions": [
                {"code": code, "model": "gpt-6.3-astra", "rule": f"policy:{code}", "bead": f"proj-test{i}", "expires_at_ms": exp}
                for i, code in enumerate(codes)
            ],
        },
    )
    ok_checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="exc_ok.py")
    for i, code in enumerate(codes):
        task = f"{make_ticket(bead=f'proj-test{i}')}\n\nPROMPT_SECRET_{i}"
        out, err, log = run_hook(tmp_path, codex_input(task, req_id=f"req-exc-{i}"), checker=ok_checker, tool_use_id=f"u-e{i}")
        assert out is None, f"expected allow for proven exception {code}; got {out}"
        assert err == ""

    events = read_events(log)
    assert [e["exception_code"] for e in events] == codes
    assert all(e["outcome"] == "allow_proven_exception" for e in events)
    assert "PROMPT_SECRET_" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("code", ["explicit_pin", "neon_full", "project_restriction"])
def test_only_a_named_model_passes_when_codex_is_not_offered_and_never_when_it_is_held(tmp_path, code):
    fresh = now_ms() - 60_000
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": code, "model": "gpt-6.3-astra", "rule": "mk:named", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    conserving = make_neon_first_payload(fresh, include_codex_choice=False)
    held = make_neon_first_payload(fresh, include_codex_choice=False,
                                   codex_plan=make_hold_plan("codex", fresh, ["below_provider_floor"]))
    # The check says nothing about Codex at all, or gives it a state the guard doesn't know: never "open"
    absent = make_neon_first_payload(fresh, include_codex_choice=False)
    del absent["plans"]["codex"]
    odd = make_neon_first_payload(fresh, include_codex_choice=False)
    odd["plans"]["codex"]["state"] = "probably"
    nothing = no_choice_payload(make_hold_plan("neon", fresh, ["below_provider_floor"]), make_open_plan("codex", fresh, 30.0))
    outcomes = []
    for idx, (payload, exit_code) in enumerate(((conserving, 0), (nothing, 1), (held, 0), (absent, 0), (odd, 0))):
        out, _, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), tool_use_id=f"u-n{idx}",
                               checker=write_json_checker(tmp_path, payload, exit_code=exit_code, name=f"n{idx}.py"))
        if out is not None:
            assert ("check_plans_contradictory" if payload is odd else "doesn't offer Codex") in deny_reason(out)
        outcomes.append(read_events(log)[-1]["outcome"])
    named = ["allow_proven_exception"] * 2 if code == "explicit_pin" else ["deny_exception_codex_held"] * 2
    assert outcomes == named + ["deny_exception_codex_held"] * 2 + ["deny_check_broken"]

    # A broken check is refused even for a named model
    broken = write_fake_checker(tmp_path, "raise SystemExit(3)", name="broken.py")
    out, _, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=broken, tool_use_id="u-nb")
    assert "check_plans_exit_3" in deny_reason(out)
    assert read_events(log)[-1]["outcome"] == "deny_check_broken"


def test_a_named_model_exception_covers_only_that_model(tmp_path):
    """Whatever the entry or the launch leaves out never matches, whether Codex isn't offered or Neon High is first."""
    unoffered = write_json_checker(tmp_path, make_neon_first_payload(include_codex_choice=False), name="unoffered.py")
    neon_first = write_json_checker(tmp_path, make_neon_first_payload(), name="neon_first.py")
    got = {}
    for named in ("gpt-6.3-astra", None, "gpt-6.3", ["gpt-6.3-astra"]):
        entry = {"code": "explicit_pin", "rule": "mk:astra", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}
        write_exceptions(tmp_path, {"version": 1, "exceptions": [{**entry, "model": named} if named else entry]})
        for asked in ("gpt-6.3-astra", "gpt-6.3", None):
            args = codex_input(f"{make_ticket()}\n\nwork")
            args["target"]["model"] = asked
            args["model"] = "gpt-6.3-astra"  # T3 reads target.model, so this one is no proof
            if asked is None:
                del args["target"]["model"]
            for checker in (unoffered, neon_first):
                out, _, _ = run_hook(tmp_path, args, checker=checker, tool_use_id=f"u-{len(got)}")
                got[str(named), str(asked), checker.name] = out is None
    allowed = {k[:2] for k, ok in got.items() if ok}
    assert allowed == {("gpt-6.3-astra", "gpt-6.3-astra"), ("gpt-6.3", "gpt-6.3")}
    assert sum(got.values()) == 4


def test_an_exception_that_cannot_be_recorded_does_not_count(tmp_path):
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "mk:astra", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    checker = write_json_checker(tmp_path, make_neon_first_payload(include_codex_choice=False))
    args = codex_input(f"{make_ticket()}\n\nwork")
    assert run_hook(tmp_path, args, checker=checker)[0] is None
    log = log_path_for(tmp_path)
    log.unlink()
    log.mkdir()
    out, err, _ = run_hook(tmp_path, args, checker=checker)
    assert "couldn't be written" in deny_reason(out) and "log_write_failed" in err


def test_a_held_named_model_is_told_to_wait_not_to_switch(tmp_path):
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "mk:astra", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    held = make_neon_first_payload(include_codex_choice=False, codex_plan=make_hold_plan("codex", now_ms(), ["hard_floor"]))
    out, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, held))
    assert "hold this helper until Codex is open" in deny_reason(out) and "Use the first plan" not in deny_reason(out)


def test_a_named_pass_is_recorded_on_a_line_of_its_own(tmp_path):
    """A line cut short before must not swallow it, and a pipe keeps nothing (review 10)."""
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "mk:astra", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    checker = write_json_checker(tmp_path, make_neon_first_payload(include_codex_choice=False))
    args = codex_input(f"{make_ticket()}\n\nwork")
    log = log_path_for(tmp_path)
    log.parent.mkdir(parents=True)
    for left in ('{"outcome": "x"}', '{"outcome": "cut sho'):
        log.write_text(left, encoding="utf-8")
        assert run_hook(tmp_path, args, checker=checker)[0] is None
        kept, last = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
        assert kept == left and json.loads(last)["outcome"] == "allow_proven_exception"
    log.unlink()
    os.mkfifo(log)
    for reader in (False, True):
        fd = os.open(log, os.O_RDONLY | os.O_NONBLOCK) if reader else None
        try:
            assert "couldn't be written" in deny_reason(run_hook(tmp_path, args, checker=checker)[0])
        finally:
            if fd is not None:
                os.close(fd)


@pytest.mark.parametrize("code", ["neon_full", "explicit_pin"])
def test_an_exception_that_is_not_needed_changes_nothing(tmp_path, code):
    """The check offers Codex, so the launch starts even if nothing can be logged (review 10)."""
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": code, "model": "gpt-6.3-astra", "rule": "mk:x", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    data = make_neon_first_payload()
    data["advice"]["choices"] = [c for c in data["advice"]["choices"] if c["plan"] == "codex"]
    data["advice"]["not_now"]["neon"] = "it wrote the work"
    log_path_for(tmp_path).mkdir(parents=True)
    out, err, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, data))
    assert out is None and "log_write_failed" in err


def test_named_model_entry_counts_even_after_another_matching_entry(tmp_path):
    exp = now_ms() + 3_600_000
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": "neon_full", "rule": "a:1", "bead": "proj-abc.1", "expires_at_ms": exp},
        {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "mk:named", "bead": "proj-abc.1", "expires_at_ms": exp}]})
    checker = write_json_checker(tmp_path, make_neon_first_payload(include_codex_choice=False))
    out, _, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=checker)
    assert out is None
    assert read_events(log)[0]["exception_rule"] == "mk:named"


def test_exceptions_require_expiry_and_bead_or_request_id_and_reject_symlinks(tmp_path):
    fresh = now_ms() - 60_000
    checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="exc_rules.py")

    write_exceptions(
        tmp_path,
        {
            "version": 1,
            "exceptions": [
                {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "ops:expired", "bead": "proj-abc.1", "expires_at_ms": now_ms() - 10_000},
                {"code": "own-choice", "rule": "lead:pref", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000},
                {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "ops:wildcard", "expires_at_ms": now_ms() + 3_600_000},
                {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "ops:noexp", "bead": "proj-abc.1"},
                {"code": "role_restriction", "rule": "ops:role-only", "role": "implementation", "expires_at_ms": now_ms() + 3_600_000},
            ],
        },
    )
    out1, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork", req_id="req-6"), checker=checker, tool_use_id="u-x1")
    assert "gemini-4-neon at high" in deny_reason(out1)

    # client_request_id + expiry (no bead) matches and allows
    write_exceptions(
        tmp_path,
        {
            "version": 1,
            "exceptions": [
                {"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "ops:req-pin", "client_request_id": "req-6", "expires_at_ms": now_ms() + 3_600_000},
            ],
        },
    )
    out2, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork", req_id="req-6"), checker=checker, tool_use_id="u-x2")
    assert out2 is None

    # Symlink neon-exceptions.json is rejected
    real_exc = tmp_path / "real-exc.json"
    real_exc.write_text(
        json.dumps({
            "version": 1,
            "exceptions": [{"code": "explicit_pin", "model": "gpt-6.3-astra", "rule": "ops:pin", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}],
        }),
        encoding="utf-8",
    )
    home2 = tmp_path / "home2"
    cfg2 = home2 / ".config" / "clavain"
    cfg2.mkdir(parents=True)
    (cfg2 / "neon-exceptions.json").symlink_to(real_exc)
    out3, _, _ = run_hook(
        tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=checker, home_dir=home2, tool_use_id="u-x3"
    )
    assert "gemini-4-neon at high" in deny_reason(out3)


def test_allows_only_when_the_check_offers_codex_and_neon_is_not_first(tmp_path):
    fresh = now_ms() - 60_000

    p_full = {
        "advice": {
            "kind": "routine",
            "by": [],
            "choices": [{"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high", "percent_left": 50.0}],
            "why": "Neon full",
            "not_now": {"neon": "the check says hold"},
        },
        "plans": {"neon": make_hold_plan("neon", fresh, ["below_provider_floor", "hard_floor"]), "codex": make_open_plan("codex", fresh, 50.0)},
    }
    p_held = {
        "advice": p_full["advice"],
        "plans": {"neon": make_hold_plan("neon", None, ["neon_not_available:neon"]), "codex": make_open_plan("codex", fresh, 50.0)},
    }
    p_fail = {
        "advice": p_full["advice"],
        "plans": {"neon": make_hold_plan("neon", None, ["check_failed:RuntimeError"], omit_observed_at=True), "codex": make_open_plan("codex", fresh, 50.0)},
    }
    p_outranked = {
        "advice": {
            "kind": "routine",
            "by": [],
            "choices": [
                {"plan": "claude", "check": "claude:opus", "model": "claude-opus-5-6", "effort": "low", "percent_left": 85.0},
                {"plan": "neon", "check": "neon", "model": "gemini-4-neon", "effort": "high", "percent_left": 70.0},
            ],
            "why": "most quota above the reserve",
            "not_now": {"codex": "conserving, so its strongest model is kept for required reviews and hard architecture decisions"},
        },
        "plans": {
            "claude:opus": make_open_plan("claude", fresh, 85.0),
            "neon": make_open_plan("neon", fresh, 70.0),
            "codex": make_open_plan("codex", fresh, 30.0),
        },
    }

    for idx, payload in enumerate((p_full, p_held, p_fail, p_outranked)):
        out, err, log = run_hook(
            tmp_path,
            codex_input(f"{make_ticket()}\n\nwork"),
            checker=write_json_checker(tmp_path, payload, name=f"c4_{idx}.py"),
            tool_use_id=f"u-4-{idx}",
        )
        if payload is p_outranked:
            assert "claude-opus-5-6 at low" in deny_reason(out)
        else:
            assert out is None
        assert err == ""

    events = read_events(log)
    assert [(e["outcome"], e["neon_state"], e["codex_state"]) for e in events] == [
        ("allow_neon_not_first", "hold", "open"),
        ("allow_neon_not_first", "hold", "open"),
        ("allow_neon_not_first", "hold", "open"),
        ("deny_codex_not_offered", "open", "open"),
    ]


def test_no_plan_offered_refuses_whatever_the_check_says_about_codex(tmp_path):
    """The guard no longer works out why Codex isn't offered, so no reason or reading age can let one through."""
    fresh = now_ms() - 60_000
    neon = make_hold_plan("neon", fresh, ["below_provider_floor"])
    retained_floor = make_hold_plan("codex", fresh, ["missing:codex:five_hour"])
    retained_floor.update(prior_hard_floor=True, hard_floor_now=False)
    paced = make_hold_plan("codex", fresh, ["pace_hold"])
    paced.update(percent_left=30.0, pace_hold={"held": True})
    rows = [
        retained_floor,
        paced,
        make_hold_plan("codex", None, ["not_configured"]),
        make_hold_plan("codex", now_ms() - 3_600_000, ["stale"]),
        make_hold_plan("codex", None, ["check_failed:CalledProcessError"], omit_observed_at=True),
        make_hold_plan("codex", fresh, ["unrecognized_probe_fault"]),
        make_open_plan("codex", fresh, 35.0),
    ]
    # An unrelated exception must not help any of them
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": "neon_full", "rule": "ops:full", "bead": "proj-exc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    for idx, row in enumerate(rows):
        checker = write_json_checker(tmp_path, no_choice_payload(neon, row), exit_code=1, name=f"nc{idx}.py")
        for bead in ("proj-abc.1", "proj-exc.1"):
            out, err, log = run_hook(tmp_path, codex_input(f"{make_ticket(bead=bead)}\n\nwork"), checker=checker,
                                     tool_use_id=f"u-{idx}-{bead}")
            assert "lists no plan now" in deny_reason(out) and err == ""
    assert [e["outcome"] for e in read_events(log)] == ["deny_advice_wait", "deny_exception_codex_held"] * len(rows)


def test_every_launch_runs_the_check_live(tmp_path):
    """An answer is never remembered: the next launch follows what the check says then."""
    answer = tmp_path / "answer.json"
    calls = tmp_path / "calls"
    checker = write_fake_checker(
        tmp_path, f"from pathlib import Path\nopen({str(calls)!r}, 'a').write('x')\nprint(Path({str(answer)!r}).read_text())")
    offered = make_neon_first_payload()
    offered["advice"]["choices"].reverse()
    outs = []
    for idx, payload in enumerate((make_neon_first_payload(), offered, make_neon_first_payload(include_codex_choice=False), offered)):
        answer.write_text(json.dumps(payload), encoding="utf-8")
        outs.append(run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=checker, tool_use_id=f"u-l{idx}")[0])
    assert [o is None for o in outs] == [False, True, False, True]
    assert calls.read_text() == "xxxx"
    assert not (tmp_path / "state" / "clavain" / "neon-cache").exists()


def test_summary_splits_outcomes_including_rows_from_older_versions():
    # Summary separates Neon refusals, allowed exceptions, held-Codex refusals, and neon_usage_low_or_unknown
    mod = load_gate_module()
    records = [
        {"call_id": "c1", "is_target_launch": True, "decision": "deny", "outcome": "deny_prefer_neon"},
        {"call_id": "c1", "is_target_launch": True, "decision": "allow", "outcome": "allow_s1_outage_fallback", "outage_code": "check_plans_timeout"},
        {"call_id": "c2", "is_target_launch": True, "decision": "allow", "outcome": "allow_proven_exception"},
        {"call_id": "c3", "is_target_launch": True, "decision": "deny", "outcome": "deny_exception_codex_held"},
        {"call_id": "c4", "is_target_launch": True, "decision": "allow", "outcome": "allow_neon_not_first"},
        {"call_id": "c5", "is_target_launch": True, "decision": "allow", "outcome": "allow_codex_not_offered"},
        {"call_id": "c6", "is_target_launch": True, "decision": "deny", "outcome": "deny_advice_wait"},
        {"call_id": "c7", "is_target_launch": True, "decision": "allow", "outcome": "allow_s1_outage_fallback", "outage_code": "check_plans_timeout"},
        {"call_id": "c8", "is_target_launch": True, "decision": "allow", "outcome": "allow_s1_outage_fallback", "outage_code": "neon_usage_low_or_unknown", "neon_reason": "neon_usage_low_or_unknown"},
        {"call_id": "c9", "is_target_launch": True, "decision": "allow", "outcome": "allow_s1_outage_fallback", "outage_code": "neon_check_failed", "neon_reason": "check_failed"},
        {"call_id": "c10", "is_target_launch": None, "decision": "allow", "outcome": "allow_gate_fault", "error_type": "RuntimeError"},
        {"call_id": "c11", "is_target_launch": True, "decision": "allow", "outcome": "allow_checker_config_error", "outage_code": "checker_config_missing"},
        {"call_id": "c13", "is_target_launch": True, "decision": "deny", "outcome": "deny_codex_not_offered"},
        {"call_id": "c14", "is_target_launch": True, "decision": "deny", "outcome": "deny_check_broken", "outage_code": "check_plans_bad_json"},
        {"call_id": "c12", "is_target_launch": False, "decision": "allow", "outcome": "allow_non_target_claimed"},
    ]
    summary = mod.summarize_records(records)
    assert "neon_or_exception_total" not in summary, "summary must not add Neon refusals, exceptions, and held-Codex refusals into one number"
    assert summary["target_total"] == 12
    assert summary["evaluated_total"] == 7
    assert summary["deny_prefer_neon_total"] == 1
    assert summary["allow_proven_exception_total"] == 1
    assert summary["deny_exception_codex_held_total"] == 1
    assert summary["allow_neon_not_first_total"] == 1
    assert summary["allow_codex_not_offered_total"] == 1
    assert summary["deny_advice_wait_total"] == 1
    assert summary["deny_codex_not_offered_total"] == 1
    assert summary["deny_check_broken_total"] == 1
    assert summary["target_outage_total"] == 5
    assert summary["outage_total"] == 6
    assert summary["timeout_total"] == 1
    assert summary["neon_usage_low_or_unknown_total"] == 1
    assert summary["other_failed_reading_total"] == 2
    assert summary["gate_fault_total"] == 1
    assert summary["config_error_total"] == 1
    assert summary["outage_by_reason"]["neon_usage_low_or_unknown"] == 1
    assert summary["outage_by_reason"]["neon_check_failed"] == 1
    assert summary["outage_by_reason"]["check_plans_timeout"] == 1
    assert summary["outage_by_reason"]["checker_config_missing"] == 1


# --- Broken checks, fast paths, Antigravity & kill switch ---

def _edited(edit, **kwargs):
    payload = make_neon_first_payload(**kwargs)
    payload["advice"]["choices"].reverse()  # Codex first: only the damage below may refuse it
    edit(payload)
    return payload


BROKEN = {
    "plans_missing": lambda p: p.pop("plans"),
    "advice_null": lambda p: p.update(advice=None),
    "choices_not_a_list": lambda p: p["advice"].update(choices={"plan": "codex"}),
    "other_kind": lambda p: p["advice"].update(kind="small"),
    "choice_not_an_object": lambda p: p["advice"]["choices"].insert(0, "codex"),
    "choice_without_model": lambda p: p["advice"]["choices"][0].pop("model"),
    "offered_and_not_now": lambda p: p["advice"]["not_now"].update(codex="the check says hold"),
    "offered_but_held": lambda p: p["plans"]["codex"].update(state="hold"),
    "offered_without_a_row": lambda p: p["plans"].pop("codex"),
    "state_unknown": lambda p: p["plans"]["codex"].update(state=["open"]),
    "another_plans_row": lambda p: p["advice"]["choices"][0].update(check="neon"),
    "row_name_not_text": lambda p: p["advice"]["choices"][0].update(check=None),
    "row_that_is_not_there": lambda p: p["advice"]["choices"][0].update(check="codex:x"),
    "own_state_held_beside_the_row": lambda p: (p["advice"]["choices"][0].update(check="codex:x"),
                                                 p["plans"].update({"codex:x": dict(p["plans"]["codex"])}), p["plans"]["codex"].update(state="hold", reasons=["hard_floor"])),
    "own_row_missing_beside_the_row": lambda p: (p["advice"]["choices"][0].update(check="codex:x"),
                                                  p["plans"].update({"codex:x": p["plans"].pop("codex")})),
    "not_now_missing": lambda p: p["advice"].pop("not_now"),
    "row_names_another_plan": lambda p: p["plans"]["codex"].update(plan="claude"),
    "row_names_no_plan": lambda p: p["plans"]["codex"].pop("plan"),
    "two_rows_for_one_plan": lambda p: p["plans"].update({"neon:x": dict(p["plans"]["neon"])}),
    "row_not_an_object": lambda p: p["plans"].update(neon="open"),
    "open_with_a_reason_to_hold": lambda p: p["plans"]["codex"].update(reasons=["hard_floor"]),
    "hold_without_a_reason": lambda p: p["plans"].update({"claude:opus": {"plan": "claude", "state": "hold", "reasons": []}}),
    "reasons_missing": lambda p: p["plans"]["codex"].pop("reasons"),
    "offered_twice": lambda p: p["advice"]["choices"].append(dict(p["advice"]["choices"][0])),
    "offer_without_its_row_name": lambda p: p["advice"]["choices"][0].pop("check"),
    "another_plans_model": lambda p: p["advice"]["choices"][0].update(model="gemini-4-neon"),
    "effort_unknown": lambda p: p["advice"]["choices"][1].update(effort="High"),
    "said_to_hold_but_open": lambda p: (p["advice"]["choices"].pop(), p["advice"]["not_now"].update(neon="the check says hold")),
    "plan_neither_offered_nor_ruled_out": lambda p: p["advice"]["choices"].pop(),
}


@pytest.mark.parametrize("name", BROKEN)
def test_contradictory_answers_refuse(tmp_path, name):
    ok, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"),
                        checker=write_json_checker(tmp_path, _edited(lambda p: None), name="ok.py"), tool_use_id="u-ok")
    assert ok is None, "the undamaged answer must allow, or this test proves nothing"
    checker = write_json_checker(tmp_path, _edited(BROKEN[name]), name="broken.py")
    out, err, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=checker, tool_use_id="u-b")
    assert "check_plans_contradictory" in deny_reason(out) and err == ""
    assert read_events(log)[-1]["outcome"] == "deny_check_broken"


@pytest.mark.parametrize("code", ["explicit_pin", "neon_full"])
@pytest.mark.parametrize("neon_first", [True, False])
def test_no_exception_opens_a_held_codex_that_points_at_another_plan(tmp_path, neon_first, code):
    """Review 11: the Codex choice named Neon's row, so Neon's open state stood in for Codex's hold."""
    payload = make_neon_first_payload()
    if not neon_first:
        payload["advice"]["choices"].reverse()
    next(c for c in payload["advice"]["choices"] if c["plan"] == "codex")["check"] = "neon"
    payload["plans"]["codex"].update(state="hold")
    cfg = tmp_path / "home" / ".config" / "clavain"
    cfg.mkdir(parents=True)
    (cfg / "neon-exceptions.json").write_text(json.dumps({"version": 1, "exceptions": [
        {"code": code, "rule": "mk:x", "bead": "mk-test.1", "model": "gpt-6.3-astra", "expires_at_ms": 4_000_000_000_000}]}), encoding="utf-8")
    out, _, log = run_hook(tmp_path, codex_input(f"{make_ticket(bead='mk-test.1')}\n\nwork"), checker=write_json_checker(tmp_path, payload))
    assert "check_plans_contradictory" in deny_reason(out)
    assert read_events(log)[-1]["decision"] == "deny"


def _held(order=("neon", "codex", "claude")):
    """Codex on hold, Neon offered, Claude open but kept for harder work: what the real check prints then."""
    fresh = now_ms() - 60_000
    rows = {"neon": make_open_plan("neon", fresh), "codex": make_hold_plan("codex", fresh, ["hard_floor"]), "claude": make_open_plan("claude", fresh)}
    return {
        "advice": {"kind": "routine", "by": [], "why": "Neon first",
                   "choices": [{"plan": "neon", "check": "neon", "model": "gemini-4-neon", "effort": "high"}],
                   "not_now": {"codex": "the check says hold", "claude": "conserving"}},
        "plans": {"claude:opus" if p == "claude" else p: rows[p] for p in order},
    }


@pytest.mark.parametrize("code", ["explicit_pin", "neon_full"])
@pytest.mark.parametrize("swapped", ["rows", "rows, offered", "states", "plan names"])
def test_no_exception_opens_a_held_codex_whose_row_was_swapped(tmp_path, swapped, code):
    """Fix check 12: with the rows of Codex and Claude swapped, Claude's open state stood in for Codex's hold."""
    payload = _held()
    rows = payload["plans"]
    if swapped.startswith("rows"):
        rows["codex"], rows["claude:opus"] = rows["claude:opus"], rows["codex"]
    if swapped == "rows, offered":
        payload["advice"]["not_now"].pop("codex")
        payload["advice"]["choices"].append({"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high"})
    if swapped == "states":
        rows["codex"]["state"], rows["claude:opus"]["state"] = "open", "hold"
    if swapped == "plan names":
        rows["codex"]["plan"], rows["claude:opus"]["plan"] = "claude", "codex"
    write_exceptions(tmp_path, {"version": 1, "exceptions": [
        {"code": code, "rule": "mk:x", "bead": "mk-test.1", "model": "gpt-6.3-astra", "expires_at_ms": 4_000_000_000_000}]})
    call = codex_input(f"{make_ticket(bead='mk-test.1')}\n\nwork")
    out, _, _ = run_hook(tmp_path, call, checker=write_json_checker(tmp_path, _held(), name="sound.py"), tool_use_id="u-1")
    assert "doesn't offer Codex" in deny_reason(out)
    out, _, log = run_hook(tmp_path, call, checker=write_json_checker(tmp_path, payload), tool_use_id="u-2")
    assert "check_plans_contradictory" in deny_reason(out)
    assert read_events(log)[-1]["outcome"] == "deny_check_broken"


def test_a_held_codex_stays_held_after_any_single_damage():
    """Each value the guard uses is dropped, changed, or swapped with each other value of the answer."""
    gate = load_gate_module()
    sound = _held()
    assert gate.read_answer(sound, "routine", 0) == ([{"plan": "neon", "model": "gemini-4-neon", "effort": "high"}],
                                                      {"neon": "open", "codex": "hold", "claude": "open"})

    def places(value, at=()):
        for key in value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ():
            yield at + (key,)
            yield from places(value[key], at + (key,))

    def parent(answer, at):
        for key in at[:-1]:
            answer = answer[key]
        return answer

    tried = 0
    spots = list(places(sound))
    changes = [("drop", None)] + [("set", v) for v in (None, "", "open", "hold", "neon", "codex", "claude", "high", 0, True, [], ["x"], {}, "conserving")]
    changes += [("swap", other) for other in spots]
    for at in spots:
        for how, value in changes:
            answer = json.loads(json.dumps(sound))
            if how == "drop":
                del parent(answer, at)[at[-1]]
            elif how == "set":
                parent(answer, at)[at[-1]] = value
            elif at[: len(value)] == value or value[: len(at)] == at:
                continue
            else:
                a, b = parent(answer, at), parent(answer, value)
                a[at[-1]], b[value[-1]] = b[value[-1]], a[at[-1]]
            for returncode in (0, 1):
                got = gate.read_answer(answer, "routine", returncode)
                assert got is None or got[1].get("codex") != "open", (at, how, value)
            tried += 1
    assert tried > 1000


def test_a_repeated_key_makes_the_answer_unreadable(tmp_path):
    """json.loads keeps the last of two equal keys, so an open copy could hide a held Codex."""
    held = json.dumps(make_hold_plan("codex", 1, ["hard_floor"]))
    payload = _edited(lambda p: None)
    row = json.dumps(payload["plans"]["codex"])
    text = json.dumps(payload)
    assert text.count(row) == 1
    text = text.replace(f'"codex": {row}', f'"codex": {held}, "codex": {row}')
    out, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_fake_checker(tmp_path, f"print({text!r})"))
    assert "check_plans_bad_json" in deny_reason(out)


def test_neon_high_first_counts_whatever_its_model_is_called(tmp_path):
    payload = make_neon_first_payload()
    payload["advice"]["choices"][0]["model"] = "gemini-5-neon"
    out, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, payload))
    assert "gemini-5-neon at high" in deny_reason(out)


def test_the_refusal_names_the_setting_that_counts(tmp_path):
    """Review 11: with the variable set, adding or mending the file changes nothing."""
    write_guard_config(tmp_path, {"version": 1, "check_cmd": str(write_json_checker(tmp_path, _edited(lambda p: None)))})
    call = codex_input(f"{make_ticket()}\n\nwork")
    assert run_hook(tmp_path, call)[0] is None
    for value in ("", "/gone/checker"):
        reason = deny_reason(run_hook(tmp_path, call, extra_env={"CLAVAIN_LAUNCH_CHECK_CMD": value})[0])
        assert "CLAVAIN_LAUNCH_CHECK_CMD is set" in reason and "start them without it" in reason and "CLAVAIN_NEON_HELPER_GATE=0" in reason
    folder = tmp_path / "home" / ".config" / "clavain"
    folder.chmod(0)
    try:
        reason = deny_reason(run_hook(tmp_path, call)[0])
    finally:
        folder.chmod(0o755)
    assert "neon-guard.json is missing, can't be read" in reason and "CLAVAIN_LAUNCH_CHECK_CMD" not in reason


def test_failed_checks_refuse_and_name_the_fault(tmp_path):
    codex_first = _edited(lambda p: None)
    checkers = [
        ("check_plans_exit_3", write_fake_checker(tmp_path, "import sys; print('{\"advice\": null}'); sys.exit(3)", "exit3.py")),
        ("check_plans_bad_json", write_fake_checker(tmp_path, "print('{broken')", "bad.py")),
        ("check_plans_bad_json", write_fake_checker(tmp_path, "pass", "empty.py")),
        ("check_plans_bad_json", write_fake_checker(tmp_path, "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')", "bytes.py")),
        ("check_plans_contradictory", write_fake_checker(tmp_path, "print('[]')", "list.py")),
        ("check_plans_contradictory", write_json_checker(tmp_path, codex_first, exit_code=1, name="badexit.py")),
    ]
    for idx, (code, checker) in enumerate(checkers):
        out, err, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=checker, tool_use_id=f"u-s1-{idx}")
        reason = deny_reason(out)
        assert code in reason and "use another plan" in reason and err == ""

    events = read_events(log)
    assert [e["outage_code"] for e in events] == [c[0] for c in checkers]
    assert {e["outcome"] for e in events} == {"deny_check_broken"}


def test_non_target_fast_path_antigravity_and_kill_switch(tmp_path):
    sentinel = tmp_path / "checker_ran"
    sentinel_checker = write_fake_checker(
        tmp_path,
        f"from pathlib import Path; Path({str(sentinel)!r}).write_text('ran'); raise SystemExit(0)",
        name="sentinel.py",
    )

    # Non-Codex targets (antigravity, anthropic), reviews, unticketed, hard, and mislabelled review never invoke checker
    for idx, args in enumerate([
        {"role": "implementation", "task": f"{make_ticket()}\n\nwork", "target": {"providerInstanceId": "antigravity", "model": "gemini-4-neon"}},
        {"role": "implementation", "task": f"{make_ticket()}\n\nwork", "target": {"providerInstanceId": "anthropic", "model": "claude-opus-5-6"}},
        {"role": "review", "clientRequestId": "rev-1", "task": f"Review: bead=proj-abc.1 round=1 class=live\n{make_ticket(kind='review', need='review')}\n\nreview", "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra"}},
        codex_input("Build feature without ticket"),
        codex_input(f"{make_ticket(kind='build', need='hard')}\n\ncomplex task"),
        codex_input(f"{make_ticket(kind='review', need='review')}\n\nmislabelled review"),
    ]):
        out, err, log = run_hook(tmp_path, args, checker=sentinel_checker, tool_use_id=f"u-fp-{idx}")
        assert out is None and err == ""
    assert not sentinel.exists()

    events = read_events(log)
    assert [e["outcome"] for e in events] == [
        "allow_no_ticket",
        "allow_non_target_claimed",
        "allow_review_claim_non_review_role",
    ]
    assert events[1]["kind_need_overridden"] is True
    assert events[2]["is_target_launch"] is False

    # Antigravity eager & lazy shapes refuse Neon-first
    neon_checker = write_json_checker(tmp_path, make_neon_first_payload(), name="ag_neon.py")
    for lazy in (False, True):
        out_ag, _, _ = run_hook(
            tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=neon_checker, antigravity=True, lazy=lazy
        )
        assert "gemini-4-neon at high" in deny_reason(out_ag, antigravity=True)

    # Off switch CLAVAIN_NEON_HELPER_GATE=0 disables only this check; GPT 6.2 & review guards remain active
    off = {"CLAVAIN_NEON_HELPER_GATE": "0"}
    out_off, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=neon_checker, extra_env=off)
    assert out_off is None

    out_gpt62, _, _ = run_hook(
        tmp_path,
        {"role": "implementation", "task": f"{make_ticket()}\n\nwork", "target": {"providerInstanceId": "codex", "model": "gpt-6.2-astra"}},
        checker=neon_checker,
        extra_env=off,
    )
    assert "forbidden" in deny_reason(out_gpt62).lower()

    out_rev, _, _ = run_hook(
        tmp_path,
        {"role": "review", "task": "missing review header", "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra"}},
        checker=neon_checker,
        extra_env=off,
    )
    assert "review launch refused" in deny_reason(out_rev).lower()
