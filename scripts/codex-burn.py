#!/usr/bin/env python3
"""Codex token use from local session logs, by originator, model and lineage.

Each Codex session log is a JSONL file under ~/.codex/sessions, or under
~/.codex/archived_sessions once the session is archived. A token_count event
carries last_token_usage, the tokens of one model call; this sums those whose
timestamp falls in the window. The originator (from session_meta) tells an exec
dispatch from an interactive or bb-hosted session, and the model comes from
the latest turn_context before the call. A bb worktree or workspace path in the
session's cwd names the lineage, as in burn-report.py.

These are raw token counts, not quota: cached input is reported beside total
input rather than weighted, because the providers do not publish how a cached
token counts against a subscription window.
"""
from __future__ import annotations

import argparse
import collections
from collections.abc import Sequence
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import re
import statistics
import sys

_SPEC = importlib.util.spec_from_file_location("_burn_decompose", Path(__file__).resolve().parent / "burn-decompose.py")
bd = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bd)

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
THREAD = re.compile(r"/(?:worktrees|workspaces)/(thr_[a-z0-9]{10})(?:-|/|$)")


def parse_time(value: str) -> dt.datetime:
    moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def lineage(cwd: str) -> str:
    found = THREAD.search(cwd or "")
    if found:
        return found.group(1)
    return Path(cwd).name if cwd else "unknown"


def tokens(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def default_roots() -> list[Path]:
    """Codex's own session directories that exist. It makes the second one when it first archives a session."""
    roots = [Path(os.path.expanduser(f"~/.codex/{name}")) for name in ("sessions", "archived_sessions")]
    found = []
    for root in roots:
        try:
            os.lstat(root)
        except FileNotFoundError:
            continue
        except OSError:
            pass  # Opening it later reports why it cannot be read.
        found.append(root)
    return found


def sessions(roots: Sequence[tuple[Path, int]], since: dt.datetime, until: dt.datetime, unreadable: list[str]):
    """Yield (root index, session id, originator, lineage, [(time, model, usage), ...]) for each log with calls in the window.

    A token_count can repeat the previous snapshot (same total_token_usage) without
    a new call, so one whose total has not changed is not counted again. A log that
    disappears between listing and reading is skipped; any other read error is
    appended to `unreadable`.

    Archiving moves a log to another directory, possibly during this run. So every
    directory is listed twice, the second time for logs that were not there before,
    and a call found in two logs of the same session counts once.
    """
    visited: set[tuple[int, Path]] = set()
    counted = collections.defaultdict(set)
    listed = ((i, root, fd, name) for i, (root, fd) in [*enumerate(roots)] * 2 for name in bd.transcript_files(fd, unreadable))
    for index, root, root_fd, name in listed:
        if (index, name) in visited:
            continue
        visited.add((index, name))
        path = root / name
        try:
            if dt.datetime.fromtimestamp(os.stat(name, dir_fd=root_fd).st_mtime, dt.timezone.utc) < since:
                continue
            handle = open(name, errors="ignore", opener=lambda file, flags, fd=root_fd: os.open(file, flags, dir_fd=fd))
        except FileNotFoundError:
            continue
        except OSError as err:
            unreadable.append(f"{path}: {err}")
            continue
        session, found = None, set()
        origin, cwd, model, calls, last_total = "unknown", "", "unknown", [], None
        try:
            with handle:
                for line in handle:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    payload = event.get("payload") or {}
                    if not isinstance(payload, dict):
                        continue
                    if event.get("type") == "session_meta":
                        # A forked session repeats its parent's session_meta after its own.
                        session = session or str(payload.get("id") or "")
                        origin = payload.get("originator") or origin
                        cwd = payload.get("cwd") or cwd
                    elif event.get("type") == "turn_context":
                        model = payload.get("model") or model
                    elif payload.get("type") == "token_count" and isinstance(payload.get("info"), dict):
                        total = payload["info"].get("total_token_usage")
                        if total is not None and total == last_total:
                            continue
                        last_total = total
                        try:
                            moment = parse_time(event["timestamp"])
                        except (KeyError, TypeError, ValueError, AttributeError):
                            continue
                        usage = payload["info"].get("last_token_usage")
                        if since <= moment < until and isinstance(usage, dict):
                            key = (moment, json.dumps([total, usage], sort_keys=True))
                            if key not in counted[session or name.name]:
                                found.add(key)
                                calls.append((moment, model, {field: tokens(usage.get(field)) for field in FIELDS}))
        except OSError as err:
            unreadable.append(f"{path}: {err}")
            continue
        session = session or name.name
        counted[session] |= found
        if calls:
            yield index, session, origin, lineage(cwd), calls


def report(roots: Path | str | Sequence[Path | str], since: dt.datetime, until: dt.datetime, top: int = 15) -> dict:
    totals = collections.Counter()
    groups = {name: collections.defaultdict(collections.Counter) for name in ("originator", "model", "lineage")}
    models = collections.Counter()
    by_hour = collections.Counter()
    per_session = collections.Counter()
    unreadable: list[str] = []
    with bd.open_roots(roots) as opened:
        logs = list(sessions(opened, since, until, unreadable))
    by_root = [{"label": bd.short_path(root), "sessions": 0, "calls": 0, "input_tokens": 0} for root, _ in opened]
    for index, session, origin, line_name, calls in logs:
        new = session not in per_session
        by_root[index]["sessions"] += new
        by_root[index]["calls"] += len(calls)
        for moment, model, usage in calls:
            models[model] += 1
            by_hour[moment.strftime("%Y-%m-%dT%H:00Z")] += usage["input_tokens"]
            by_root[index]["input_tokens"] += usage["input_tokens"]
            per_session[session] += usage["input_tokens"]
            for field in FIELDS:
                value = usage.get(field) or 0
                totals[field] += value
                for name, key in (("originator", origin), ("model", model), ("lineage", line_name)):
                    groups[name][key][field] += value
            for name, key in (("originator", origin), ("model", model), ("lineage", line_name)):
                groups[name][key]["calls"] += 1
        for name, key in (("originator", origin), ("lineage", line_name)):
            groups[name][key]["sessions"] += new

    def rows(name, limit=None):
        ordered = sorted(groups[name].items(), key=lambda kv: -kv[1]["input_tokens"])
        return [{name: key, **dict(c)} for key, c in ordered[:limit]]

    return {
        "since": since.isoformat().replace("+00:00", "Z"),
        "until": until.isoformat().replace("+00:00", "Z"),
        "sessions": len(per_session),
        "unreadable": list(dict.fromkeys(unreadable)),
        "totals": {field: totals[field] for field in FIELDS},
        "cached_share": round(totals["cached_input_tokens"] / totals["input_tokens"], 4) if totals["input_tokens"] else 0.0,
        "median_session_input": round(statistics.median(per_session.values())) if per_session else 0,
        "models": dict(models.most_common()),
        "by_hour": dict(sorted(by_hour.items())),
        "by_root": by_root,
        "by_originator": rows("originator"),
        "by_model": rows("model"),
        "by_lineage": rows("lineage", top),
    }


def render(data: dict) -> str:
    M = lambda v: f"{v / 1e6:.1f}M"
    t = data["totals"]
    lines = [
        f"Codex tokens {data['since']} to {data['until']}: {data['sessions']} sessions",
        f"Input {M(t['input_tokens'])} ({100 * data['cached_share']:.0f}% cached), output {M(t['output_tokens'])} "
        f"(reasoning {M(t['reasoning_output_tokens'])}); median input per session {data['median_session_input'] / 1000:.0f}K",
        "Folders: " + ", ".join(f"{r['label']} {r['sessions']} sessions {M(r['input_tokens'])}" for r in data["by_root"]),
    ]
    for name in ("originator", "model", "lineage"):
        lines += ["", f"By {name}: input, cached, output, calls"]
        lines += [f"  {M(r['input_tokens']):>7} {100 * r['cached_input_tokens'] / max(r['input_tokens'], 1):>4.0f}% "
                  f"{M(r['output_tokens']):>6} {r['calls']:>5}  {r[name]}" for r in data[f"by_{name}"]]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", help="window start, ISO 8601 (default: until minus 5h)")
    parser.add_argument("--until", help="window end, ISO 8601 (default: now)")
    parser.add_argument("--root", action="append", type=Path, dest="roots",
                        help="Codex session directory (may be given more than once; default: ~/.codex/sessions "
                             "and ~/.codex/archived_sessions, whichever exist)")
    parser.add_argument("--top", type=int, default=15, help="lineages to list")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        until = parse_time(args.until) if args.until else dt.datetime.now(dt.timezone.utc)
        since = parse_time(args.since) if args.since else until - dt.timedelta(hours=5)
    except ValueError as err:
        parser.error(str(err))
    if since >= until:
        parser.error("--since must be before --until")
    try:
        data = report(args.roots or default_roots(), since, until, args.top)
    except bd.RootError as err:
        parser.error(str(err))
    print(json.dumps(data, indent=2) if args.json else render(data))
    for problem in data["unreadable"]:
        print(f"unreadable session log: {problem}", file=sys.stderr)
    return 2 if data["unreadable"] else 0


if __name__ == "__main__":
    sys.exit(main())
