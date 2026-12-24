"""Rules-first skill suggestions: the same prompt always gives the same answer.

``suggest`` is a pure function over ``config/skill-routes.json``. It calls no
model, network or clock. No match is the normal result: a small or unclear
request gets no suggestion.

Run as a script, this is the observer that ``scripts/context-gateway.py`` starts
detached when ``CLAVAIN_SKILL_ROUTES=observe``. It logs skill names, rule ids, a
hashed session id and timing, and never prompt text or paths. It ends itself
after ``OBSERVER_SECONDS`` and logs nothing unless the log is private.
"""

from __future__ import annotations

from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time
from typing import Any, Collection, Mapping

ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = ROOT / "config" / "skill-routes.json"
SCHEMA = "clavain-skill-routes-v1"
OBSERVER_SECONDS = 2
MAX_INPUT_BYTES = 32_768
MAX_LOG_BYTES = 5_000_000
_FLAGS = re.IGNORECASE | re.DOTALL
_NAME = r"[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]+)?"
_NAMED = re.compile(
    rf"(?:^|(?<=[\s(`]))/({_NAME})(?=$|[\s`),.;!?])"
    r"|(?<![\w/.-])([a-z][a-z0-9-]*:[a-z][a-z0-9-]+)\b"
    rf"|\b(?:use|run|invoke|load) (?:the )?`?({_NAME})`? (?:skill|command)\b"
)
_NEGATED = re.compile(
    r"\b(?:do not|don'?t|never|not|without|avoid|skip|instead of|rather than)\b[^.!?\n]{0,40}$",
    re.IGNORECASE,
)
# A direct request opens a sentence, after nothing but politeness.
_ASK = (
    r"(?:^|(?<=[.!?\n]))\s*(?:(?:please|now|ok(?:ay)?|hey|then|so|can you|could you|would you"
    r"|will you|let'?s|i want you to|i'd like you to|go ahead and)[\s,]+)*"
)


@dataclass(frozen=True)
class Suggestion:
    skill: str
    rule: str


def load_rules(path: Path = RULES_PATH) -> dict[str, Any]:
    rules = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rules, dict) or rules.get("schema") != SCHEMA:
        raise ValueError("unsupported skill-routes file")
    if not 1 <= int(rules["scan_chars"]) <= 2000 or not 1 <= int(rules["max_suggestions"]) <= 5:
        raise ValueError("skill-routes limits out of range")
    for route in rules["routes"]:
        for pattern in [*route["any"], *([route["not"]] if "not" in route else [])]:
            re.compile(pattern, _FLAGS)
    return rules


def _short(name: str) -> str:
    return name.removeprefix("clavain:")


def _asks_for(skill: str, text: str) -> bool:
    call = rf"(?:(?:use|run|invoke|load)\s+(?:the\s+)?)?[`/]*(?:clavain:)?{re.escape(skill)}(?![\w-])"
    return re.search(_ASK + call, text, _FLAGS) is not None


def suggest(
    prompt: str, installed: Collection[str], rules: Mapping[str, Any]
) -> tuple[Suggestion, ...]:
    """Rank skills for a prompt. Named skills first, then rules in file order."""
    found: dict[str, str] = {}
    text = prompt[: rules["scan_chars"]]
    explicit = set(rules["explicit_only"])
    for match in _NAMED.finditer(text):
        name = _short(next(group for group in match.groups() if group))
        if name not in installed or _NEGATED.search(text, 0, match.start()):
            continue
        if name in explicit and not _asks_for(name, text):
            continue
        found.setdefault(name, "named")
    for route in rules["routes"]:
        skill = route["skill"]
        if skill in found or skill not in installed:
            continue
        if "not" in route and re.search(route["not"], text, _FLAGS):
            continue
        lead = _ASK if skill in explicit else ""
        if any(re.search(f"{lead}(?:{pattern})", text, _FLAGS) for pattern in route["any"]):
            found[skill] = route["id"]
    return tuple(Suggestion(s, r) for s, r in found.items())[: rules["max_suggestions"]]


def installed_skills(harness: str, home: Path | None = None) -> frozenset[str]:
    """Names whose files are present: Clavain's own, plus Claude Code companions.

    A command file being present doesn't mean the harness offers it as a
    command. Other harnesses have no manifest this can trust, so they get
    Clavain's own files only.
    """
    names = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    names |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    if harness != "claude":
        return frozenset(names)
    manifest = (home or Path.home()) / ".claude" / "plugins" / "installed_plugins.json"
    try:
        plugins = json.loads(manifest.read_text(encoding="utf-8"))["plugins"]
        entries = [(key, i) for key, v in plugins.items() for i in (v if isinstance(v, list) else [v])]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return frozenset(names)
    for key, install in entries:
        path = install.get("installPath") if isinstance(install, dict) else None
        if isinstance(path, str) and os.path.isabs(path):
            plugin = key.split("@", 1)[0]
            names |= {f"{plugin}:{p.parent.name}" for p in Path(path).glob("skills/*/SKILL.md")}
    return frozenset(names)


def _private(info: os.stat_result) -> bool:
    return info.st_uid == os.getuid() and not info.st_mode & 0o077


def append_private(home: Path, record: Mapping[str, Any]) -> bool:
    """Append one line to a log only its owner can read, or do nothing."""
    if not home.is_absolute():
        return False
    line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
    folder = home / ".clavain" / "skill-routes"
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        pass
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not _private(os.fstat(directory)):
            return False
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        log = os.open("log.jsonl", flags, 0o600, dir_fd=directory)
        try:
            info = os.fstat(log)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not _private(info):
                return False
            fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.fstat(log).st_size + len(line) > MAX_LOG_BYTES:
                return False
            return os.write(log, line) == len(line)
        finally:
            os.close(log)
    finally:
        os.close(directory)


def main() -> int:
    signal.signal(signal.SIGALRM, signal.SIG_DFL)  # the default action ends the process
    signal.alarm(OBSERVER_SECONDS)
    started = time.perf_counter()
    try:
        event = json.loads(sys.stdin.buffer.read(MAX_INPUT_BYTES))
        picks = suggest(event["prompt"], installed_skills(event["harness"]), load_rules())
        append_private(
            Path.home(),
            {
                "ts": int(time.time()),
                "session": hashlib.sha256(event["session"].encode()).hexdigest()[:12],
                "harness": event["harness"],
                "skills": [p.skill for p in picks],
                "rules": [p.rule for p in picks],
                "ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
    except Exception:  # noqa: BLE001 - nobody reads this process's result
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
