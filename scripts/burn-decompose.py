#!/usr/bin/env python3
"""Decompose weighted Claude burn: model by main session or subagent, cache-write class, TTL and context.

burn-report.py answers how much was burned and by which lineage. This answers
why: whether the weight sits in cache reads, in prefix writes at the start of a
session, in rewrites after the cache expired, or in output; how much of it ran
on Opus in main sessions; and how much ran above 100k context. It uses
burn-report.py's weights, lineage rule and dedup rule (one count per message
id and request id, each field at its largest streamed value).

A write is classed by the gap since the previous call in the same transcript,
including a call just before the window: the first call writes the session prefix, a call more than 5 minutes after the
previous one is a cold rewrite, and any other write is incremental. The 5-minute
gap matches the short cache TTL; a session writing 1-hour entries keeps its
cache across longer gaps, so read cold rewrites together with the TTL split.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
from collections.abc import Sequence
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys

_SPEC = importlib.util.spec_from_file_location("_burn_report", Path(__file__).resolve().parent / "burn-report.py")
br = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(br)

WEIGHTS = br.WEIGHTS
COLD_GAP = dt.timedelta(minutes=5)
LARGE_CONTEXT = 100_000


def tokens(value) -> int:
    """A token count, or 0 for anything that is not a non-negative integer."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

def transcript_files(root_fd: int, unreadable: list[str]) -> list[Path]:
    """Every *.jsonl under an open directory, relative to it and sorted, reporting each directory that cannot be listed.

    Path.rglob silently skips a directory it cannot list, which would make a
    transcript tree hidden by a permission change look like a quiet hour.
    """
    found = []

    def failed(err: OSError):
        if not isinstance(err, FileNotFoundError):
            unreadable.append(f"{err.filename}: {err}")

    for directory, _, names, _ in os.fwalk(".", onerror=failed, dir_fd=root_fd):
        found.extend(Path(directory) / name for name in names if name.endswith(".jsonl"))
    return sorted(found)


class RootError(Exception):
    pass


def short_path(root: Path) -> str:
    try:
        rel = root.relative_to(Path.home())
        return "~" if not rel.parts else f"~/{rel}"
    except ValueError:
        return str(root)


@contextlib.contextmanager
def open_roots(roots: Path | str | Sequence[Path | str]):
    """Yield (path, open handle) for every transcript directory: same-target doubles dropped, nesting refused.

    Everything is read through the handles, so a directory that is moved for a moment is still read in full.
    One that is gone or replaced at the end is an error: what went into its successor was not seen, and a
    quiet hour must not be claimed.
    """
    names = [roots] if isinstance(roots, (Path, str)) else list(roots)
    if not names:
        raise RootError("no transcript directory configured")
    handles: list[int] = []
    kept: list[tuple[Path, int]] = []
    try:
        for root in (Path(os.path.expanduser(str(name))) for name in names):
            try:
                handles.append(os.open(root, os.O_RDONLY | os.O_DIRECTORY))
                os.listdir(handles[-1])
                os.stat(".", dir_fd=handles[-1])
            except (FileNotFoundError, NotADirectoryError) as err:
                raise RootError(f"no transcript directory at {root}") from err
            except OSError as err:
                raise RootError(f"unreadable transcript directory {root}: {err}") from err
            if any(os.path.samestat(os.fstat(handles[-1]), os.fstat(fd)) for _, fd in kept):
                continue
            real = Path(os.path.realpath(root))
            for other in (Path(os.path.realpath(path)) for path, _ in kept):
                if real.is_relative_to(other) or other.is_relative_to(real):
                    raise RootError(f"overlapping transcript directories: {other} and {real}")
            kept.append((root, handles[-1]))
        yield kept
        for root, fd in kept:
            try:
                same = os.path.samestat(os.stat(root), os.fstat(fd))
            except OSError as err:
                raise RootError(f"transcript directory disappeared during the run: {root}: {err}") from err
            if not same:
                raise RootError(f"transcript directory was replaced during the run: {root}")
    finally:
        for fd in handles:
            os.close(fd)


def responses(roots: Sequence[tuple[Path, int]], since: dt.datetime, until: dt.datetime):
    """(one row per API response in the window, oldest first; the last call before the
    window in each transcript; transcripts that could not be read).

    The previous call matters for classing the first write in the window: without
    it a call one minute after the window opens would look like a session start.
    A transcript that disappears between listing and reading is skipped; any other
    read error is reported, so a caller can refuse to call the window quiet.
    """
    seen: dict[tuple, dict] = {}
    before: dict[Path, dt.datetime] = {}
    unreadable: list[str] = []
    seen_files: set[tuple[int, int]] = set()
    files = [(i, root, fd, name) for i, (root, fd) in enumerate(roots) for name in transcript_files(fd, unreadable)]
    for root_index, root, root_fd, name in files:
        path = root / name
        try:
            st = os.stat(name, dir_fd=root_fd)
            file_key = (st.st_dev, st.st_ino)
            if file_key in seen_files:
                continue
            seen_files.add(file_key)
            if dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc) < since:
                continue
            handle = open(name, errors="ignore", opener=lambda file, flags, fd=root_fd: os.open(file, flags, dir_fd=fd))
        except FileNotFoundError:
            continue
        except OSError as err:
            unreadable.append(f"{path}: {err}")
            continue
        try:
            with handle:
                for line in handle:
                    if '"usage"' not in line:
                        continue
                    try:
                        event = json.loads(line)
                        moment = br.parse_time(event["timestamp"])
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
                    message = event.get("message")
                    if not isinstance(message, dict):
                        continue
                    usage, model = message.get("usage"), message.get("model")
                    if not isinstance(usage, dict) or model == "<synthetic>":
                        continue
                    if moment < since:
                        before[path] = max(before.get(path, moment), moment)
                        continue
                    if moment >= until:
                        continue
                    key = (message.get("id"), event.get("requestId"))
                    row = seen.get(key)
                    if row is None:
                        row = seen[key] = {
                            "path": path, "root": root, "root_index": root_index, "time": moment,
                            "model": model if isinstance(model, str) and model else "unknown",
                            "sub": "subagents" in path.relative_to(root).parts,
                            "usage": dict.fromkeys(WEIGHTS, 0), "ttl_5m": 0, "ttl_1h": 0,
                        }
                    row["sub"] = row["sub"] or bool(event.get("isSidechain"))
                    for field in WEIGHTS:
                        row["usage"][field] = max(row["usage"][field], tokens(usage.get(field)))
                    ttl = usage.get("cache_creation")
                    ttl = ttl if isinstance(ttl, dict) else {}
                    row["ttl_5m"] = max(row["ttl_5m"], tokens(ttl.get("ephemeral_5m_input_tokens")))
                    row["ttl_1h"] = max(row["ttl_1h"], tokens(ttl.get("ephemeral_1h_input_tokens")))
        except OSError as err:
            unreadable.append(f"{path}: {err}")
    return sorted(seen.values(), key=lambda r: r["time"]), before, unreadable


def weighted(usage: dict) -> float:
    return sum((usage.get(field) or 0) * weight for field, weight in WEIGHTS.items())


def context_size(usage: dict) -> int:
    return sum(usage.get(field) or 0 for field in WEIGHTS if field != "output_tokens")


def short_model(model: str) -> str:
    return model.removeprefix("claude-")


def decompose(roots: Path | str | Sequence[Path | str], since: dt.datetime, until: dt.datetime, top: int = 20) -> dict:
    with open_roots(roots) as opened:
        rows, before, unreadable = responses(opened, since, until)
    active_roots = [root for root, _ in opened]
    total = 0.0
    by_role = collections.Counter()
    classes = collections.Counter()
    context = collections.Counter()
    models = collections.Counter()
    ttl = collections.Counter()
    by_hour = collections.Counter()
    lineages = collections.defaultdict(collections.Counter)
    sessions = collections.defaultdict(set)
    root_calls = [0] * len(active_roots)
    root_weighted = [0.0] * len(active_roots)
    last_call: dict[Path, dt.datetime] = dict(before)
    main = main_opus = large = 0.0
    for row in rows:
        usage, w = row["usage"], weighted(row["usage"])
        total += w
        idx = row["root_index"]
        root_calls[idx] += 1
        root_weighted[idx] += w
        role = "sub" if row["sub"] else "main"
        by_role[f"{short_model(row['model'])} {role}"] += w
        models[row["model"]] += 1
        by_hour[row["time"].strftime("%Y-%m-%dT%H:00Z")] += w
        if role == "main":
            main += w
            if "opus" in row["model"]:
                main_opus += w
        write = usage["cache_creation_input_tokens"] * WEIGHTS["cache_creation_input_tokens"]
        previous = last_call.get(row["path"])
        last_call[row["path"]] = row["time"]
        if previous is None:
            classes["session_start_write"] += write
        elif row["time"] - previous > COLD_GAP:
            classes["cold_rewrite"] += write
        else:
            classes["incremental_write"] += write
        classes["read"] += usage["cache_read_input_tokens"] * WEIGHTS["cache_read_input_tokens"]
        classes["output"] += usage["output_tokens"] * WEIGHTS["output_tokens"]
        classes["uncached_input"] += usage["input_tokens"] * WEIGHTS["input_tokens"]
        ttl["5m"] += row["ttl_5m"]
        ttl["1h"] += row["ttl_1h"]
        size = context_size(usage)
        context[br.context_bucket(usage)] += w
        if size >= LARGE_CONTEXT:
            large += w
        lineage_name = br.lineage(row["path"], row["root"])
        group = lineages[lineage_name]
        group["weighted"] += w
        group["calls"] += 1
        group["opus"] += w if "opus" in row["model"] else 0
        group["sub"] += w if row["sub"] else 0
        group["large"] += w if size >= LARGE_CONTEXT else 0
        group["context"] += size
        sessions[lineage_name].add(row["path"])
    hours = max((until - since).total_seconds() / 3600, 1e-9)
    share = lambda part, whole: round(part / whole, 4) if whole else 0.0
    return {
        "since": since.isoformat().replace("+00:00", "Z"),
        "until": until.isoformat().replace("+00:00", "Z"),
        "weights": WEIGHTS,
        "calls": len(rows),
        "unreadable": unreadable,
        "weighted_total": round(total),
        "per_hour": round(total / hours),
        "main_opus_share": share(main_opus, main),
        "large_context_share": share(large, total),
        "by_root": [
            {
                "label": short_path(root),
                "root": str(root),
                "calls": root_calls[i],
                "weighted": round(root_weighted[i]),
            }
            for i, root in enumerate(active_roots)
        ],
        "by_model_role": {k: round(v) for k, v in by_role.most_common()},
        "by_class": {k: round(v) for k, v in classes.most_common()},
        "cache_write_ttl_tokens": {"5m": ttl["5m"], "1h": ttl["1h"]},
        "by_context": {k: round(v) for k, v in context.most_common()},
        "models": dict(models.most_common()),
        "by_hour": {k: round(v) for k, v in sorted(by_hour.items())},
        "by_lineage": [
            {
                "lineage": name,
                "weighted": round(g["weighted"]),
                "calls": g["calls"],
                "opus_share": share(g["opus"], g["weighted"]),
                "subagent_share": share(g["sub"], g["weighted"]),
                "large_context_share": share(g["large"], g["weighted"]),
                "avg_context": round(g["context"] / g["calls"]),
                "sessions": len(sessions[name]),
            }
            for name, g in sorted(lineages.items(), key=lambda kv: -kv[1]["weighted"])[:top]
        ],
    }


def render(data: dict) -> str:
    total = data["weighted_total"]
    M, P = br.millions, lambda v: br.share(v, total)
    lines = [
        f"Weighted burn {data['since']} to {data['until']}: {M(total)} over {data['calls']} calls, {M(data['per_hour'])}/h",
        f"Opus share of main sessions {100 * data['main_opus_share']:.0f}%; above 100k context {100 * data['large_context_share']:.0f}%",
        f"Cache-write TTL tokens: 5m {M(data['cache_write_ttl_tokens']['5m'])}, 1h {M(data['cache_write_ttl_tokens']['1h'])}",
        *(["Folders: " + ", ".join(f"{r['label']} {r['calls']} calls {M(r['weighted'])}" for r in data["by_root"])]
          if data.get("by_root") else []),
        "", "By model and role:", *(f"  {M(v):>7} {P(v):>4}  {k}" for k, v in data["by_model_role"].items()),
        "", "By class:", *(f"  {M(v):>7} {P(v):>4}  {k}" for k, v in data["by_class"].items()),
        "", "By context size:", *(f"  {M(v):>7} {P(v):>4}  {k}" for k, v in data["by_context"].items()),
        "", "By lineage: weighted, calls, Opus, subagent, above 100k, average context, sessions",
        *(f"  {M(g['weighted']):>7} {g['calls']:>5} {100 * g['opus_share']:>4.0f}% {100 * g['subagent_share']:>4.0f}% "
          f"{100 * g['large_context_share']:>4.0f}% {g['avg_context'] / 1000:>5.0f}k {g['sessions']:>4}  {g['lineage']}"
          for g in data["by_lineage"]),
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", help="window start, ISO 8601 (default: until minus 5h)")
    parser.add_argument("--until", help="window end, ISO 8601 (default: now)")
    parser.add_argument("--root", "--claude-root", action="append", type=Path, dest="roots",
                        help="Claude projects directory (may be given more than once; default: ~/.claude/projects)")
    parser.add_argument("--top", type=int, default=20, help="lineages to list")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        until = br.parse_time(args.until) if args.until else dt.datetime.now(dt.timezone.utc)
        since = br.parse_time(args.since) if args.since else until - dt.timedelta(hours=br.PACE_HOURS)
    except ValueError as err:
        parser.error(str(err))
    if since >= until:
        parser.error("--since must be before --until")
    roots = args.roots or [Path(os.path.expanduser("~/.claude/projects"))]
    try:
        data = decompose(roots, since, until, args.top)
    except RootError as err:
        print(f"burn-decompose: {err}", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=2) if args.json else render(data))
    for problem in data["unreadable"]:
        print(f"unreadable transcript: {problem}", file=sys.stderr)
    return 2 if data["unreadable"] else 0


if __name__ == "__main__":
    sys.exit(main())
