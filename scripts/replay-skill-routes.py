#!/usr/bin/env python3
"""Replay skill-routes rules over local Claude Code sessions. Prints counts only.

Compares what the rules would have suggested for each typed prompt with the
skills the agent then loaded in that session. What an agent loaded is not proof
of what was right, and a skill counts even if it was loaded before the prompt,
so read the result as volume and overlap, not accuracy.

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
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clavain_selector import skill_rules  # noqa: E402

READ = re.compile(r"([a-z0-9-]+)/SKILL\.md")
MACHINE = ("<", "[T3 Code:", "[SYSTEM", "Caveat:")


def session_files(roots: list[Path], days: float) -> list[Path]:
    oldest = time.time() - days * 86400
    found = {}
    for root in roots:
        for path in root.rglob("*.jsonl"):
            if "subagents" in path.parts:
                continue
            real = path.resolve()
            try:
                stat = real.stat()
            except OSError:
                continue
            if stat.st_mtime >= oldest:
                found[real] = stat.st_size
    return sorted(found, key=found.__getitem__, reverse=True)


def _prompt(entry: dict) -> str | None:
    """The typed text of a user entry, or None for tool results and machine text."""
    if entry.get("isMeta") or entry.get("isSidechain"):
        return None
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        blocks = [block for block in content if isinstance(block, dict)]
        if any(block.get("type") == "tool_result" for block in blocks):
            return None
        texts = [block.get("text") for block in blocks if block.get("type") == "text"]
        content = "\n".join(text for text in texts if isinstance(text, str))
    if not isinstance(content, str) or not content.strip():
        return None
    return None if content.lstrip().startswith(MACHINE) else content


def _loaded(entry: dict) -> set[str]:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    names: set[str] = set()
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        args = block.get("input")
        if not isinstance(args, dict):
            continue
        if block.get("name") == "Skill":
            if isinstance(args.get("skill"), str):
                names.add(args["skill"].split(":")[-1])
        elif block.get("name") in ("Read", "Bash"):
            names.update(READ.findall(json.dumps(args)))
    return names


def replay(path: Path, installed: frozenset[str], rules: dict) -> tuple:
    prompts = with_suggestion = unreadable = 0
    suggested: set[str] = set()
    loaded: set[str] = set()
    try:
        with path.open("rb") as handle:
            for line in handle:
                if b'"user"' not in line and b"SKILL.md" not in line and b'"Skill"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    unreadable += 1
                    continue
                kind = entry.get("type") if isinstance(entry, dict) else None
                if kind == "assistant":
                    loaded |= _loaded(entry)
                elif kind == "user" and (text := _prompt(entry)) is not None:
                    prompts += 1
                    picks = skill_rules.suggest(text, installed, rules)
                    with_suggestion += bool(picks)
                    suggested.update(p.skill for p in picks)
    except OSError:
        unreadable += 1
    loaded.discard("using-clavain")
    return prompts, with_suggestion, suggested, loaded, unreadable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=float, default=30)
    parser.add_argument("--root", type=Path, action="append")
    args = parser.parse_args()
    roots = args.root or [Path.home() / ".claude" / "projects"]
    files = session_files(roots, args.days)
    work = partial(
        replay, installed=skill_rules.installed_skills("claude"), rules=skill_rules.load_rules()
    )
    total: Counter[str] = Counter()
    by_skill: Counter[str] = Counter()
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        for prompts, hits, suggested, loaded, unreadable in pool.map(work, files, chunksize=8):
            total["unreadable records skipped"] += unreadable
            if not prompts:
                continue
            short = {name.split(":")[-1] for name in suggested}
            total["sessions"] += 1
            total["prompts"] += prompts
            total["prompts with a suggestion"] += hits
            total["sessions with a suggestion"] += bool(suggested)
            total["sessions that loaded a skill"] += bool(loaded)
            total["  of those, rules suggested one of the same skills"] += bool(short & loaded)
            total["  of those, rules suggested only others"] += bool(loaded and short and not short & loaded)
            total["  of those, rules suggested nothing"] += bool(loaded and not short)
            total["sessions with a suggestion that loaded no skill"] += bool(short and not loaded)
            by_skill.update(suggested)
    for name, count in total.items():
        print(f"{count:7d}  {name}")
    print("most suggested, in sessions:", ", ".join(f"{k} {v}" for k, v in by_skill.most_common(12)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
