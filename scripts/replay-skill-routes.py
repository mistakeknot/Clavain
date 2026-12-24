#!/usr/bin/env python3
"""Replay skill-routes rules over local Claude Code session files.

Prints counts and the names of suggested skills, never session text.

What is counted:

- Files: regular ``*.jsonl`` files changed in the last ``--days`` days, outside
  ``subagents`` folders. A file may belong to a session that is still running.
  A file with at least one counted message is one session.
- Messages: user records with text, whatever their date. Tool results, meta and
  sidechain records are left out, and so is text that starts with ``<`` or a
  known machine prefix, even if a person typed it.
- Loads: Skill tool calls whose own result came back without an error. Reading
  a SKILL.md file, or naming one in a command, is not counted.

Suggestions and loads are compared across a whole session by exact name, without
the ``clavain:`` prefix. ``using-clavain`` is left out of both. A load may come
before the message it is compared with, and a loaded skill is not proof of the
right one, so this shows volume and overlap, not accuracy.

Usage: replay-skill-routes.py [--days 30] [--root DIR ...]
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
import os
from pathlib import Path
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clavain_selector import skill_rules  # noqa: E402

ROUTER = "using-clavain"
MACHINE = ("<", "[T3 Code:", "[SYSTEM", "Caveat:")


def session_files(roots: list[Path], days: float) -> list[Path]:
    """Recently changed regular files, largest first. Odd entries are skipped."""
    oldest = time.time() - days * 86400
    found: dict[Path, int] = {}
    for root in roots:
        for folder, subfolders, files in os.walk(root):
            if "subagents" in subfolders:
                subfolders.remove("subagents")
            for name in files:
                if not name.endswith(".jsonl"):
                    continue
                try:
                    path = Path(folder, name).resolve()
                    info = path.stat()
                except (OSError, RuntimeError):
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_mtime >= oldest:
                    found[path] = info.st_size
    return sorted(found, key=found.__getitem__, reverse=True)


def _blocks(entry: dict) -> list[dict]:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _message(entry: dict, blocks: list[dict]) -> str | None:
    """The text of a counted user message, or None."""
    if entry.get("isMeta") or entry.get("isSidechain"):
        return None
    if any(block.get("type") == "tool_result" for block in blocks):
        return None
    texts = [block.get("text") for block in blocks if block.get("type") == "text"]
    text = "\n".join(t for t in texts if isinstance(t, str))
    return text if text.strip() and not text.lstrip().startswith(MACHINE) else None


def _name(skill: str) -> str:
    return skill.removeprefix("clavain:")


def replay(path: Path, rules: dict) -> tuple | None:
    messages = with_suggestion = rejected = 0
    suggested: set[str] = set()
    asked: dict[str, str] = {}
    loaded: set[str] = set()
    try:
        with path.open("rb") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    rejected += 1
                    continue
                if not isinstance(entry, dict):
                    continue
                blocks = _blocks(entry)
                if entry.get("type") == "assistant":
                    for block in blocks:
                        args, call = block.get("input"), block.get("id")
                        if block.get("type") != "tool_use" or block.get("name") != "Skill":
                            continue
                        if isinstance(call, str) and isinstance(args, dict):
                            if isinstance(args.get("skill"), str):
                                asked[call] = _name(args["skill"])
                elif entry.get("type") == "user":
                    for block in blocks:
                        call = block.get("tool_use_id")
                        if block.get("type") == "tool_result" and isinstance(call, str):
                            if call in asked and not block.get("is_error"):
                                loaded.add(asked[call])
                    if (text := _message(entry, blocks)) is not None:
                        messages += 1
                        picks = {p.skill for p in skill_rules.suggest(text, rules)} - {ROUTER}
                        with_suggestion += bool(picks)
                        suggested |= picks
    except OSError:
        return None
    return messages, with_suggestion, suggested, loaded - {ROUTER}, rejected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=float, default=30)
    parser.add_argument("--root", type=Path, action="append")
    args = parser.parse_args()
    roots = args.root or [Path.home() / ".claude" / "projects"]
    files = session_files(roots, args.days)
    work = partial(replay, rules=skill_rules.load_rules())
    total: Counter[str] = Counter()
    by_skill: Counter[str] = Counter()
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        for result in pool.map(work, files, chunksize=8):
            if result is None:
                total["files that could not be read"] += 1
                continue
            messages, hits, suggested, loaded, rejected = result
            total["lines the JSON decoder rejected"] += rejected
            if not messages:
                continue
            total["sessions"] += 1
            total["messages"] += messages
            total["messages with a suggestion"] += hits
            total["sessions with a suggestion"] += bool(suggested)
            total["sessions with a confirmed skill load"] += bool(loaded)
            total["  of those, rules suggested one of the same skills"] += bool(suggested & loaded)
            total["  of those, rules suggested only others"] += bool(
                loaded and suggested and not suggested & loaded
            )
            total["  of those, rules suggested nothing"] += bool(loaded and not suggested)
            total["sessions with a suggestion and no confirmed load"] += bool(suggested and not loaded)
            by_skill.update(suggested)
    for name, count in total.items():
        print(f"{count:7d}  {name}")
    print("most suggested, in sessions:", ", ".join(f"{k} {v}" for k, v in by_skill.most_common(12)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
