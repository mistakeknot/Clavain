"""Rules-first skill suggestions: the same prompt always gives the same answer.

``suggest`` is a pure function over ``config/skill-routes.json``. It calls no
model, network or clock. No match is the normal result: a small or unclear
request gets no suggestion.

``observe`` is the only caller today (from ``scripts/context-gateway.py``). It
is off by default, never changes what an agent sees, and logs skill names, rule
ids, a hashed session id and timing. It never logs prompt text or paths.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Collection, Mapping

ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = ROOT / "config" / "skill-routes.json"
SCHEMA = "clavain-skill-routes-v1"
MODES = ("off", "observe")
MODE_ENV = "CLAVAIN_SKILL_ROUTES"
LOG_ENV = "CLAVAIN_SKILL_ROUTES_LOG"
MAX_LOG_BYTES = 5_000_000
_FLAGS = re.IGNORECASE | re.DOTALL
_NAMED = re.compile(
    r"(?:^|[\s(`])/(?:clavain:)?([a-z][a-z0-9-]+(?::[a-z][a-z0-9-]+)?)(?=$|[\s`),.])"
    r"|\b([a-z][a-z0-9-]*:[a-z][a-z0-9-]+)\b"
    r"|\b(?:use|run|invoke|load) (?:the )?`?([a-z][a-z0-9:-]+)`? (?:skill|command)\b"
)


@dataclass(frozen=True)
class Suggestion:
    skill: str
    rule: str


def load_rules(path: Path = RULES_PATH) -> dict[str, Any]:
    rules = json.loads(path.read_text(encoding="utf-8"))
    if rules.get("schema") != SCHEMA or rules.get("mode") not in MODES:
        raise ValueError("unsupported skill-routes file")
    return rules


def _short(name: str) -> str:
    return name.removeprefix("clavain:")


def suggest(
    prompt: str, installed: Collection[str], rules: Mapping[str, Any]
) -> tuple[Suggestion, ...]:
    """Rank skills for a prompt. Named skills first, then rules in file order."""
    found: dict[str, str] = {}
    text = prompt[: rules["scan_chars"]]
    for match in _NAMED.finditer(text):
        name = _short(next(group for group in match.groups() if group))
        if name in installed:
            found.setdefault(name, "named")
    for route in rules["routes"]:
        skill = route["skill"]
        if skill in found or skill not in installed:
            continue
        if "not" in route and re.search(route["not"], text, _FLAGS):
            continue
        if any(re.search(pattern, text, _FLAGS) for pattern in route["any"]):
            found[skill] = route["id"]
    return tuple(Suggestion(s, r) for s, r in found.items())[: rules["max_suggestions"]]


def installed_skills(harness: str, home: Path | None = None) -> frozenset[str]:
    """Clavain's own skills and commands, plus companions Claude Code reports.

    Other harnesses have no manifest this can trust, so they get Clavain only.
    """
    names = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    names |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    if harness == "claude":
        manifest = (home or Path.home()) / ".claude" / "plugins" / "installed_plugins.json"
        try:
            plugins = json.loads(manifest.read_text(encoding="utf-8"))["plugins"]
        except (OSError, ValueError, KeyError, TypeError):
            return frozenset(names)
        for key, installs in plugins.items():
            plugin = key.split("@", 1)[0]
            for install in installs if isinstance(installs, list) else [installs]:
                base = Path(str(install.get("installPath", "")))
                names |= {f"{plugin}:{p.parent.name}" for p in base.glob("skills/*/SKILL.md")}
    return frozenset(names)


def observe(prompt: str, session: str, harness: str, env: Mapping[str, str]) -> None:
    """Log what the rules would suggest. Does nothing unless switched on."""
    if env.get(MODE_ENV) == "off":
        return
    started = time.perf_counter()
    rules = load_rules()
    if env.get(MODE_ENV, rules["mode"]) != "observe":
        return
    picks = suggest(prompt, installed_skills(harness), rules)
    log = Path(env.get(LOG_ENV) or Path.home() / ".clavain" / "skill-routes.jsonl")
    log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if log.exists() and log.stat().st_size > MAX_LOG_BYTES:
        return
    record = {
        "ts": int(time.time()),
        "session": hashlib.sha256(session.encode()).hexdigest()[:12],
        "harness": harness,
        "skills": [p.skill for p in picks],
        "rules": [p.rule for p in picks],
        "ms": round((time.perf_counter() - started) * 1000, 1),
    }
    descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")
