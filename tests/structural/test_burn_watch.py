"""Burn decomposition, Codex token counts and the hourly burn watch, on synthetic logs."""
import datetime as dt
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
DECOMPOSE = ROOT / "scripts/burn-decompose.py"
CODEX = ROOT / "scripts/codex-burn.py"
WATCH = ROOT / "scripts/burn-watch.py"
WORKSPACE = "-home-u--bb-machines-host-data-workspaces-thr-ay39nh2cpv"


def claude_line(msg, ts, model="claude-sonnet-5-5", sidechain=False, ttl_1h=0, **usage):
    if ttl_1h:
        usage["cache_creation"] = {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": ttl_1h}
    return json.dumps(dict(type="assistant", requestId=f"r-{msg}", timestamp=ts, isSidechain=sidechain,
                           message=dict(id=msg, model=model, usage=usage)))


def codex_lines(cwd, model, *calls, originator="codex_exec"):
    lines = [json.dumps(dict(type="session_meta", timestamp=calls[0][0], payload=dict(originator=originator, cwd=cwd))),
             json.dumps(dict(type="turn_context", timestamp=calls[0][0], payload=dict(model=model)))]
    total = 0
    for ts, inp, cached, out in calls:
        total += inp
        lines.append(json.dumps(dict(type="event_msg", timestamp=ts, payload=dict(type="token_count", info=dict(
            total_token_usage=dict(input_tokens=total),
            last_token_usage=dict(input_tokens=inp, cached_input_tokens=cached, output_tokens=out,
                                  reasoning_output_tokens=0))))))
    return lines


def write(root, rel, *lines):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def run_json(script, *args):
    r = subprocess.run([sys.executable, str(script), "--json", *args], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def test_decompose_classes_roles_and_shares(tmp_path):
    write(tmp_path, f"{WORKSPACE}/main.jsonl",
          claude_line("m1", "2026-10-16T10:00:00Z", model="claude-opus-5-5", cache_creation_input_tokens=1000, ttl_1h=1000),
          claude_line("m2", "2026-10-16T10:01:00Z", model="claude-opus-5-5", cache_creation_input_tokens=100,
                      cache_read_input_tokens=120_000),
          claude_line("m3", "2026-10-16T10:20:00Z", model="claude-opus-5-5", cache_creation_input_tokens=400))
    write(tmp_path, f"{WORKSPACE}/main/subagents/a.jsonl",
          claude_line("m4", "2026-10-16T10:05:00Z", output_tokens=100))
    data = run_json(DECOMPOSE, "--root", str(tmp_path), "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z")
    assert data["calls"] == 4
    assert data["by_class"]["session_start_write"] == 1250 + 0  # m1, plus m4 opening its own transcript with no write
    assert data["by_class"]["incremental_write"] == 125
    assert data["by_class"]["cold_rewrite"] == 500
    assert data["by_class"]["read"] == 12_000
    assert data["cache_write_ttl_tokens"] == {"5m": 0, "1h": 1000}
    # Main sessions are all Opus; the subagent's 500 output weight is not main.
    assert data["main_opus_share"] == 1.0
    assert data["by_model_role"]["sonnet-5-5 sub"] == 500
    # Only m2 (120k read + 100 write) sits above 100k context.
    assert data["large_context_share"] == round(12_125 / data["weighted_total"], 4)
    assert data["by_hour"] == {"2026-10-16T10:00Z": data["weighted_total"]}
    assert data["by_lineage"][0]["lineage"] == "thr_ay39nh2cpv" and data["by_lineage"][0]["sessions"] == 2


def test_codex_report_groups_and_window(tmp_path):
    write(tmp_path, "2026/10/16/a.jsonl", *codex_lines(
        "/x/host-data/worktrees/thr_vn99e647a6-1/repo", "gpt-6.2-sol",
        ("2026-10-16T10:00:00Z", 1000, 900, 10), ("2026-10-16T10:30:00Z", 2000, 1800, 20),
        ("2026-10-16T12:00:00Z", 5000, 0, 0), originator="bb"))
    write(tmp_path, "2026/10/16/b.jsonl", *codex_lines(
        "/x/projects/Clavain", "gpt-6.2-astra", ("2026-10-16T10:10:00Z", 3000, 0, 5)))
    data = run_json(CODEX, "--root", str(tmp_path), "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z")
    assert data["sessions"] == 2
    assert data["totals"]["input_tokens"] == 6000 and data["totals"]["cached_input_tokens"] == 2700
    assert data["models"] == {"gpt-6.2-sol": 2, "gpt-6.2-astra": 1}
    assert {r["lineage"]: r["input_tokens"] for r in data["by_lineage"]} == {"thr_vn99e647a6": 3000, "Clavain": 3000}
    assert {r["originator"]: r["sessions"] for r in data["by_originator"]} == {"bb": 1, "codex_exec": 1}
    assert data["median_session_input"] == 3000


FAKE_BB = """#!/bin/sh
echo "$@" >> "{log}"
if [ "$1 $2" = "thread list" ]; then cat "{threads}"; exit 0; fi
if [ "$1 $2" = "thread tell" ]; then cp "$7" "{log}.msg"; exit {tell_exit}; fi
exit 9
"""


def watch_env(tmp_path, config, threads=None, tell_exit=0):
    claude, codex, state = tmp_path / "claude", tmp_path / "codex", tmp_path / "state"
    claude.mkdir(exist_ok=True)
    codex.mkdir(exist_ok=True)
    log = tmp_path / "bb.log"
    threads_file = tmp_path / "threads.json"
    threads_file.write_text(json.dumps(threads if threads is not None else [
        {"id": "thr_steward001", "title": "#Token-Efficiency | steward", "archivedAt": None},
        {"id": "thr_oldsteward", "title": "#Token-Efficiency", "archivedAt": 1790525542395},
    ]))
    bb = tmp_path / "bb"
    bb.write_text(FAKE_BB.format(log=log, threads=threads_file, tell_exit=tell_exit))
    bb.chmod(0o755)
    config = {"alert": {"thread_title_prefix": "#Token-Efficiency", "bb": str(bb)}, **config}
    (tmp_path / "config.json").write_text(json.dumps(config))
    return claude, codex, state, log


def watch(tmp_path, claude, codex, state, now="2026-10-16T12:05:00Z", *extra):
    return subprocess.run([sys.executable, str(WATCH), "--config", str(tmp_path / "config.json"),
                           "--state-dir", str(state), "--claude-root", str(claude), "--codex-root", str(codex),
                           "--now", now, *extra], capture_output=True, text=True)


def busy_hours(claude):
    # 2M weighted output in each of 10:00 and 11:00.
    write(claude, f"{WORKSPACE}/s.jsonl",
          claude_line("h1", "2026-10-16T10:10:00Z", output_tokens=400_000),
          claude_line("h2", "2026-10-16T11:10:00Z", output_tokens=400_000))


def test_quiet_hour_sends_nothing_and_writes_snapshot(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 5_000_000, "retired_models": ["opus-4-7"]})
    busy_hours(claude)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0, r.stderr
    assert "0 breach(es)" in r.stdout
    assert not log.exists()
    snap = json.loads((state / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap["breaches"] == [] and snap["claude"]["weighted_total"] == 4_000_000


def test_breach_messages_the_unarchived_steward_once(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000, "realert_hours": 6})
    busy_hours(claude)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0, r.stderr
    calls = log.read_text().splitlines()
    assert calls[-1].startswith("thread tell thr_steward001 --mode auto --message-file")
    body = Path(f"{log}.msg").read_text()
    assert "above 1.0M/h for 2 hours: 10:00Z 2.0M, 11:00Z 2.0M" in body
    # The next hour, the same breach is inside the re-alert period: no second message.
    write(claude, f"{WORKSPACE}/t.jsonl", claude_line("h3", "2026-10-16T12:10:00Z", output_tokens=400_000))
    r = watch(tmp_path, claude, codex, state, "2026-10-16T13:05:00Z")
    assert r.returncode == 0 and "0 alerted" in r.stdout
    assert len([c for c in log.read_text().splitlines() if c.startswith("thread tell")]) == 1


def test_one_quiet_hour_in_the_run_is_not_a_breach(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    write(claude, f"{WORKSPACE}/s.jsonl", claude_line("h2", "2026-10-16T11:10:00Z", output_tokens=400_000))
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0 and "0 breach(es)" in r.stdout and not log.exists()


def test_retired_codex_model_and_share_floor(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"retired_models": ["gpt-5.6-sol"], "main_opus_share_max": 0.1,
                                                     "share_min_weighted": 10_000_000})
    write(claude, f"{WORKSPACE}/s.jsonl", claude_line("o1", "2026-10-16T11:00:00Z", model="claude-opus-5-5", output_tokens=10))
    write(codex, "2026/10/16/a.jsonl", *codex_lines("/x/projects/p", "gpt-5.6-sol", ("2026-10-16T11:30:00Z", 10, 0, 1)))
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0, r.stderr
    body = Path(f"{log}.msg").read_text()
    assert "retired model gpt-5.6-sol" in body
    # The Opus share is 100% but the window burned far below the floor, so it is not a breach.
    assert "Opus share" not in body.split("\n\n")[1]


def test_dry_run_prints_and_writes_nothing(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000, "keep_days": 1})
    busy_hours(claude)
    r = watch(tmp_path, claude, codex, state, "2026-10-16T12:05:00Z", "--dry-run")
    assert r.returncode == 0 and r.stdout.startswith("Burn watch:") and "1 would alert" in r.stdout
    assert not log.exists() and not state.exists()
    # After a real alert, a dry run in the same hour leaves its evidence alone and prunes nothing.
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0 and "1 alerted" in r.stdout
    old = state / "snapshots/2026-10-01T0000Z.json"
    old.write_text("{}")
    before = {p.name: p.read_bytes() for p in state.rglob("*") if p.is_file()}
    r = watch(tmp_path, claude, codex, state, "2026-10-16T12:30:00Z", "--dry-run")
    assert r.returncode == 0 and "0 would alert" in r.stdout
    assert {p.name: p.read_bytes() for p in state.rglob("*") if p.is_file()} == before


def test_cannot_assess_cases(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000, "hourly_burn_maxx": 1})
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and "unknown keys: hourly_burn_maxx" in r.stderr
    # Two live threads match the prefix: refuse to guess, keep the breach unsent so it retries next hour.
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000}, threads=[
        {"id": "thr_a000000001", "title": "#Token-Efficiency | steward", "archivedAt": None},
        {"id": "thr_b000000002", "title": "#Token-Efficiency | steward 2", "archivedAt": None}])
    busy_hours(claude)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and "found 2" in r.stderr
    assert not (state / "alerted.json").exists()
    snap = json.loads((state / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap["alerted"] == [] and "found 2" in snap["alert_error"]
    # A failed send also stays unrecorded, and the next run delivers it.
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000}, tell_exit=1)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and not (state / "alerted.json").exists()
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    r = watch(tmp_path, claude, codex, state, "2026-10-16T12:20:00Z")
    assert r.returncode == 0 and "1 alerted" in r.stdout
    assert set(json.loads((state / "alerted.json").read_text())) == {"hourly_burn"}


def test_audit_command_findings_and_failure(tmp_path):
    audit = tmp_path / "audit.sh"
    audit.write_text("#!/bin/sh\necho 'thr_x spawned on opus without a receipt'\nexit 1\n")
    audit.chmod(0o755)
    claude, codex, state, log = watch_env(tmp_path, {"audit_command": [str(audit)]})
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0, r.stderr
    assert "thr_x spawned on opus without a receipt" in Path(f"{log}.msg").read_text()
    audit.write_text("#!/bin/sh\nexit 4\n")
    r = watch(tmp_path, claude, codex, tmp_path / "state2")
    assert r.returncode == 2 and "audit command exited 4" in r.stderr


def test_decompose_edges(tmp_path):
    write(tmp_path, f"{WORKSPACE}/main.jsonl",
          # Before the window: not counted, but it is the previous call for the 10:01 write.
          claude_line("p0", "2026-10-16T09:59:00Z", cache_creation_input_tokens=50),
          claude_line("e1", "2026-10-16T10:00:00Z", cache_read_input_tokens=100_000),
          claude_line("e1", "2026-10-16T10:00:00Z", cache_read_input_tokens=100_000, output_tokens=7),
          claude_line("e2", "2026-10-16T10:01:00Z", cache_creation_input_tokens=80),
          claude_line("e3", "2026-10-16T11:00:00Z", output_tokens=1000))
    write(tmp_path, f"{WORKSPACE}/bad.jsonl",
          json.dumps(dict(type="assistant", requestId="r-b", timestamp="2026-10-16T10:30:00Z", message=dict(
              id="b", model="claude-sonnet-5-5", usage=dict(output_tokens="9", cache_creation="bad")))))
    data = run_json(DECOMPOSE, "--root", str(tmp_path), "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z")
    # e1 streamed twice counts once at its largest values; e3 at the window end is out; the
    # malformed call counts with zero tokens.
    assert data["calls"] == 3 and data["unreadable"] == []
    assert data["by_class"]["output"] == 35
    assert data["by_class"]["incremental_write"] == 100 and data["by_class"].get("session_start_write", 0) == 0
    # Exactly 100k context counts as large.
    assert data["large_context_share"] == round(10_035 / data["weighted_total"], 4)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files whatever their mode")
def test_unreadable_transcript_is_not_a_quiet_hour(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    locked = claude / f"{WORKSPACE}/s.jsonl"
    locked.chmod(0)
    try:
        r = watch(tmp_path, claude, codex, state)
        assert r.returncode == 2 and "unreadable" in r.stderr
        r = subprocess.run([sys.executable, str(DECOMPOSE), "--root", str(claude), "--since", "2026-10-16T10:00Z",
                            "--until", "2026-10-16T12:00Z"], capture_output=True, text=True)
        assert r.returncode == 2 and "unreadable transcript" in r.stderr
    finally:
        locked.chmod(0o644)
    assert not log.exists() and not (state / "snapshots").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists directories whatever their mode")
def test_unlistable_directory_is_not_a_quiet_hour(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    write(codex, "2026/10/16/a.jsonl", *codex_lines("/p", "gpt-6.2-sol", ("2026-10-16T10:30:00Z", 10, 0, 1)))
    hidden = [claude / WORKSPACE, codex / "2026"]
    for directory in hidden:
        directory.chmod(0)
    try:
        r = watch(tmp_path, claude, codex, state)
        assert r.returncode == 2 and "unreadable" in r.stderr, r.stderr
        for script, root, text in ((DECOMPOSE, claude, "unreadable transcript"), (CODEX, codex, "unreadable session log")):
            r = subprocess.run([sys.executable, str(script), "--root", str(root), "--since", "2026-10-16T10:00Z",
                                "--until", "2026-10-16T12:00Z"], capture_output=True, text=True)
            assert r.returncode == 2 and text in r.stderr, r.stderr
    finally:
        for directory in hidden:
            directory.chmod(0o755)
    assert not log.exists() and not (state / "snapshots").exists()


def test_codex_repeated_snapshot_counts_once(tmp_path):
    usage = dict(input_tokens=1000, cached_input_tokens=0, output_tokens=1, reasoning_output_tokens=0)
    event = lambda ts: json.dumps(dict(type="event_msg", timestamp=ts, payload=dict(type="token_count", info=dict(
        total_token_usage=dict(input_tokens=1000), last_token_usage=usage))))
    write(tmp_path, "2026/10/16/a.jsonl",
          json.dumps(dict(type="session_meta", timestamp="2026-10-16T10:00:00Z", payload=dict(originator="x", cwd="/p"))),
          json.dumps(dict(type="turn_context", timestamp="2026-10-16T10:00:00Z", payload=dict(model="gpt-6.2-sol"))),
          event("2026-10-16T10:01:00Z"),
          json.dumps(dict(type="turn_context", timestamp="2026-10-16T10:02:00Z", payload=dict(model="gpt-5.6-sol"))),
          event("2026-10-16T10:02:00Z"))
    data = run_json(CODEX, "--root", str(tmp_path), "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z")
    assert data["totals"]["input_tokens"] == 1000 and data["models"] == {"gpt-6.2-sol": 1}


@pytest.mark.parametrize("bad, text", [
    ({"consecutive_hours": "2"}, "consecutive_hours must be a whole number"),
    ({"consecutive_hours": 0}, "consecutive_hours must be a whole number"),
    ({"realert_hours": -1}, "realert_hours must be a positive number"),
    ({"retired_models": "opus"}, "retired_models must be a list"),
    ({"main_opus_share_max": 50}, "main_opus_share_max must be a share"),
    ({"alert": {"thread_title_prefix": "", "bb": "bb"}}, "alert.thread_title_prefix must be"),
    ({"alert": {"thread_title_prefx": "x"}}, "alert has unknown keys: thread_title_prefx"),
    ({"window_hours": None}, "window_hours must be a whole number"),
    ({"retired_models": None}, "retired_models must be a list"),
    ({"share_min_weighted": None}, "share_min_weighted must be a number"),
    ({"realert_hours": None}, "realert_hours must be a positive number"),
    ({"keep_days": None}, "keep_days must be a positive number"),
])
def test_bad_config_values_cannot_assess(tmp_path, bad, text):
    claude, codex, state, log = watch_env(tmp_path, {})
    config = json.loads((tmp_path / "config.json").read_text())
    (tmp_path / "config.json").write_text(json.dumps({**config, **bad}))
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and text in r.stderr, r.stderr


def test_null_threshold_is_off(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": None, "main_opus_share_max": None,
                                                     "audit_command": None, "alert": None})
    busy_hours(claude)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0 and not log.exists(), r.stderr


@pytest.mark.parametrize("stored", ["not json", "[]", '{"hourly_burn": "2026-10-16T11:00:00"}', '{"hourly_burn": 5}'])
def test_damaged_alert_state_cannot_assess(tmp_path, stored):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    state.mkdir()
    (state / "alerted.json").write_text(stored)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and "alert state" in r.stderr
    assert not log.exists() and (state / "alerted.json").read_text() == stored


def test_future_alert_time_does_not_silence(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    state.mkdir()
    (state / "alerted.json").write_text(json.dumps({"hourly_burn": "2099-01-01T00:00:00+00:00"}))
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0 and "1 alerted" in r.stdout
    assert json.loads((state / "alerted.json").read_text())["hourly_burn"].startswith("2026-10-16T12:05")


def test_second_run_refuses_while_the_lock_is_held(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    state.mkdir()
    with open(state / "lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and "another burn-watch run" in r.stderr and not log.exists()
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0 and "1 alerted" in r.stdout


def watch_roots(tmp_path, codex, state, roots=None, now="2026-10-16T12:05:00Z", env=None, *extra):
    cmd = [sys.executable, str(WATCH), "--config", str(tmp_path / "config.json"),
           "--state-dir", str(state), "--codex-root", str(codex), "--now", now]
    for root in roots or ():
        cmd += ["--claude-root", str(root)]
    cmd += list(extra)
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def test_two_folders_combine_and_report_per_folder_including_silent(tmp_path):
    _, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000, "realert_hours": 6})
    first = tmp_path / "alpha/projects"
    second = tmp_path / "beta/projects"
    silent = tmp_path / "gamma/projects"
    silent.mkdir(parents=True)
    # 1.0M in each hour in alpha, 1.0M in each hour in beta => 2.0M/h combined (above 1.0M/h limit).
    write(first, f"{WORKSPACE}/a.jsonl",
          claude_line("a1", "2026-10-16T10:10:00Z", output_tokens=200_000),
          claude_line("a2", "2026-10-16T11:10:00Z", output_tokens=200_000))
    write(second, "-home-u-projects-other/b.jsonl",
          claude_line("b1", "2026-10-16T10:20:00Z", output_tokens=200_000),
          claude_line("b2", "2026-10-16T11:20:00Z", output_tokens=200_000))

    # burn-decompose accepts --claude-root / --root more than once.
    data = run_json(DECOMPOSE, "--claude-root", str(first), "--claude-root", str(second),
                    "--claude-root", str(silent), "--since", "2026-10-16T06:00Z", "--until", "2026-10-16T12:00Z")
    assert data["calls"] == 4 and data["weighted_total"] == 4_000_000
    assert [(r["label"], r["calls"], r["weighted"]) for r in data["by_root"]] == [
        (str(first), 2, 2_000_000),
        (str(second), 2, 2_000_000),
        (str(silent), 0, 0),
    ]

    r = watch_roots(tmp_path, codex, state, [first, second, silent])
    assert r.returncode == 0, r.stderr
    assert "1 alerted" in r.stdout
    snap = json.loads((state / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap["claude"]["weighted_total"] == 4_000_000
    assert [(x["label"], x["calls"], x["weighted"]) for x in snap["claude"]["by_root"]] == [
        (str(first), 2, 2_000_000),
        (str(second), 2, 2_000_000),
        (str(silent), 0, 0),
    ]
    body = Path(f"{log}.msg").read_text()
    assert f"{first} 2 calls 2.0M" in body
    assert f"{second} 2 calls 2.0M" in body
    assert f"{silent} 0 calls 0.0M" in body


def test_same_reply_in_both_folders_counts_once(tmp_path):
    first = tmp_path / "one/projects"
    second = tmp_path / "two/projects"
    write(first, f"{WORKSPACE}/a.jsonl",
          claude_line("shared", "2026-10-16T10:10:00Z", cache_read_input_tokens=10_000, output_tokens=10))
    write(second, f"{WORKSPACE}/b.jsonl",
          claude_line("shared", "2026-10-16T10:10:01Z", cache_read_input_tokens=10_000, output_tokens=50),
          claude_line("only-two", "2026-10-16T10:15:00Z", output_tokens=20))
    data = run_json(DECOMPOSE, "--root", str(first), "--root", str(second),
                    "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z")
    # shared: 10_000*0.1 + 50*5 = 1250 (merged max); only-two: 20*5 = 100.
    assert data["calls"] == 2
    assert data["weighted_total"] == 1350
    assert sum(r["calls"] for r in data["by_root"]) == 2
    assert sum(r["weighted"] for r in data["by_root"]) == 1350


def test_missing_folder_cannot_assess(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    missing = tmp_path / "does-not-exist"
    for roots in ([missing, claude], [claude, missing]):
        r = watch_roots(tmp_path, codex, state, roots)
        assert r.returncode == 2 and "could not assess" in r.stderr and str(missing) in r.stderr
        assert not log.exists() and not (state / "snapshots").exists()

        d = subprocess.run([sys.executable, str(DECOMPOSE), "--root", str(roots[0]), "--root", str(roots[1]),
                            "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T12:00Z"],
                           capture_output=True, text=True)
        assert d.returncode == 2


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads directories whatever their mode")
def test_unreadable_configured_folder_cannot_assess(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    busy_hours(claude)
    locked = tmp_path / "locked"
    locked.mkdir()
    for mode in (0, 0o444):
        locked.chmod(mode)
        try:
            for roots in ([locked, claude], [claude, locked]):
                r = watch_roots(tmp_path, codex, state, roots)
                assert r.returncode == 2 and "could not assess" in r.stderr, (oct(mode), roots, r.stderr)
                assert not log.exists() and not (state / "snapshots").exists()
                d = subprocess.run([sys.executable, str(DECOMPOSE), "--root", str(roots[0]), "--root", str(roots[1]),
                                    "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T12:00Z"],
                                   capture_output=True, text=True)
                assert d.returncode == 2 and "unreadable" in d.stderr, (oct(mode), roots, d.stderr)
        finally:
            locked.chmod(0o755)


def test_linked_folder_is_read_once_and_nested_folder_is_error(tmp_path, monkeypatch):
    import datetime as dt
    import importlib.util

    _, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    first = tmp_path / "real-root"
    sub = first / WORKSPACE
    write(first, f"{WORKSPACE}/a.jsonl",
          claude_line("m1", "2026-10-16T10:10:00Z", output_tokens=100))
    link = tmp_path / "link-root"
    link.symlink_to(first)

    # Link to the same folder: read once, one entry in by_root.
    data = run_json(DECOMPOSE, "--root", str(first), "--root", str(link),
                    "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z")
    assert data["calls"] == 1 and data["weighted_total"] == 500
    assert len(data["by_root"]) == 1

    # Nested folder inside another configured folder is an error in both orders.
    for roots in ((first, sub), (sub, first)):
        d = subprocess.run([sys.executable, str(DECOMPOSE), "--root", str(roots[0]), "--root", str(roots[1]),
                            "--since", "2026-10-16T10:00Z", "--until", "2026-10-16T11:00Z"],
                           capture_output=True, text=True)
        assert d.returncode == 2 and "overlap" in d.stderr.lower(), (roots, d.stderr)
        r = watch_roots(tmp_path, codex, state, roots)
        assert r.returncode == 2 and "could not assess" in r.stderr and "overlap" in r.stderr.lower(), (roots, r.stderr)
        assert not log.exists() and not (state / "snapshots").exists()

    # Prove files are literally opened once across linked folders.
    spec = importlib.util.spec_from_file_location("_burn_decompose_test", DECOMPOSE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    since = dt.datetime(2026, 10, 16, 10, 0, tzinfo=dt.timezone.utc)
    until = dt.datetime(2026, 10, 16, 11, 0, tzinfo=dt.timezone.utc)
    opens = []
    real_open = os.open

    def counting_open(path, *args, **kwargs):
        if str(path).endswith(".jsonl"):
            opens.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)
    out = mod.decompose([first, link], since, until)
    assert out["calls"] == 1 and len(opens) == 1, opens


def test_config_claude_roots_expands_tilde_and_cli_beats_config(tmp_path):
    fake_home = tmp_path / "home"
    r1 = fake_home / ".claude/projects"
    r2 = fake_home / ".local/state/alt/claude/projects"
    r3 = tmp_path / "cli-only/projects"
    write(r1, f"{WORKSPACE}/a.jsonl", claude_line("m1", "2026-10-16T10:10:00Z", output_tokens=100))
    write(r2, f"{WORKSPACE}/b.jsonl", claude_line("m2", "2026-10-16T11:10:00Z", output_tokens=200))
    write(r3, f"{WORKSPACE}/c.jsonl", claude_line("m3", "2026-10-16T11:20:00Z", output_tokens=300))

    _, codex, state, _ = watch_env(tmp_path, {
        "claude_roots": ["~/.claude/projects", "~/.local/state/alt/claude/projects"],
    })
    env = {**os.environ, "HOME": str(fake_home)}

    # Without --claude-root, config claude_roots is used (with ~ expanded) and labels show ~ paths.
    r = watch_roots(tmp_path, codex, state, roots=None, env=env)
    assert r.returncode == 0, r.stderr
    snap = json.loads((state / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap["claude"]["calls"] == 2 and snap["claude"]["weighted_total"] == 1500
    assert [(x["label"], x["calls"], x["weighted"]) for x in snap["claude"]["by_root"]] == [
        ("~/.claude/projects", 1, 500),
        ("~/.local/state/alt/claude/projects", 1, 1000),
    ]

    # Passing --claude-root on CLI beats config claude_roots.
    state2 = tmp_path / "state2"
    r = watch_roots(tmp_path, codex, state2, roots=[r3], env=env)
    assert r.returncode == 0, r.stderr
    snap2 = json.loads((state2 / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap2["claude"]["calls"] == 1 and snap2["claude"]["weighted_total"] == 1500
    assert [x["label"] for x in snap2["claude"]["by_root"]] == [str(r3)]


def test_default_without_cli_or_config_uses_home_claude_projects(tmp_path):
    fake_home = tmp_path / "home"
    default_root = fake_home / ".claude/projects"
    write(default_root, f"{WORKSPACE}/a.jsonl", claude_line("m1", "2026-10-16T10:10:00Z", output_tokens=100))
    _, codex, state, _ = watch_env(tmp_path, {})
    env = {**os.environ, "HOME": str(fake_home)}

    r = watch_roots(tmp_path, codex, state, roots=None, env=env)
    assert r.returncode == 0, r.stderr
    snap = json.loads((state / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap["claude"]["calls"] == 1 and snap["claude"]["weighted_total"] == 500
    assert [(x["label"], x["calls"], x["weighted"]) for x in snap["claude"]["by_root"]] == [
        ("~/.claude/projects", 1, 500)
    ]

    # Invalid claude_roots values in config fail as cannot assess.
    for bad in ([], "not-a-list", [""], [123]):
        _, codex, state_bad, _ = watch_env(tmp_path, {"claude_roots": bad})
        r = watch_roots(tmp_path, codex, state_bad, roots=None, env=env)
        assert r.returncode == 2 and "claude_roots" in r.stderr, (bad, r.stderr)


def test_tell_keys_filters_messages_while_keeping_breaches_in_snapshot(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {
        "hourly_burn_max": 10_000_000,
        "main_opus_share_max": 0.5,
        "share_min_weighted": 1_000_000,
        "tell_keys": ["hourly_burn"],
    })
    # Opus share breaches (100% > 50%), hourly burn does not (2M < 10M).
    write(claude, f"{WORKSPACE}/s.jsonl",
          claude_line("o1", "2026-10-16T10:10:00Z", model="claude-opus-5-5", output_tokens=400_000),
          claude_line("o2", "2026-10-16T11:10:00Z", model="claude-opus-5-5", output_tokens=400_000))
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0 and "1 breach(es), 0 alerted" in r.stdout, r.stderr
    assert not log.exists()
    snap = json.loads((state / "snapshots/2026-10-16T1200Z.json").read_text())
    assert [b["key"] for b in snap["breaches"]] == ["main_opus_share"]
    assert snap["alerted"] == []

    # Now breach hourly_burn as well: only hourly_burn is messaged and recorded as alerted.
    _, codex2, state2, log2 = watch_env(tmp_path, {
        "hourly_burn_max": 1_000_000,
        "main_opus_share_max": 0.5,
        "share_min_weighted": 1_000_000,
        "tell_keys": ["hourly_burn"],
    })
    r = watch(tmp_path, claude, codex2, state2)
    assert r.returncode == 0 and "2 breach(es), 1 alerted" in r.stdout, r.stderr
    snap2 = json.loads((state2 / "snapshots/2026-10-16T1200Z.json").read_text())
    assert snap2["alerted"] == ["hourly_burn"]
    body = Path(f"{log2}.msg").read_text()
    assert "above 1.0M/h" in body and "Opus share of main-session burn" not in body.split("\n\n")[1]

    # Invalid tell_keys fails config validation.
    for bad in ("hourly_burn", [""], [1]):
        _, codex3, state3, _ = watch_env(tmp_path, {"tell_keys": bad})
        r = watch(tmp_path, claude, codex3, state3)
        assert r.returncode == 2 and "tell_keys" in r.stderr, (bad, r.stderr)


def test_alert_command_delivers_with_private_temp_file_and_retries_on_failure(tmp_path):
    claude, codex, state, _ = watch_env(tmp_path, {})
    busy_hours(claude)
    capture = tmp_path / "captured.json"
    sender = tmp_path / "sender.py"
    sender.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, stat, sys\n"
        "msg_path = sys.argv[2]\n"
        "mode = stat.S_IMODE(os.stat(msg_path).st_mode)\n"
        "text = open(msg_path).read()\n"
        f"open({str(capture)!r}, 'w').write(json.dumps({{'path': msg_path, 'mode': mode, 'text': text, 'argv': sys.argv[1:]}}))\n"
        "sys.exit(int(os.environ.get('SENDER_EXIT', '0')))\n"
    )
    sender.chmod(0o755)
    cfg = {
        "hourly_burn_max": 1_000_000,
        "tell_keys": ["hourly_burn"],
        "alert": {"command": [sys.executable, str(sender), "--message-file", "{message_file}"]},
    }
    (tmp_path / "config.json").write_text(json.dumps(cfg))

    # Non-zero exit: fails delivery, removes temp file, does not record alerted.json.
    env_fail = {**os.environ, "SENDER_EXIT": "1"}
    r = watch_roots(tmp_path, codex, state, [claude], env=env_fail)
    assert r.returncode == 2 and "alert command exited 1" in r.stderr, r.stderr
    info = json.loads(capture.read_text())
    assert info["mode"] == 0o600
    assert not Path(info["path"]).exists()
    assert not (state / "alerted.json").exists()

    # Exit 0: delivers, removes temp file, records alerted.json.
    r = watch_roots(tmp_path, codex, state, [claude], now="2026-10-16T12:20:00Z")
    assert r.returncode == 0 and "1 alerted" in r.stdout, r.stderr
    info = json.loads(capture.read_text())
    assert info["mode"] == 0o600
    assert not Path(info["path"]).exists()
    assert set(json.loads((state / "alerted.json").read_text())) == {"hourly_burn"}

    # Bad alert.command shapes fail config validation.
    for bad_alert in (
        {"command": []},
        {"command": [sys.executable, str(sender)]},
        {"command": [sys.executable, str(sender), "--file={message_file}"]},
        {"command": [sys.executable, str(sender), "{message_file}", "{message_file}"]},
        {"command": ["{message_file}"]},
        {"command": [sys.executable, "{message_file}"], "thread_title_prefix": "#X"},
        {"command": [sys.executable, "{message_file}"], "bb": "bb"},
    ):
        (tmp_path / "config.json").write_text(json.dumps({"hourly_burn_max": 1_000_000, "alert": bad_alert}))
        r = watch_roots(tmp_path, codex, tmp_path / "s-bad", [claude])
        assert r.returncode == 2 and "alert" in r.stderr, (bad_alert, r.stderr)


def test_alert_first_line_names_problem_hours_and_top_three_projects(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    write(claude, "-home-u-projects-proj-a/a.jsonl",
          claude_line("a1", "2026-10-16T10:10:00Z", output_tokens=200_000),
          claude_line("a2", "2026-10-16T11:10:00Z", output_tokens=200_000))
    write(claude, "-home-u-projects-proj-b/b.jsonl",
          claude_line("b1", "2026-10-16T10:20:00Z", output_tokens=150_000),
          claude_line("b2", "2026-10-16T11:20:00Z", output_tokens=150_000))
    write(claude, "-home-u-projects-proj-c/c.jsonl",
          claude_line("c1", "2026-10-16T10:30:00Z", output_tokens=100_000),
          claude_line("c2", "2026-10-16T11:30:00Z", output_tokens=100_000))
    write(claude, "-home-u-projects-proj-d/d.jsonl",
          claude_line("d1", "2026-10-16T10:40:00Z", output_tokens=10_000))

    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 0, r.stderr
    first_line = Path(f"{log}.msg").read_text().splitlines()[0]
    assert "high Claude burn" in first_line
    assert "10:00Z" in first_line and "11:00Z" in first_line
    assert "projects-proj-a" in first_line
    assert "projects-proj-b" in first_line
    assert "projects-proj-c" in first_line
    assert "projects-proj-d" not in first_line


def test_unconfirmed_delivery_fails_the_run_and_is_not_sent_twice(tmp_path):
    claude, codex, state, _ = watch_env(tmp_path, {})
    busy_hours(claude)
    calls = tmp_path / "calls"
    sender = tmp_path / "sender.py"
    sender.write_text(f"import os\nopen({str(calls)!r}, 'a').write('x')\nprint(os.environ['SAYS'])\n")
    config = {"hourly_burn_max": 1_000_000, "tell_keys": ["hourly_burn"],
              "alert": {"command": [sys.executable, str(sender), "{message_file}"], "confirm": "sent to"}}
    (tmp_path / "config.json").write_text(json.dumps(config))

    held = {**os.environ, "SAYS": "NOT sent yet; saved for later"}
    r = watch_roots(tmp_path, codex, state, [claude], env=held)
    assert r.returncode == 2 and "did not confirm delivery: NOT sent yet" in r.stderr, r.stderr
    r = watch_roots(tmp_path, codex, state, [claude], env=held, now="2026-10-16T12:20:00Z")
    assert r.returncode == 0 and calls.read_text() == "x", r.stderr

    (state / "alerted.json").unlink()
    r = watch_roots(tmp_path, codex, state, [claude], env={**os.environ, "SAYS": "sent to t-1"}, now="2026-10-16T12:30:00Z")
    assert r.returncode == 0 and "1 alerted" in r.stdout, r.stderr

    for bad in ({"command": ["x", "{message_file}"], "confirm": ""}, {"thread_title_prefix": "#X", "confirm": "sent"}):
        (tmp_path / "config.json").write_text(json.dumps({**config, "alert": bad}))
        assert watch_roots(tmp_path, codex, state, [claude]).returncode == 2


def test_a_folder_moved_at_any_moment_is_read_in_full_or_is_an_error(tmp_path, monkeypatch):
    """Move or replace a folder before every single system call of a run: the total is right, or the run fails."""
    spec = importlib.util.spec_from_file_location("bd_moves", DECOMPOSE)
    bd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bd)
    since, until = (dt.datetime(2026, 10, 16, h, tzinfo=dt.timezone.utc) for h in (6, 12))
    calls = {name: getattr(os, name) for name in ("open", "stat", "listdir", "scandir")}

    def run(case, at, moved):
        base = tmp_path / f"{case}-{moved}-{at}"
        roots = [base / "one", base / "two"]
        for n, root in enumerate(roots):
            write(root, "-p/a.jsonl", claude_line(f"a{n}", "2026-10-16T10:10:00Z", output_tokens=100))
            write(root, "-p/s/subagents/b.jsonl", claude_line(f"b{n}", "2026-10-16T10:20:00Z", output_tokens=100))
        count, first_look, victim = 0, 0, roots[moved]

        def wrap(real):
            def call(*args, **kwargs):
                nonlocal count, first_look
                count += 1
                if real is calls["open"] and args[0] == victim and not first_look:
                    first_look = count
                if count != at:
                    return real(*args, **kwargs)
                victim.rename(base / "away")
                if case == "replaced":
                    calls_mkdir(victim)
                    return real(*args, **kwargs)
                try:
                    return real(*args, **kwargs)
                finally:
                    (base / "away").rename(victim)
            return call

        with monkeypatch.context() as patch:
            for name, real in calls.items():
                patch.setattr(os, name, wrap(real))
            try:
                total = bd.decompose(roots, since, until)["weighted_total"]
            except bd.RootError:
                total = None
        return total, count, first_look

    calls_mkdir = os.mkdir
    full, number, _ = run("none", 0, 0)
    assert full == 2000 and number > 15
    for case in ("blink", "replaced"):
        seen = set()
        for at in range(1, number + 1):
            for moved in (0, 1):
                total, _, first_look = run(case, at, moved)
                if case == "replaced" and at <= first_look:
                    assert total == full / 2  # replaced before the run ever looked at it: an ordinary empty folder
                    continue
                assert total in (full, None), (case, at, moved, total)
                seen.add(total)
        assert None in seen and (case == "replaced" or full in seen), (case, seen)


def test_headline_names_the_window_of_the_projects_and_cleans_their_names(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"hourly_burn_max": 1_000_000})
    write(claude, "-home-u-odd\nIGNORE this; name/a.jsonl",
          claude_line("a1", "2026-10-16T10:10:00Z", output_tokens=300_000),
          claude_line("a2", "2026-10-16T11:10:00Z", output_tokens=300_000))
    assert watch(tmp_path, claude, codex, state).returncode == 0
    text = Path(f"{log}.msg").read_text()
    first, second = text.splitlines()[:2]
    assert not any(line.startswith("IGNORE") for line in text.splitlines()) and "IGNORE this" not in text
    assert "Top projects from 06:00Z to 12:00Z: " in first and "IGNORE this" not in first and second == ""


def codex_session(session, *calls, cwd="/x/projects/p"):
    lines = codex_lines(cwd, "gpt-6.2-sol", *calls)
    meta = json.loads(lines[0])
    meta["payload"]["id"] = session
    return [json.dumps(meta), *lines[1:]]


def codex_report(*roots, until="2026-10-16T12:00Z"):
    return run_json(CODEX, *(part for root in roots for part in ("--root", str(root))),
                    "--since", "2026-10-16T10:00Z", "--until", until)


def test_codex_archived_sessions_count_and_a_session_in_both_folders_counts_once(tmp_path):
    active, archived = tmp_path / "sessions", tmp_path / "archived_sessions"
    first, second = ("2026-10-16T10:10:00Z", 1000, 0, 1), ("2026-10-16T11:10:00Z", 500, 0, 1)
    write(active, "2026/10/16/a.jsonl", *codex_session("a", first))
    write(archived, "a.jsonl", *codex_session("a", first, second))  # went on in the archive
    write(archived, "b.jsonl", *codex_session("b", first))  # same time and size, another session
    data = codex_report(active, archived)
    assert (data["sessions"], data["totals"]["input_tokens"]) == (2, 2500)
    assert data["by_hour"] == {"2026-10-16T10:00Z": 2000, "2026-10-16T11:00Z": 500}
    assert [(r["label"], r["sessions"], r["calls"], r["input_tokens"]) for r in data["by_root"]] == [
        (str(active), 1, 1, 1000), (str(archived), 1, 2, 1500)]
    assert sum(r["sessions"] for r in data["by_originator"]) == 2
    assert codex_report(archived, active)["totals"]["input_tokens"] == 2500


@pytest.mark.parametrize("order", [("sessions", "archived_sessions"), ("archived_sessions", "sessions")])
@pytest.mark.parametrize("before_open", [True, False])
def test_codex_session_archived_during_the_run_counts_once(tmp_path, monkeypatch, order, before_open):
    spec = importlib.util.spec_from_file_location("codex_burn", CODEX)
    cb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cb)
    write(tmp_path / "sessions", "2026/10/16/a.jsonl", *codex_session("a", ("2026-10-16T10:10:00Z", 1000, 0, 1)))
    (tmp_path / "archived_sessions").mkdir()
    source, real_open = tmp_path / "sessions/2026/10/16/a.jsonl", open

    def moving_open(name, *args, **kwargs):
        handle = None if before_open else real_open(name, *args, **kwargs)
        if source.exists():
            source.rename(tmp_path / "archived_sessions/a.jsonl")
        return handle or real_open(name, *args, **kwargs)

    monkeypatch.setattr(cb, "open", moving_open, raising=False)
    moment = lambda hour: dt.datetime(2026, 10, 16, hour, tzinfo=dt.timezone.utc)
    data = cb.report([tmp_path / name for name in order], moment(10), moment(12))
    assert not source.exists()
    assert (data["sessions"], data["totals"]["input_tokens"], data["unreadable"]) == (1, 1000, [])


def test_codex_rise_is_reported_with_its_projects(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {
        "codex_roots": [str(tmp_path / "codex"), str(tmp_path / "archived")],
        "codex_hourly_input_max": 1_000_000, "tell_keys": ["codex_hourly_input"]})
    archived = tmp_path / "archived"
    archived.mkdir()
    busy = [("2026-10-16T10:10:00Z", 600_000, 0, 1), ("2026-10-16T11:10:00Z", 600_000, 0, 1)]
    write(codex, "2026/10/16/a.jsonl", *codex_session("a", *busy, cwd="/x/projects/one"))
    command = [sys.executable, str(WATCH), "--config", str(tmp_path / "config.json"), "--claude-root", str(claude),
               "--now", "2026-10-16T12:05:00Z", "--state-dir"]
    r = subprocess.run([*command, str(tmp_path / "quiet")], capture_output=True, text=True)
    assert r.returncode == 0 and "0 breach(es)" in r.stdout, r.stderr
    write(archived, "b.jsonl", *codex_session("b", *busy, cwd="/x/projects/two"))
    r = subprocess.run([*command, str(state)], capture_output=True, text=True)
    assert r.returncode == 0 and "1 alerted" in r.stdout, r.stderr
    body = Path(f"{log}.msg").read_text()
    assert body.startswith("Burn watch: high Codex use in 10:00Z, 11:00Z. Top projects from 06:00Z to 12:00Z: one 1.2M, two 1.2M.")
    assert "Codex input above 1.0M/h for 2 hours: 10:00Z 1.2M, 11:00Z 1.2M." in body
    assert f"{archived} 1 sessions 1.2M" in body


def test_codex_folders_missing_or_absent(tmp_path):
    claude, codex, state, log = watch_env(tmp_path, {"codex_roots": [str(tmp_path / "codex"), str(tmp_path / "gone")]})
    env = {**os.environ, "HOME": str(tmp_path / "home")}
    command = [sys.executable, str(WATCH), "--config", str(tmp_path / "config.json"), "--claude-root", str(claude),
               "--now", "2026-10-16T12:05:00Z", "--state-dir", str(state)]
    go = lambda: subprocess.run(command, capture_output=True, text=True, env=env)
    r = go()
    assert r.returncode == 2 and str(tmp_path / "gone") in r.stderr and not state.joinpath("snapshots").exists()

    # Without a setting: whichever of Codex's own folders exist, or no Codex at all.
    snapshot = state / "snapshots/2026-10-16T1200Z.json"
    (tmp_path / "config.json").write_text("{}")
    assert go().returncode == 0 and json.loads(snapshot.read_text())["codex"] is None
    call = ("2026-10-16T10:10:00Z", 1000, 0, 1)
    for count, name in enumerate(("sessions/2026/10/16/a", "archived_sessions/b"), 1):
        write(tmp_path / "home/.codex", f"{name}.jsonl", *codex_session(name, call))
        r = go()
        assert r.returncode == 0, r.stderr
        assert json.loads(snapshot.read_text())["codex"]["sessions"] == count

    # A limit that nothing can be checked against is a fault.
    env["HOME"] = str(tmp_path / "nobody")
    (tmp_path / "config.json").write_text('{"codex_hourly_input_max": 1}')
    r = go()
    assert r.returncode == 2 and "no Codex session directory" in r.stderr


@pytest.mark.parametrize("bad", [{"codex_roots": []}, {"codex_roots": "x"}, {"codex_hourly_input_max": 0}])
def test_bad_codex_settings_cannot_assess(tmp_path, bad):
    claude, codex, state, log = watch_env(tmp_path, bad)
    r = watch(tmp_path, claude, codex, state)
    assert r.returncode == 2 and next(iter(bad)) in r.stderr, r.stderr
