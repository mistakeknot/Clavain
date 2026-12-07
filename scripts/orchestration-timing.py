#!/usr/bin/env python3
"""Record observed work boundaries and report orchestration timing as JSON."""

import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import uuid


STAGES = ("build", "review", "seat_or_quota_wait", "mk_wait")
REVIEW_ROLES = {"cross-lab-review", "plan-review", "validation"}


def time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp requires a timezone")
    return parsed


def now():
    return datetime.now(timezone.utc).isoformat()


def read_rows(path):
    with path.open() as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        return [json.loads(line) for line in stream if line.strip()]


@contextmanager
def event_writer(path, *, create=True):
    flags = os.O_RDWR | os.O_APPEND
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags |= os.O_CREAT
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield stream


def append(path, row):
    with event_writer(path) as stream:
        print(json.dumps(row), file=stream, flush=True)


def end_interval(path, ident):
    with event_writer(path, create=False) as stream:
        stream.seek(0)
        rows = [json.loads(line) for line in stream if line.strip()]
        if not any(row["kind"] == "begin" and row["id"] == ident for row in rows):
            raise ValueError("unknown interval ID")
        if not any(row["kind"] == "end" and row["id"] == ident for row in rows):
            print(json.dumps({"kind": "end", "id": ident, "ended_at": now()}),
                  file=stream, flush=True)


def pr_ref(value):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+#[1-9][0-9]*", value, re.ASCII):
        raise argparse.ArgumentTypeError("expected OWNER/REPO#NUMBER")
    return value.lower()


def github(pr):
    repo, number = pr.split("#")
    result = subprocess.run(
        ["gh", "pr", "view", number, "--repo", repo, "--json",
         "headRefOid,createdAt,mergedAt,mergedBy"],
        check=True, capture_output=True, text=True, timeout=30,
    )
    data = json.loads(result.stdout)
    return {"pr": pr, "head": data["headRefOid"], "created_at": data["createdAt"],
            "merged_at": data["mergedAt"], "merged_by": data["mergedBy"]}


def card_rows(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [dict(zip(("decision", "card", "generation", "filed_at",
                          "pick_id", "picked_at", "picked_by"), row)) for row in db.execute(
            """SELECT d.id, c.card_key, d.generation, d.filed_at,
                      p.pick_id, p.picked_at, p."by"
                 FROM decisions d LEFT JOIN cards c ON d.task_id = c.task_id
                 LEFT JOIN picks p ON p.decision_id = d.id
                WHERE c.card_key IS NOT NULL"""
        )]


def review_intervals(receipt_file, review_dir, unreadable, acknowledgments, acknowledged):
    prs = defaultdict(set)
    if review_dir:
        for path in sorted(review_dir.glob("*/*.json")):
            try:
                row = json.loads(path.read_text())
            except (UnicodeError, json.JSONDecodeError):
                row = None
            if not isinstance(row, dict):
                unreadable.append(str(path))
                continue
            if (row.get("kind") == "cross-lab-review-receipt" and row.get("attempt_id")
                    and row.get("repo") and row.get("pr") and row.get("head_sha")):
                prs[row["attempt_id"]].add((f'{row["repo"].lower()}#{row["pr"]}', row["head_sha"]))
    # Dispatch writes under a separate ledger lock. Take the same shared lock
    # before reading so a live append cannot produce a partial review record.
    with receipt_file.with_name(receipt_file.name + ".lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        with receipt_file.open("rb") as stream:
            rows = []
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                location = f"{receipt_file}:{number}"
                try:
                    row = json.loads(line.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError):
                    token = f"{location}:{sha256(line).hexdigest()}"
                    (acknowledged if token in acknowledgments else unreadable).append(token)
                    continue
                if not isinstance(row, dict):
                    unreadable.append(location)
                    continue
                rows.append((location, row))
    for location, row in rows:
        if (row.get("kind") != "dispatch-run-receipt" or row.get("role") not in REVIEW_ROLES
                or row.get("verdict_class") not in {"PASS", "PASS WITH NOTES", "FAIL", "BLOCK"}
                or not row.get("started_at") or not row.get("ended_at")):
            continue
        try:
            started, ended = time(row["started_at"]), time(row["ended_at"])
        except (TypeError, ValueError):
            unreadable.append(location)
            continue
        if ended < started:
            unreadable.append(location)
            continue
        interval = {key: row.get(key) for key in ("started_at", "ended_at", "attempt_id")}
        interval.update(stage="review", bead=row.get("bead_id"), source="dispatch")
        matches = prs[row.get("attempt_id")]
        if len(matches) == 1:
            pr, head = next(iter(matches))
            if head == row.get("head_sha"):
                interval.update(pr=pr, head=head)
        yield interval


def split_time(start, end, observations):
    boundaries = defaultdict(lambda: defaultdict(int))
    for row in observations:
        left = max(start, time(row["started_at"]))
        right = min(end, time(row["ended_at"]))
        if left < right:
            boundaries[left][row["stage"]] += 1
            boundaries[right][row["stage"]] -= 1
    totals = dict.fromkeys(STAGES, 0)
    active = dict.fromkeys(STAGES, 0)
    unknown = 0
    previous = start
    for point in sorted({*boundaries, end}):
        stages = [stage for stage, count in active.items() if count]
        seconds = (point - previous).total_seconds()
        if len(stages) == 1:
            totals[stages[0]] += seconds
        else:
            unknown += seconds
        for stage, change in boundaries[point].items():
            active[stage] += change
        previous = point
    return {"seconds": {stage: total if total or not unknown else None
                        for stage, total in totals.items()},
            "unknown_seconds": unknown, "complete": unknown == 0 and start < end,
            "intervals": observations}


def read_intervals(events):
    ends = defaultdict(list)
    for row in events:
        if row["kind"] == "end":
            ends[row["id"]].append(row["ended_at"])
    for row in events:
        if row["kind"] == "interval":
            yield row
        elif row["kind"] == "begin":
            finish = set(ends[row["id"]])
            if len(finish) == 1:
                ended = next(iter(finish))
                if time(ended) >= time(row["started_at"]):
                    yield dict(row, ended_at=ended)


def report(args):
    start, end = time(args.start), time(args.end)
    if end <= start:
        raise ValueError("report end must follow start")
    events = read_rows(args.events) if args.events.exists() else []
    unreadable = []
    acknowledged = []
    acknowledgments = set(args.acknowledge_unreadable)
    observations = list(read_intervals(events))
    if args.dispatch:
        observations.extend(review_intervals(args.dispatch, args.reviews, unreadable,
                                             acknowledgments, acknowledged))
    unmatched_acknowledgments = sorted(acknowledgments.difference(acknowledged))
    cards = card_rows(args.home_db) if args.home_db else []
    card_links = defaultdict(set)
    for row in events:
        if row["kind"] == "card":
            card_links[row["decision"]].add((row["bead"], row.get("pr")))
    for row in cards:
        links = card_links[row["decision"]]
        if (row["picked_by"] == args.operator and len(links) == 1
                and row["filed_at"] and row["picked_at"]):
            bead, pr = next(iter(links))
            observations.append({
                "bead": bead, "pr": pr, "stage": "mk_wait", "source": "card",
                "decision": row["decision"], "started_at": row["filed_at"],
                "ended_at": row["picked_at"],
            })

    by_bead, by_pr = defaultdict(list), defaultdict(list)
    for row in observations:
        by_bead[row.get("bead")].append(row)
        by_pr[row.get("pr")].append(row)
    beads = {}
    unreadable_closed = []
    closed_rows = json.loads(args.closed.read_text())
    if not isinstance(closed_rows, list):
        raise ValueError("closed export must be a JSON array")
    for number, row in enumerate(closed_rows, 1):
        location = f"{args.closed}:{number}"
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            unreadable_closed.append(location)
            continue
        try:
            closed = time(row.get("closed_at"))
        except (TypeError, ValueError):
            unreadable_closed.append(location)
            continue
        if start <= closed < end:
            try:
                created = time(row["created_at"]) if row.get("created_at") else None
            except (TypeError, ValueError):
                unreadable_closed.append(location)
                created = None
            if created and created <= closed:
                beads[row["id"]] = split_time(created, closed, by_bead[row["id"]])
            else:
                beads[row["id"]] = {"seconds": dict.fromkeys(STAGES), "unknown_seconds": None,
                                    "complete": False, "intervals": by_bead[row["id"]]}

    snapshots = {}
    declarations = defaultdict(set)
    for row in events:
        if row["kind"] == "pr":
            previous = snapshots.get(row["pr"])
            if not previous or time(previous["observed_at"]) <= time(row["observed_at"]):
                snapshots[row["pr"]] = row
            if type(row["user_visible"]) is bool:
                declarations[row["pr"], row["head"]].add(row["user_visible"])
    prs = {}
    for pr in sorted({*snapshots, *(pr for pr in by_pr if pr)}):
        snapshot = snapshots.get(pr, {})
        declaration = declarations[pr, snapshot.get("head")]
        intervals = by_pr[pr]
        timing = None
        if snapshot.get("merged_at"):
            timing = split_time(time(snapshot["created_at"]), time(snapshot["merged_at"]), intervals)
        prs[pr] = {key: snapshot.get(key) for key in ("head", "merged_at", "merged_by", "observed_at")}
        prs[pr].update(user_visible=next(iter(declaration)) if len(declaration) == 1 else None,
                       timing=timing, intervals=intervals)

    complete = sum(row["complete"] for row in beads.values())
    input_error = bool(unreadable or unreadable_closed or unmatched_acknowledgments)
    passed = not input_error and bool(beads) and complete * 10 >= len(beads) * 9
    window_cards = [row for row in cards if
                    any(row.get(key) and start <= time(row[key]) < end for key in ("filed_at", "picked_at"))]
    print(json.dumps({"start": args.start, "end": args.end, "closed_count": len(beads),
                      "complete_count": complete, "coverage": complete / len(beads) if beads else None,
                      "passes_90_percent": passed, "unreadable_receipts": unreadable,
                      "unreadable_closed_rows": unreadable_closed,
                      "acknowledged_unreadable_receipts": acknowledged,
                      "unmatched_acknowledgments": unmatched_acknowledgments, "beads": beads, "prs": prs,
                      "cards": window_cards, "card_source_read": bool(args.home_db),
                      "pr_snapshots_observed": len(snapshots),
                      "merged_prs_missing_actor": sum(bool(row.get("merged_at")) and not row.get("merged_by")
                                                      for row in prs.values()),
                      "merged_prs_missing_visibility": sum(bool(row.get("merged_at")) and row["user_visible"] is None
                                                           for row in prs.values())}, indent=2))
    if input_error:
        return 2
    return 0 if passed else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    begin = commands.add_parser("begin")
    begin.add_argument("bead")
    begin.add_argument("stage", choices=STAGES)
    begin.add_argument("--pr", type=pr_ref)
    end = commands.add_parser("end")
    end.add_argument("id")
    card = commands.add_parser("link-card")
    card.add_argument("bead")
    card.add_argument("decision", help="exact Citadel decision ID for this generation")
    card.add_argument("--pr", type=pr_ref)
    pr = commands.add_parser("observe-pr")
    pr.add_argument("pr", type=pr_ref)
    pr.add_argument("--user-visible", choices=("yes", "no"),
                    help="explicit author assessment for the observed PR head")
    pr.add_argument("--head", help="expected full head SHA, required with --user-visible")
    check = commands.add_parser("report")
    for name in ("closed", "home-db", "dispatch", "reviews"):
        check.add_argument("--" + name, type=Path, required=name == "closed")
    check.add_argument("--operator", default="mk")
    check.add_argument("--acknowledge-unreadable", action="append", default=[],
                       metavar="PATH:LINE:SHA256",
                       help="acknowledge an exact malformed dispatch line listed by report")
    check.add_argument("--start", required=True)
    check.add_argument("--end", required=True)
    args = parser.parse_args()
    try:
        if args.command == "report":
            if args.reviews and not args.dispatch:
                parser.error("--reviews requires --dispatch")
            if args.acknowledge_unreadable and not args.dispatch:
                parser.error("--acknowledge-unreadable requires --dispatch")
            return report(args)
        if args.command == "begin":
            ident = str(uuid.uuid4())
            append(args.events, {"kind": "begin", "id": ident, "bead": args.bead, "pr": args.pr,
                                 "stage": args.stage, "started_at": now(), "source": "operator"})
            print(ident)
        elif args.command == "end":
            end_interval(args.events, args.id)
        elif args.command == "link-card":
            append(args.events, {"kind": "card", "decision": args.decision,
                                 "bead": args.bead, "pr": args.pr})
        else:
            if args.user_visible and not args.head:
                parser.error("--user-visible requires --head")
            row = github(args.pr)
            if args.head and args.head != row["head"]:
                raise ValueError("observed PR head differs from expected head")
            append(args.events, dict(row, kind="pr", observed_at=now(),
                                     user_visible={"yes": True, "no": False}.get(args.user_visible)))
    except (AttributeError, OSError, KeyError, TypeError, ValueError, sqlite3.Error,
            subprocess.SubprocessError) as exc:
        print(f"orchestration-timing: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
