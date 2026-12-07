"""Exercise the timing command without network or production writes."""

import json
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import sys


CLI = Path(__file__).resolve().parents[2] / "scripts/orchestration-timing.py"


def test_report_counts_all_closed_beads_and_keeps_overlaps_unknown(tmp_path):
    def stamp(second):
        return f"2026-12-07T00:00:{second:02}Z"

    closed = tmp_path / "closed.json"
    closed.write_text(json.dumps([
        {"id": bead, "created_at": stamp(0), "closed_at": stamp(10)}
        for bead in ("mk-full", "mk-overlap", "mk-empty")
    ]))
    events = tmp_path / "events.jsonl"
    observations = [
        {"kind": "interval", "bead": bead, "stage": stage,
         "started_at": stamp(start), "ended_at": stamp(end)}
        for bead, stage, start, end in [
            ("mk-full", "build", 0, 6),
            ("mk-full", "build", 1, 3),
            ("mk-full", "review", 6, 10),
            ("mk-overlap", "build", 0, 7),
            ("mk-overlap", "review", 5, 10),
        ]
    ]
    events.write_text("".join(json.dumps(row) + "\n" for row in observations))
    run = subprocess.run([
        sys.executable, str(CLI), "--events", str(events), "report",
        "--closed", str(closed), "--start", stamp(0), "--end", stamp(20),
    ], capture_output=True, text=True)
    assert run.returncode == 1, run.stderr
    report = json.loads(run.stdout)
    assert report["closed_count"] == 3
    assert report["complete_count"] == 1
    beads = report["beads"]
    assert beads["mk-full"]["seconds"] == {
        "build": 6, "review": 4, "seat_or_quota_wait": 0, "mk_wait": 0,
    }
    assert beads["mk-overlap"]["unknown_seconds"] == 2
    assert beads["mk-overlap"]["seconds"]["mk_wait"] is None
    assert beads["mk-empty"]["unknown_seconds"] == 10


def test_card_wait_uses_actual_pick_and_preserves_other_generations(tmp_path):
    db = tmp_path / "citadel.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE cards(task_id, card_key);
            CREATE TABLE decisions(id, task_id, generation, filed_at);
            CREATE TABLE picks(decision_id, pick_id, picked_at, "by");
            INSERT INTO cards VALUES ('task', 'OPS-1');
            INSERT INTO decisions VALUES
              ('first', 'task', 1, '2026-12-07T00:00:00Z'),
              ('second', 'task', 2, '2026-12-07T00:00:01Z'),
              ('third', 'task', 3, '2026-12-07T00:00:02Z'),
              ('fourth', 'task', 4, '2026-12-07T00:00:02Z');
            INSERT INTO picks VALUES
              ('first', 'pick', '2026-12-07T00:00:04Z', 'mk'),
              ('second', 'other-generation-pick', '2026-12-07T00:00:03Z', 'mk'),
              ('third', 'other-operator-pick', '2026-12-07T00:00:03Z', 'other');
        """)
    events = tmp_path / "events.jsonl"
    closed = tmp_path / "closed.json"
    start = "2026-12-07T00:00:00Z"
    end = "2026-12-08T00:00:00Z"
    closed.write_text(json.dumps([
        {"id": "mk-linked", "created_at": start, "closed_at": "2026-12-07T00:00:04Z"},
    ]))
    command = [sys.executable, str(CLI), "--events", str(events)]
    subprocess.run([*command, "link-card", "mk-linked", "first"], check=True)
    subprocess.run([*command, "link-card", "mk-linked", "third"], check=True)
    run = subprocess.run([
        *command, "report", "--home-db", str(db), "--closed", str(closed),
        "--start", start, "--end", end,
    ], check=True, capture_output=True, text=True)
    result = json.loads(run.stdout)
    assert result["beads"]["mk-linked"]["seconds"]["mk_wait"] == 4
    assert [row["decision"] for row in result["beads"]["mk-linked"]["intervals"]] == ["first"]
    assert {card["generation"]: card["picked_at"] for card in result["cards"]} == {
        1: "2026-12-07T00:00:04Z", 2: "2026-12-07T00:00:03Z",
        3: "2026-12-07T00:00:03Z", 4: None,
    }
    subprocess.run([*command, "link-card", "mk-different", "first"], check=True)
    run = run_report(tmp_path, "--home-db", db)
    assert run.returncode == 1
    assert json.loads(run.stdout)["beads"]["mk-linked"]["seconds"]["mk_wait"] is None


def run_report(tmp_path, *options):
    return subprocess.run([
        sys.executable, str(CLI), "--events", str(tmp_path / "events.jsonl"), "report",
        "--closed", str(tmp_path / "closed.json"), "--start", "2026-12-07T00:00:00Z",
        "--end", "2026-12-08T00:00:00Z", *map(str, options),
    ], capture_output=True, text=True)


def dispatch_file(tmp_path, contents):
    path = tmp_path / "dispatch.jsonl"
    path.write_bytes(contents)
    path.with_suffix(".jsonl.lock").touch()
    return path


def test_non_object_rows_are_unreadable_in_all_sources(tmp_path):
    closed = tmp_path / "closed.json"
    closed.write_text("[null]")
    dispatch = dispatch_file(tmp_path, b"[]\n")
    reviews = tmp_path / "reviews"
    (reviews / "org__repo").mkdir(parents=True)
    review = reviews / "org__repo" / "1-review.json"
    review.write_text('"unexpected"')

    result = run_report(tmp_path, "--dispatch", dispatch, "--reviews", reviews)
    assert result.returncode == 2, result.stderr
    report = json.loads(result.stdout)
    assert not report["passes_90_percent"]
    assert f"{dispatch}:1" in report["unreadable_receipts"]
    assert str(review) in report["unreadable_receipts"]
    assert report["unreadable_closed_rows"] == [f"{closed}:1"]


def test_acknowledgment_matches_exact_bad_dispatch_line(tmp_path):
    (tmp_path / "closed.json").write_text("[]")
    broken = b'{"broken"\n'
    dispatch = dispatch_file(tmp_path, broken + b'\xff\n')
    token = f"{dispatch}:1:{sha256(broken).hexdigest()}"
    second = f"{dispatch}:2:{sha256(bytes([255, 10])).hexdigest()}"

    result = run_report(tmp_path, "--dispatch", dispatch)
    assert result.returncode == 2
    assert json.loads(result.stdout)["unreadable_receipts"] == [token, second]

    result = run_report(tmp_path, "--dispatch", dispatch, "--acknowledge-unreadable", token)
    assert result.returncode == 2
    assert json.loads(result.stdout)["unreadable_receipts"] == [second]

    result = run_report(tmp_path, "--dispatch", dispatch, "--acknowledge-unreadable", token,
                        "--acknowledge-unreadable", second)
    assert result.returncode == 1  # Empty cohort, with both corrupt lines accounted for.
    report = json.loads(result.stdout)
    assert report["acknowledged_unreadable_receipts"] == [token, second]
    assert report["unreadable_receipts"] == []

    result = run_report(tmp_path, "--dispatch", dispatch, "--acknowledge-unreadable",
                        token[:-64] + "0" * 64, "--acknowledge-unreadable", second)
    assert result.returncode == 2
    assert json.loads(result.stdout)["acknowledged_unreadable_receipts"] == [second]
    assert dispatch.read_bytes() == broken + b"\xff\n"


def test_review_link_and_pr_timing_use_exact_head_and_unambiguous_attempt(tmp_path):
    start, end = "2026-12-07T00:00:00Z", "2026-12-07T00:00:10Z"
    head = "a" * 40
    repo = "org/repo"
    pr = f"{repo}#1"
    (tmp_path / "closed.json").write_text(json.dumps([
        {"id": "mk-one", "created_at": start, "closed_at": end},
    ]))
    (tmp_path / "events.jsonl").write_text(json.dumps({
        "kind": "pr", "pr": pr, "head": head, "created_at": start, "merged_at": end,
        "observed_at": end, "merged_by": None, "user_visible": False,
    }) + "\n")
    dispatch = dispatch_file(tmp_path, (json.dumps({
        "kind": "dispatch-run-receipt", "role": "cross-lab-review", "verdict_class": "PASS",
        "started_at": start, "ended_at": end, "attempt_id": "one", "head_sha": head,
        "bead_id": "mk-one",
    }) + "\n").encode())
    reviews = tmp_path / "reviews"
    receipt_dir = reviews / "org__repo"
    receipt_dir.mkdir(parents=True)
    receipt = {"kind": "cross-lab-review-receipt", "attempt_id": "one",
               "repo": repo, "pr": 1, "head_sha": head}
    (receipt_dir / "matching.json").write_text(json.dumps(receipt))

    def check_link(expected):
        result = run_report(tmp_path, "--dispatch", dispatch, "--reviews", reviews)
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        entry = report["prs"][pr]
        assert entry["timing"]["seconds"]["review"] == expected
        assert report["beads"]["mk-one"]["seconds"]["review"] == 10
        assert report["merged_prs_missing_actor"] == 1
        assert report["merged_prs_missing_visibility"] == 0
        assert entry["user_visible"] is False

    check_link(10)
    (receipt_dir / "ambiguous.json").write_text(json.dumps(dict(receipt, pr=2)))
    check_link(None)
    (receipt_dir / "ambiguous.json").unlink()
    (receipt_dir / "matching.json").write_text(json.dumps(dict(receipt, head_sha="b" * 40)))
    check_link(None)


def test_end_does_not_create_ledger_and_is_idempotent(tmp_path):
    ledger = tmp_path / "missing" / "events.jsonl"
    command = [sys.executable, str(CLI), "--events", str(ledger)]

    result = subprocess.run([*command, "end", "unknown"], capture_output=True, text=True)
    assert result.returncode == 2
    assert not ledger.parent.exists()

    interval = subprocess.check_output([*command, "begin", "mk-one", "build"], text=True).strip()
    subprocess.run([*command, "end", interval], check=True)
    recorded = ledger.read_bytes()
    subprocess.run([*command, "end", interval], check=True)
    assert ledger.read_bytes() == recorded
    result = subprocess.run([*command, "end", "unknown"], capture_output=True, text=True)
    assert result.returncode == 2
    assert ledger.read_bytes() == recorded


def test_coverage_accepts_nine_of_ten_and_excludes_end_boundary(tmp_path):
    start = "2026-12-07T00:00:00Z"
    closed = "2026-12-07T00:00:10Z"
    rows = [{"id": f"mk-{i}", "created_at": start, "closed_at": closed} for i in range(10)]
    rows.append({"id": "mk-outside", "created_at": start, "closed_at": "2026-12-08T00:00:00Z"})
    (tmp_path / "closed.json").write_text(json.dumps(rows))
    (tmp_path / "events.jsonl").write_text("".join(json.dumps({
        "kind": "interval", "bead": row["id"], "stage": "build",
        "started_at": start, "ended_at": closed,
    }) + "\n" for row in rows[:9]))

    result = run_report(tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert (report["closed_count"], report["complete_count"], report["coverage"]) == (10, 9, 0.9)
    assert "mk-outside" not in report["beads"]


def test_observe_pr_rejects_head_mismatch_without_writing(tmp_path, monkeypatch):
    head = "a" * 40
    payload = {"headRefOid": head, "createdAt": "2026-12-07T00:00:00Z",
               "mergedAt": None, "mergedBy": None}
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\nprintf '%s\\n' '" + json.dumps(payload) + "'\n")
    gh.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    ledger = tmp_path / "events.jsonl"
    command = [sys.executable, str(CLI), "--events", str(ledger), "observe-pr",
               "org/repo#1", "--user-visible", "yes", "--head"]

    result = subprocess.run([*command, "b" * 40], capture_output=True, text=True)
    assert result.returncode == 2
    assert not ledger.exists()
    subprocess.run([*command, head], check=True)
    row = json.loads(ledger.read_text())
    assert row["head"] == head
    assert row["user_visible"] is True
