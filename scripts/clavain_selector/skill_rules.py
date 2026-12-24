"""Rules-first skill suggestions: the same prompt always gives the same answer.

``suggest`` is a pure function over ``config/skill-routes.json``. It calls no
model, network or clock, and no match is the normal result. Nothing live calls
it. ``scripts/replay-skill-routes.py`` runs it over past session files.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Mapping

RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "skill-routes.json"
SCHEMA = "clavain-skill-routes-v1"
_QUOTES = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")
_SENTENCE = re.compile(r"(?<=[.!?;])[\"')\]]*\s+|\n+")
_NEGATED = re.compile(
    r"\b(?:do not|don'?t|never|not|without|avoid|skip|instead of|rather than)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class Suggestion:
    skill: str
    rule: str


def load_rules(path: Path = RULES_PATH) -> dict[str, Any]:
    rules = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rules, dict) or rules.get("schema") != SCHEMA:
        raise ValueError("unsupported skill-routes file")
    return rules


def _asks(route: Mapping[str, Any], sentence: str) -> bool:
    if "not" in route and re.search(route["not"], sentence, re.IGNORECASE):
        return False
    return any(
        not _NEGATED.search(sentence, 0, match.start())
        for pattern in route["any"]
        for match in re.finditer(pattern, sentence, re.IGNORECASE)
    )


def suggest(prompt: str, rules: Mapping[str, Any]) -> tuple[Suggestion, ...]:
    """Skills whose rule matches between sentence breaks, in file order.

    A match counts only if no refusal word comes before it in that sentence.
    """
    text = prompt[: rules["scan_chars"]].translate(_QUOTES)
    sentences = [s for s in _SENTENCE.split(text) if s]
    found = [
        Suggestion(route["skill"], route["id"])
        for route in rules["routes"]
        if any(_asks(route, sentence) for sentence in sentences)
    ]
    return tuple(found[: rules["max_suggestions"]])
