"""Contracts for the rules-first skill suggestions and their offline replay."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from clavain_selector import skill_rules  # noqa: E402

RULES = skill_rules.load_rules()
CASES = json.loads((ROOT / "tests/evals/skill-routing.json").read_text())
SKILL = (ROOT / "skills/using-clavain/SKILL.md").read_text()
ASK_ONLY = {"grill-me", "correct", "comms-polish"}
SECRET = "Track down the root cause of the zebra-quartz crash"


def names(prompt: str) -> list[str]:
    return [p.skill for p in skill_rules.suggest(prompt, RULES)]


def table_problems(text: str, rules: dict) -> list[str]:
    """Differences between the Quick Router's main skills and the rules file."""
    lines = text.split("| Task |", 1)[1].splitlines()[2:]
    table = {}
    for line in lines:
        if not line.startswith("| "):
            break
        task, main = (cell.strip() for cell in line.split("|")[1:3])
        token = re.search(r"`/?(?:clavain:)?([^`]+)`", main)
        table[task] = token[1] if token else None
    recorded = rules["quick_router"]
    problems = [f"only on one side: {task}" for task in table.keys() ^ recorded.keys()]
    by_id = {route["id"]: route["skill"] for route in rules["routes"]}
    for task in table.keys() & recorded.keys():
        entry = recorded[task]
        if entry["skill"] != table[task]:
            problems.append(f"different skill: {task}")
        if "rule" in entry:
            if by_id.get(entry["rule"]) != entry["skill"]:
                problems.append(f"rule does not match: {task}")
        elif not entry.get("why", "").strip():
            problems.append(f"no rule and no reason: {task}")
    return problems


def test_rules_are_valid_and_target_known_skills():
    ids = [route["id"] for route in RULES["routes"]]
    assert len(ids) == len(set(ids))
    known = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    known |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    source = (ROOT / "scripts/eval-skill-routing.py").read_text()
    known |= set(re.findall(r'^    "([a-z]+:[a-z-]+)":', source, re.M))
    for route in RULES["routes"]:
        assert route["skill"] in known
        for pattern in [*route["any"], *([route["not"]] if "not" in route else [])]:
            re.compile(pattern)


def test_quick_router_table_and_rules_agree():
    assert table_problems(SKILL, RULES) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("failure | `clavain:aleph-debug`", "failure | `clavain:land`"),
        ("failure | `clavain:aleph-debug`", "failure | `clavain:remontoire`"),
        ("failure | `clavain:aleph-debug`", "failure | `clavain:aleph_debug`"),
        ("| Diagnose bug or failure |", "| Diagnose anything |"),
    ],
)
def test_a_changed_table_row_is_caught(old, new):
    assert old in SKILL
    assert table_problems(SKILL.replace(old, new), RULES)


@pytest.mark.parametrize("change", [{"why": " "}, {"rule": "land"}, {"rule": "gone"}])
def test_a_changed_rules_entry_is_caught(change):
    rules = copy.deepcopy(RULES)
    rules["quick_router"]["Diagnose bug or failure"] = {"skill": "aleph-debug", **change}
    assert table_problems(SKILL, rules)


@pytest.mark.parametrize(
    "prompt", ["Fix this typo", "thanks, looks good", "What is a mutex?", "ok do it", ""]
)
def test_small_or_unclear_requests_get_nothing(prompt):
    assert names(prompt) == []


def test_no_false_suggestion_on_routing_eval_negatives():
    negatives = [case["prompt"] for case in CASES if case["expected"] == "none"]
    assert len(negatives) >= 10
    assert [p for p in negatives if names(p)] == []


def test_ask_only_skills_have_no_rule():
    assert not ASK_ONLY & {route["skill"] for route in RULES["routes"]}
    for prompt in ("Correct the spelling in the docs about /correct.",
                   "Please polish the allocator. Don't touch my email."):
        assert names(prompt) == []


@pytest.mark.parametrize(
    "prompt",
    ["Don't land this branch.", "Do not run the quality gates", "Explain it without a sprint status"],
)
def test_a_refusal_is_not_a_request(prompt):
    assert names(prompt) == []


def test_a_refusal_does_not_hide_a_request_in_another_sentence():
    assert names("Don't land this branch. Find the root cause first.") == ["aleph-debug"]


def test_a_rule_never_matches_across_sentences():
    assert names("Show the plugin list. Validate my input.") == []
    assert names("Is the build red?\nThe tests are new. Nothing failed.") == []


def test_same_input_same_output_and_bounded():
    first = names(SECRET)
    assert first == ["aleph-debug"]
    assert all(names(SECRET) == first for _ in range(20))
    assert all(len(names(case["prompt"])) <= RULES["max_suggestions"] for case in CASES)
    assert names("x" * RULES["scan_chars"] + ". Find the root cause") == []


def test_load_rules_rejects_another_schema(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text('{"schema": "other"}')
    with pytest.raises(ValueError):
        skill_rules.load_rules(path)


def run_replay(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/replay-skill-routes.py"), "--root", str(root)],
        text=True, capture_output=True, timeout=60, check=False,
    )


def count(done: subprocess.CompletedProcess[str], label: str) -> int:
    found = re.search(rf"^ *(\d+)  {re.escape(label)}$", done.stdout, re.M)
    return int(found[1]) if found else 0


@pytest.mark.parametrize("style", ["compact", "spaced", "escaped"])
def test_replay_counts_sessions_and_never_prints_text(tmp_path, style):
    entries = [
        {"type": "user", "message": {"content": SECRET}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": "clavain:aleph-debug"}}]}},
    ]
    separators = (",", ":") if style == "compact" else (", ", ": ")
    text = "".join(json.dumps(entry, separators=separators) + "\n" for entry in entries)
    if style == "escaped":
        text = text.replace('"user"', '"u\\u0073er"').replace('"Skill"', '"Sk\\u0069ll"')
    (tmp_path / "s.jsonl").write_text(text)
    done = run_replay(tmp_path)
    assert (done.returncode, done.stderr) == (0, "")
    assert (count(done, "sessions"), count(done, "prompts")) == (1, 1)
    assert count(done, "  of those, rules suggested one of the same skills") == 1
    assert "aleph-debug 1" in done.stdout
    assert "zebra" not in done.stdout


def test_replay_survives_odd_records_and_counts_every_bad_line(tmp_path):
    odd = [
        {"type": "user", "message": {"content": [{"type": "text", "text": None}]}},
        {"type": "user", "message": "zebra"},
        {"type": "user", "message": {"content": [3, "zebra"]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": "zebra"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": ["zebra"]}}]}},
        ["user"],
        {"type": "user", "message": {"content": "Fix this typo"}},
    ]
    lines = [json.dumps(entry) for entry in odd] + ['{"type":"user", zebra', "zebra"]
    (tmp_path / "s.jsonl").write_text("\n".join(lines) + "\n")
    done = run_replay(tmp_path)
    assert (done.returncode, done.stderr) == (0, "")
    assert count(done, "prompts") == 1
    assert count(done, "lines that are not valid JSON, skipped") == 2
    assert "zebra" not in done.stdout
