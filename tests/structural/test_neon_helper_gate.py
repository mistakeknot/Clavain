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

MAX_AGE_MS = 900_000  # 15 minutes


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


def cache_path_for(tmp_path, need="routine", state_dir=None):
    return (state_dir or (tmp_path / "state")) / "clavain" / "neon-cache" / f"neon-first-{need}.json"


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

def test_outside_user_no_checker_configured_allows_silently_without_files_or_processes(tmp_path):
    state = tmp_path / "state"
    # Even if another Clavain feature already created state/clavain/reviews, an outside user must stay silent
    (state / "clavain" / "reviews").mkdir(parents=True)

    for idx, task in enumerate((f"{make_ticket()}\n\nwork", "Unticketed routine work", f"{make_ticket(need='hard')}\n\nhard")):
        out, err, log = run_hook(tmp_path, codex_input(task), state_dir=state, tool_use_id=f"u-out-{idx}")
        assert out is None
        assert err == ""
        assert not log.exists(), "outside user must not create neon-guard.jsonl"

    out_ag, err_ag, log_ag = run_hook(
        tmp_path, codex_input(f"{make_ticket()}\n\nwork"), state_dir=state, antigravity=True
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
    assert "gemini-4-neon/high" in deny_reason(out1)
    assert err1 == ""

    # 2. Config file pointing to non-.py executable script (mode 0755) -> runs directly and allows Codex-first
    cache_path_for(tmp_path, "routine").unlink(missing_ok=True)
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
    assert "gemini-4-neon/high" in deny_reason(out3)
    assert err3 == ""

    # 4. Invalid/absent CLAVAIN_LAUNCH_CHECK_CMD wins over valid neon-guard.json (no silent fallback)
    out4, err4, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket()}\n\nwork"),
        checker=tmp_path / "does_not_exist.py",
        tool_use_id="u-cfg4",
    )
    assert out4 is None
    assert len(err4.strip().splitlines()) == 1
    assert "checker_absent" in err4

    events = read_events(log)
    assert [e["outcome"] for e in events] == [
        "deny_prefer_neon",
        "allow_neon_not_first",
        "deny_prefer_neon",
        "allow_checker_config_error",
    ]
    assert events[3]["outage_code"] == "checker_absent"


# --- Previously configured machine notices missing setting & unusable settings ---

def test_previously_configured_machine_notices_missing_setting(tmp_path):
    fresh = now_ms() - 60_000
    checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="valid.py")
    cfg_path = write_guard_config(tmp_path, {"version": 1, "check_cmd": str(checker)})

    # 1. Guard runs with a valid checker -> refuses and marks machine as having used the guard
    out1, err1, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nSECRET_CANARY_MISS"), tool_use_id="u-m1")
    assert "gemini-4-neon/high" in deny_reason(out1)
    assert err1 == ""
    assert (tmp_path / "state" / "clavain" / "neon-guard-used").exists()

    # 2. Setting is removed (config file deleted, env unset) -> must allow, record own code, and emit 1 stderr line
    cfg_path.unlink()
    out2, err2, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nSECRET_CANARY_MISS"), tool_use_id="u-m2")
    assert out2 is None
    lines = [line for line in err2.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "checker_config_missing" in lines[0]
    assert "SECRET_CANARY_MISS" not in err2
    assert str(tmp_path) not in err2

    events = read_events(log)
    assert events[1]["decision"] == "allow"
    assert events[1]["outcome"] == "allow_checker_config_error"
    assert events[1]["outage_code"] == "checker_config_missing"
    assert "SECRET_CANARY_MISS" not in log.read_text(encoding="utf-8")

    # 3. Upgrade case: even without neon-guard-used marker, prior live_check_plans log triggers missing-setting notice
    (tmp_path / "state" / "clavain" / "neon-guard-used").unlink()
    out3, err3, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), tool_use_id="u-m3")
    assert out3 is None
    assert "checker_config_missing" in err3
    assert read_events(log)[2]["outcome"] == "allow_checker_config_error"


def test_unusable_checker_config_file_or_command_allows_records_and_warns_stderr(tmp_path):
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
            assert out is None, f"case {name} must allow; got {out}"
            err_lines = [line for line in err.splitlines() if line.strip()]
            assert len(err_lines) == 1, f"case {name} expected 1 stderr line; got {err!r}"
            assert expected_code in err_lines[0], f"case {name} expected {expected_code} in {err_lines[0]!r}"
            assert canary not in err
            assert str(tmp_path) not in err
            [evt] = read_events(log)
            assert evt["decision"] == "allow"
            assert evt["outcome"] == "allow_checker_config_error"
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
        assert "gemini-4-neon/high" in reason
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
        assert "gemini-4-neon/high" in deny_reason(out)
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
                {"code": code, "rule": f"policy:{code}", "bead": f"proj-test{i}", "expires_at_ms": exp}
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

    # Valid exception + Neon first + Codex freshly held -> MUST REFUSE (reserves never skipped)
    p_codex_held = make_neon_first_payload(
        fresh,
        codex_plan=make_hold_plan("codex", fresh, ["below_provider_floor", "hard_floor"]),
        include_codex_choice=False,
    )
    out_held, _, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket(bead='proj-test0')}\n\nwork"),
        checker=write_json_checker(tmp_path, p_codex_held, name="exc_held.py"),
        tool_use_id="u-e-held",
    )
    reason_held = deny_reason(out_held)
    assert "codex" in reason_held.lower() and "reserve" in reason_held.lower()

    # Valid exception + Neon first + Codex open (conserving / not in choices) -> ALLOW
    p_codex_conserving = make_neon_first_payload(
        fresh, codex_plan=make_open_plan("codex", fresh, 30.0), include_codex_choice=False
    )
    out_cons, _, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket(bead='proj-test0')}\n\nwork"),
        checker=write_json_checker(tmp_path, p_codex_conserving, name="exc_cons.py"),
        tool_use_id="u-e-cons",
    )
    assert out_cons is None

    # Valid exception + Neon first + Codex reading failed -> S1(a) outage allow
    p_codex_fail = make_neon_first_payload(
        fresh,
        codex_plan=make_hold_plan("codex", None, ["check_failed:CalledProcessError"], omit_observed_at=True),
        include_codex_choice=False,
    )
    out_fail, _, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket(bead='proj-test0')}\n\nwork"),
        checker=write_json_checker(tmp_path, p_codex_fail, name="exc_fail.py"),
        tool_use_id="u-e-fail",
    )
    assert out_fail is None

    events = read_events(log)
    assert [e["exception_code"] for e in events[:6]] == codes
    assert all(e["outcome"] == "allow_proven_exception" for e in events[:6])
    assert events[6]["outcome"] == "deny_exception_codex_held" and events[6]["codex_state"] == "full"
    assert events[7]["outcome"] == "allow_proven_exception" and events[7]["codex_reason"] == "conserving"
    assert events[8]["outcome"] == "allow_s1_outage_fallback" and events[8]["outage_code"] == "codex_check_failed"
    assert "PROMPT_SECRET_" not in log.read_text(encoding="utf-8")


def test_exceptions_require_expiry_and_bead_or_request_id_and_reject_symlinks(tmp_path):
    fresh = now_ms() - 60_000
    checker = write_json_checker(tmp_path, make_neon_first_payload(fresh), name="exc_rules.py")

    write_exceptions(
        tmp_path,
        {
            "version": 1,
            "exceptions": [
                {"code": "explicit_pin", "rule": "ops:expired", "bead": "proj-abc.1", "expires_at_ms": now_ms() - 10_000},
                {"code": "own-choice", "rule": "lead:pref", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000},
                {"code": "explicit_pin", "rule": "ops:wildcard", "expires_at_ms": now_ms() + 3_600_000},
                {"code": "explicit_pin", "rule": "ops:noexp", "bead": "proj-abc.1"},
                {"code": "role_restriction", "rule": "ops:role-only", "role": "implementation", "expires_at_ms": now_ms() + 3_600_000},
            ],
        },
    )
    out1, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork", req_id="req-6"), checker=checker, tool_use_id="u-x1")
    assert "gemini-4-neon/high" in deny_reason(out1)

    # client_request_id + expiry (no bead) matches and allows
    write_exceptions(
        tmp_path,
        {
            "version": 1,
            "exceptions": [
                {"code": "explicit_pin", "rule": "ops:req-pin", "client_request_id": "req-6", "expires_at_ms": now_ms() + 3_600_000},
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
            "exceptions": [{"code": "explicit_pin", "rule": "ops:pin", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}],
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
    assert "gemini-4-neon/high" in deny_reason(out3)


def test_allows_when_fresh_advice_not_neon_first_and_distinct_plan_reasons(tmp_path):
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
        assert out is None
        assert err == ""

    events = read_events(log)
    assert [(e["outcome"], e["neon_state"], e["neon_reason"], e["codex_state"], e["codex_reason"]) for e in events] == [
        ("allow_neon_not_first", "full", "below_provider_floor", "open", "advised_first"),
        ("allow_neon_not_first", "held", "neon_not_available", "open", "advised_first"),
        ("allow_s1_outage_fallback", "reading_failed", "check_failed", "open", "advised_first"),
        ("allow_codex_not_offered", "open", "outranked", "open", "conserving"),
    ]


def test_no_choices_refuses_only_on_fresh_codex_non_open_and_mixed_failures(tmp_path):
    fresh = now_ms() - 60_000
    base_adv = {"kind": "routine", "by": [], "choices": [], "why": None, "not_now": {"neon": "the check says hold", "codex": "the check says hold"}}

    # 1. Neon fresh hold, Codex failed -> ALLOW + outage
    p1 = {"advice": base_adv, "plans": {"neon": make_hold_plan("neon", fresh, ["below_provider_floor"]), "codex": make_hold_plan("codex", None, ["check_failed:CalledProcessError"], omit_observed_at=True)}}
    out1, _, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p1, exit_code=1, name="nc1.py"), tool_use_id="u-nc1")
    assert out1 is None

    # 2. Neon failed, Codex fresh non-open -> REFUSE wait with next step
    p2 = {"advice": base_adv, "plans": {"neon": make_hold_plan("neon", None, ["check_failed:RuntimeError"], omit_observed_at=True), "codex": make_hold_plan("codex", fresh, ["below_provider_floor", "hard_floor"])}}
    out2, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p2, exit_code=1, name="nc2.py"), tool_use_id="u-nc2")
    reason2 = deny_reason(out2)
    assert "wait" in reason2.lower() and ("hold" in reason2.lower() or "yield" in reason2.lower())

    # 3. Codex undated hold -> ALLOW + outage
    p3 = {"advice": base_adv, "plans": {"neon": make_hold_plan("neon", fresh, ["below_provider_floor"]), "codex": make_hold_plan("codex", None, ["account_held:acct01"])}}
    out3, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p3, exit_code=1, name="nc3.py"), tool_use_id="u-nc3")
    assert out3 is None

    # 4. Codex dated hold with EMPTY or UNKNOWN reasons -> ALLOW + outage (never refuse without known reserve reason)
    p4_empty = {"advice": base_adv, "plans": {"neon": make_hold_plan("neon", fresh, ["below_provider_floor"]), "codex": make_hold_plan("codex", fresh, [])}}
    out4, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p4_empty, exit_code=1, name="nc4.py"), tool_use_id="u-nc4")
    assert out4 is None

    p5_unk = {"advice": base_adv, "plans": {"neon": make_hold_plan("neon", fresh, ["below_provider_floor"]), "codex": make_hold_plan("codex", fresh, ["below_provider_floor", "unrecognized_probe_fault"])}}
    out5, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p5_unk, exit_code=1, name="nc5.py"), tool_use_id="u-nc5")
    assert out5 is None

    # 5. Exception path consistent on empty/unknown Codex hold reasons -> ALLOW + outage
    write_exceptions(tmp_path, {"version": 1, "exceptions": [{"code": "explicit_pin", "rule": "ops:g2", "bead": "proj-abc.1", "expires_at_ms": now_ms() + 3_600_000}]})
    p6 = make_neon_first_payload(fresh, codex_plan=make_hold_plan("codex", fresh, []), include_codex_choice=False)
    out6, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p6, name="nc6.py"), tool_use_id="u-nc6")
    assert out6 is None

    p7 = make_neon_first_payload(fresh, codex_plan=make_hold_plan("codex", fresh, ["unknown_reason"]), include_codex_choice=False)
    out7, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=write_json_checker(tmp_path, p7, name="nc7.py"), tool_use_id="u-nc7")
    assert out7 is None

    events = read_events(log)
    assert [e["outcome"] for e in events] == [
        "allow_s1_outage_fallback",
        "deny_advice_wait",
        "allow_s1_outage_fallback",
        "allow_s1_outage_fallback",
        "allow_s1_outage_fallback",
        "allow_s1_outage_fallback",
        "allow_s1_outage_fallback",
    ]
    assert (events[3]["codex_state"], events[3]["codex_reason"]) == ("reading_failed", "empty_hold_reasons")
    assert (events[4]["codex_state"], events[4]["codex_reason"]) == ("reading_failed", "unknown_hold_reason")
    assert (events[5]["codex_state"], events[5]["codex_reason"]) == ("reading_failed", "empty_hold_reasons")
    assert (events[6]["codex_state"], events[6]["codex_reason"]) == ("reading_failed", "unknown_hold_reason")


# --- Item 6 (Finding 1): Warm cache + live non-Neon-first answer clears cache even on outages ---

def test_warm_cache_and_live_non_neon_first_clears_cache_including_outages(tmp_path):
    fresh = now_ms() - 60_000
    calls_file = tmp_path / "calls.txt"
    payload = make_neon_first_payload(fresh)
    counting_neon = write_fake_checker(
        tmp_path,
        f"import json; from pathlib import Path\n"
        f"p = Path({str(calls_file)!r})\n"
        f"p.write_text((p.read_text() if p.exists() else '') + 'x')\n"
        f"print(json.dumps({payload!r}))\n",
        name="counting_neon.py",
    )

    # 1. Cold call caches Neon-first; warm call reuses cache; forged allow cache rejected; TTL expiry refreshes
    out1, _, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=counting_neon, tool_use_id="u-c1")
    assert "gemini-4-neon/high" in deny_reason(out1)
    assert len(calls_file.read_text()) == 1

    out2, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=counting_neon, tool_use_id="u-c2")
    assert "gemini-4-neon/high" in deny_reason(out2)
    assert len(calls_file.read_text()) == 1

    cpath = cache_path_for(tmp_path, "routine")
    forged = {
        "advice": {"kind": "routine", "by": [], "choices": [{"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high"}], "why": "forged", "not_now": {"neon": "hold"}},
        "plans": {"codex": make_open_plan("codex", fresh, 50.0)},
    }
    cpath.write_text(json.dumps({"version": 1, "cached_at_ms": now_ms(), "data": forged}), encoding="utf-8")
    out3, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=counting_neon, tool_use_id="u-c3")
    assert "gemini-4-neon/high" in deny_reason(out3)
    assert len(calls_file.read_text()) == 2

    wrapper = json.loads(cpath.read_text(encoding="utf-8"))
    wrapper["cached_at_ms"] = now_ms() - 125_000
    cpath.write_text(json.dumps(wrapper), encoding="utf-8")
    out4, _, _ = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=counting_neon, tool_use_id="u-c4")
    assert "gemini-4-neon/high" in deny_reason(out4)
    assert len(calls_file.read_text()) == 3

    # 2. Reviewer's exact Finding 1 cases:
    # Exception launch bypasses warm cache and gets a live outage answer where Neon is freshly FULL
    # while Codex is (a) failed, (b) undated, or (c) open/not offered.
    # Each MUST clear the warm cache so the next ordinary launch is NOT refused from the old cache!
    write_exceptions(
        tmp_path,
        {
            "version": 1,
            "exceptions": [{"code": "explicit_pin", "rule": "ops:cache-clear", "bead": "proj-exc.1", "expires_at_ms": now_ms() + 3_600_000}],
        },
    )
    outage_cases = [
        (
            "codex_failed",
            {
                "advice": {"kind": "routine", "by": [], "choices": [], "why": None, "not_now": {"neon": "the check says hold", "codex": "the check says hold"}},
                "plans": {
                    "neon": make_hold_plan("neon", fresh, ["below_provider_floor", "hard_floor"]),
                    "codex": make_hold_plan("codex", None, ["check_failed:CalledProcessError"], omit_observed_at=True),
                },
            },
        ),
        (
            "codex_undated",
            {
                "advice": {"kind": "routine", "by": [], "choices": [], "why": None, "not_now": {"neon": "the check says hold", "codex": "the check says hold"}},
                "plans": {
                    "neon": make_hold_plan("neon", fresh, ["below_provider_floor"]),
                    "codex": make_hold_plan("codex", None, ["account_held:acct01"]),
                },
            },
        ),
        (
            "codex_not_offered",
            {
                "advice": {
                    "kind": "routine",
                    "by": [],
                    "choices": [],
                    "why": None,
                    "not_now": {
                        "neon": "the check says hold",
                        "codex": "conserving, so its strongest model is kept for required reviews and hard architecture decisions",
                    },
                },
                "plans": {
                    "neon": make_hold_plan("neon", fresh, ["below_provider_floor"]),
                    "codex": make_open_plan("codex", fresh, 35.0),
                },
            },
        ),
    ]

    for label, live_outage_payload in outage_cases:
        case_state = tmp_path / f"state_{label}"
        case_cache = cache_path_for(tmp_path, "routine", state_dir=case_state)

        # Populate warm Neon-first cache
        out_warm, _, _ = run_hook(
            tmp_path,
            codex_input(f"{make_ticket(bead='proj-ord.1')}\n\nwork"),
            checker=counting_neon,
            state_dir=case_state,
            tool_use_id=f"u-{label}-warm",
        )
        assert "gemini-4-neon/high" in deny_reason(out_warm)
        assert case_cache.exists()

        # Exception launch runs live and gets outage where Neon is freshly full
        live_checker = write_json_checker(tmp_path, live_outage_payload, exit_code=1, name=f"live_{label}.py")
        out_exc, _, _ = run_hook(
            tmp_path,
            codex_input(f"{make_ticket(bead='proj-exc.1')}\n\nwork"),
            checker=live_checker,
            state_dir=case_state,
            tool_use_id=f"u-{label}-exc",
        )
        assert out_exc is None
        assert not case_cache.exists(), f"live non-Neon-first outage ({label}) must clear warm cache"

        # Next ordinary launch MUST NOT be refused from the old cache
        out_next, _, case_log = run_hook(
            tmp_path,
            codex_input(f"{make_ticket(bead='proj-ord.2')}\n\nwork"),
            checker=live_checker,
            state_dir=case_state,
            tool_use_id=f"u-{label}-next",
        )
        assert out_next is None, f"next ordinary launch after {label} must not be refused from stale cache"
        case_events = read_events(case_log)
        assert case_events[-1]["advice_source"] == "live_check_plans"
        assert case_events[-1]["outcome"] == "allow_s1_outage_fallback"


# --- Item 7 (Findings 2 & 3): neon_usage_low_or_unknown reason & separate summary counts ---

def test_neon_usage_low_or_unknown_has_visible_reason_and_summary_splits_outcomes(tmp_path):
    fresh = now_ms() - 60_000

    # 1. Live record for neon_usage_low_or_unknown: clean reason & outage_code (no doubled neon_neon_ prefix)
    p_low_or_unk = {
        "advice": {
            "kind": "routine",
            "by": [],
            "choices": [{"plan": "codex", "check": "codex", "model": "gpt-6.3-astra", "effort": "high", "percent_left": 50.0}],
            "why": "Neon held",
            "not_now": {"neon": "the check says hold"},
        },
        "plans": {
            "neon": make_hold_plan("neon", None, ["neon_usage_low_or_unknown:neon"]),
            "codex": make_open_plan("codex", fresh, 50.0),
        },
    }
    out_lu, err_lu, log = run_hook(
        tmp_path,
        codex_input(f"{make_ticket()}\n\nwork"),
        checker=write_json_checker(tmp_path, p_low_or_unk, name="low_unk.py"),
        tool_use_id="u-lu1",
    )
    assert out_lu is None and err_lu == ""

    # 2. Contrast with another failed reading (check_failed)
    p_other_fail = {
        "advice": p_low_or_unk["advice"],
        "plans": {
            "neon": make_hold_plan("neon", None, ["check_failed:RuntimeError"], omit_observed_at=True),
            "codex": make_open_plan("codex", fresh, 50.0),
        },
    }
    out_of, _, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket()}\n\nwork"),
        checker=write_json_checker(tmp_path, p_other_fail, name="other_fail.py"),
        tool_use_id="u-of1",
    )
    assert out_of is None

    # 3. Also test choices=[] where Codex failed and Neon had neon_usage_low_or_unknown
    p_mixed_lu = {
        "advice": {"kind": "routine", "by": [], "choices": [], "why": None, "not_now": {"neon": "the check says hold", "codex": "the check says hold"}},
        "plans": {
            "neon": make_hold_plan("neon", None, ["neon_usage_low_or_unknown:neon"]),
            "codex": make_hold_plan("codex", None, ["check_failed:CalledProcessError"], omit_observed_at=True),
        },
    }
    out_mlu, _, _ = run_hook(
        tmp_path,
        codex_input(f"{make_ticket()}\n\nwork"),
        checker=write_json_checker(tmp_path, p_mixed_lu, exit_code=1, name="mixed_lu.py"),
        tool_use_id="u-mlu1",
    )
    assert out_mlu is None

    events = read_events(log)
    assert events[0]["neon_state"] == "reading_failed"
    assert events[0]["neon_reason"] == "neon_usage_low_or_unknown"
    assert events[0]["outage_code"] == "neon_usage_low_or_unknown"
    assert events[1]["neon_reason"] == "check_failed"
    assert events[1]["outage_code"] == "neon_check_failed"
    assert events[2]["neon_reason"] == "neon_usage_low_or_unknown"
    assert "neon_usage_low_or_unknown" in events[2]["outage_code"]

    # 4. Summary separates Neon refusals, allowed exceptions, held-Codex refusals, and neon_usage_low_or_unknown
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
        {"call_id": "c12", "is_target_launch": False, "decision": "allow", "outcome": "allow_non_target_claimed"},
    ]
    summary = mod.summarize_records(records)
    assert "neon_or_exception_total" not in summary, "summary must not add Neon refusals, exceptions, and held-Codex refusals into one number"
    assert summary["target_total"] == 10
    assert summary["evaluated_total"] == 6
    assert summary["deny_prefer_neon_total"] == 1
    assert summary["allow_proven_exception_total"] == 1
    assert summary["deny_exception_codex_held_total"] == 1
    assert summary["allow_neon_not_first_total"] == 1
    assert summary["allow_codex_not_offered_total"] == 1
    assert summary["deny_advice_wait_total"] == 1
    assert summary["target_outage_total"] == 4
    assert summary["outage_total"] == 5
    assert summary["timeout_total"] == 1
    assert summary["neon_usage_low_or_unknown_total"] == 1
    assert summary["other_failed_reading_total"] == 1
    assert summary["gate_fault_total"] == 1
    assert summary["config_error_total"] == 1
    assert summary["outage_by_reason"]["neon_usage_low_or_unknown"] == 1
    assert summary["outage_by_reason"]["neon_check_failed"] == 1
    assert summary["outage_by_reason"]["check_plans_timeout"] == 1
    assert summary["outage_by_reason"]["checker_config_missing"] == 1


# --- Freshness boundary, S1 outages, fast paths, Antigravity & kill switch ---

def test_exact_freshness_boundary_and_s1_outage_fallbacks(tmp_path):
    mod = load_gate_module()
    fixed_now = 1_798_571_520_000
    assert mod.validate_advice_payload(make_neon_first_payload(fixed_now - (MAX_AGE_MS - 1)), "routine", fixed_now, 0)[0] == "ok"
    assert mod.validate_advice_payload(make_neon_first_payload(fixed_now - MAX_AGE_MS), "routine", fixed_now, 0)[:2] == ("outage", "advice_stale")

    now = now_ms()
    checkers = [
        ("check_plans_exit_3", write_fake_checker(tmp_path, "import sys; print('{\"advice\": null}'); sys.exit(3)", "exit3.py")),
        ("check_plans_bad_json", write_fake_checker(tmp_path, "print('{broken')", "bad.py")),
        ("advice_stale", write_json_checker(tmp_path, make_neon_first_payload(now - MAX_AGE_MS - 5_000), name="stale.py")),
        ("advice_future_dated", write_json_checker(tmp_path, make_neon_first_payload(now + 60_000), name="future.py")),
        ("check_plans_contradictory", write_json_checker(tmp_path, make_neon_first_payload(now - 60_000), exit_code=1, name="badexit.py")),
    ]
    for idx, (expected_code, checker) in enumerate(checkers):
        out, err, log = run_hook(tmp_path, codex_input(f"{make_ticket()}\n\nwork"), checker=checker, tool_use_id=f"u-s1-{idx}")
        assert out is None and err == "", f"S1 outage {expected_code} must allow silently"

    events = read_events(log)
    assert [e["outage_code"] for e in events] == [c[0] for c in checkers]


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
        assert "gemini-4-neon/high" in deny_reason(out_ag, antigravity=True)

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
