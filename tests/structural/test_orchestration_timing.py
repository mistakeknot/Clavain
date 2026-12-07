"""Exercise the timing command without network or production writes."""

import json
from pathlib import Path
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
    import sqlite3

    db = tmp_path / "citadel.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE cards(task_id, card_key);
            CREATE TABLE decisions(id, task_id, generation, filed_at);
            CREATE TABLE picks(decision_id, pick_id, picked_at, "by");
            INSERT INTO cards VALUES ('task', 'OPS-1');
            INSERT INTO decisions VALUES
              ('first', 'task', 1, '2026-12-07T00:00:00Z'),
              ('second', 'task', 2, '2026-12-07T00:00:06Z');
            INSERT INTO picks VALUES ('first', 'pick', '2026-12-07T00:00:04Z', 'mk');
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
    run = subprocess.run([
        *command, "report", "--home-db", str(db), "--closed", str(closed),
        "--start", start, "--end", end,
    ], check=True, capture_output=True, text=True)
    result = json.loads(run.stdout)
    assert result["beads"]["mk-linked"]["seconds"]["mk_wait"] == 4
    assert {card["generation"]: card["picked_at"] for card in result["cards"]} == {
        1: "2026-12-07T00:00:04Z", 2: None,
    }
