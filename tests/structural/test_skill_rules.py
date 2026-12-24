"""Contracts for the rules-first skill router and its observe-only hook call."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from clavain_selector import skill_rules  # noqa: E402

RULES = skill_rules.load_rules()
EVERYTHING = frozenset(route["skill"] for route in RULES["routes"])
CASES = json.loads((ROOT / "tests/evals/skill-routing.json").read_text())
SECRET = "Track down the root cause of the zebra-quartz crash in /srv/private/ledger.py"


def names(prompt: str, installed=EVERYTHING) -> list[str]:
    return [p.skill for p in skill_rules.suggest(prompt, installed, RULES)]


def hook(tmp_path: Path, payload: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("CLAVAIN_")}
    return subprocess.run(
        [str(ROOT / "hooks/context-gateway.sh")],
        input=payload, text=True, capture_output=True, timeout=30, check=False,
        env={**clean, "HOME": str(tmp_path), "CLAVAIN_CONTEXT_GATEWAY_MODE": "off", **env},
    )


def test_rules_are_valid_and_off_by_default():
    assert RULES["mode"] == "off"
    ids = [route["id"] for route in RULES["routes"]]
    assert len(ids) == len(set(ids))
    for route in RULES["routes"]:
        for pattern in [*route["any"], *([route["not"]] if "not" in route else [])]:
            re.compile(pattern)


def test_clavain_targets_exist():
    own = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    own |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    assert {s for s in EVERYTHING if ":" not in s} <= own


def test_quick_router_table_and_rules_stay_in_step():
    text = (ROOT / "skills/using-clavain/SKILL.md").read_text()
    table = [line for line in text.splitlines() if line.startswith("| ") and "`" in line]
    primaries = {
        found[1].removeprefix("clavain:")
        for line in table
        if (found := re.search(r"`/?([a-z][a-z0-9:-]+)`", line.split("|")[2]))
    }
    assert len(primaries) >= 15
    assert not primaries - EVERYTHING - set(RULES["model_choice"])
    assert not EVERYTHING & set(RULES["model_choice"])


@pytest.mark.parametrize(
    "prompt", ["Fix this typo", "thanks, looks good", "What is a mutex?", "ok do it", ""]
)
def test_small_or_unclear_requests_get_nothing(prompt):
    assert names(prompt) == []


def test_no_false_suggestion_on_routing_eval_negatives():
    negatives = [case["prompt"] for case in CASES if case["expected"] == "none"]
    assert len(negatives) >= 10
    assert [p for p in negatives if names(p)] == []


def test_uninstalled_skill_is_never_suggested():
    prompt = "Do deep research on sandboxing papers"
    assert names(prompt) == ["interflux:aleph-research"]
    assert names(prompt, EVERYTHING - {"interflux:aleph-research"}) == []
    assert names("run /not-a-skill now") == []


def test_named_skill_comes_first():
    assert names("The build is failing, use /land when ready")[0] == "land"
    assert names("interflux:aleph-peer please")[0] == "interflux:aleph-peer"


@pytest.mark.parametrize(
    "prompt",
    [
        "Review this design and decide what to do",
        "The agent made a mistake in the parser",
        "Polish the internal handoff memo",
        "Write an email parser",
    ],
)
def test_explicit_only_skills_need_a_direct_request(prompt):
    assert not set(names(prompt)) & set(RULES["explicit_only"])


def test_explicit_only_skills_answer_a_direct_request():
    assert names("grill me on this plan")[0] == "grill-me"


def test_same_input_same_output_and_bounded():
    first = names(SECRET)
    assert first == ["aleph-debug"]
    assert all(names(SECRET) == first for _ in range(20))
    assert all(len(names(case["prompt"])) <= RULES["max_suggestions"] for case in CASES)
    assert names("x" * RULES["scan_chars"] + " find the root cause") == []


def test_companions_come_from_the_claude_manifest(tmp_path):
    base = tmp_path / "plug"
    (base / "skills" / "demo").mkdir(parents=True)
    (base / "skills" / "demo" / "SKILL.md").write_text("x")
    manifest = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"plugins": {"acme@market": [{"installPath": str(base)}]}}))
    assert "acme:demo" in skill_rules.installed_skills("claude", tmp_path)
    assert "acme:demo" not in skill_rules.installed_skills("codex", tmp_path)
    manifest.write_text("not json")
    assert "land" in skill_rules.installed_skills("claude", tmp_path)


def test_hook_writes_nothing_by_default(tmp_path):
    done = hook(tmp_path, json.dumps({"prompt": SECRET, "session_id": "abc"}))
    assert (done.returncode, done.stdout) == (0, "")
    assert not (tmp_path / ".clavain" / "skill-routes.jsonl").exists()


def test_hook_observes_without_changing_the_prompt_or_logging_it(tmp_path):
    done = hook(
        tmp_path,
        json.dumps({"prompt": SECRET, "session_id": "abc", "cwd": str(tmp_path)}),
        CLAVAIN_SKILL_ROUTES="observe",
    )
    assert (done.returncode, done.stdout) == (0, "")
    log = tmp_path / ".clavain" / "skill-routes.jsonl"
    raw = log.read_text()
    record = json.loads(raw)
    assert set(record) == {"ts", "session", "harness", "skills", "rules", "ms"}
    assert record["skills"] == ["aleph-debug"]
    for leaked in ("zebra", "quartz", "ledger", "srv", "abc", str(tmp_path)):
        assert leaked not in raw
    assert log.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("payload", ["", "not json", "[]", '{"prompt": 5}'])
def test_hook_fails_open_on_bad_input(tmp_path, payload):
    done = hook(tmp_path, payload, CLAVAIN_SKILL_ROUTES="observe")
    assert (done.returncode, done.stdout) == (0, "")


def test_hook_fails_open_when_the_log_cannot_be_written(tmp_path):
    (tmp_path / ".clavain").write_text("a file, not a directory")
    done = hook(tmp_path, json.dumps({"prompt": SECRET}), CLAVAIN_SKILL_ROUTES="observe")
    assert (done.returncode, done.stdout) == (0, "")


def test_replay_prints_counts_and_never_text(tmp_path):
    session = tmp_path / "s.jsonl"
    session.write_text(
        json.dumps({"type": "user", "message": {"content": SECRET}}, separators=(",", ":")) + "\n"
        + json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": "clavain:aleph-debug"}}]}},
            separators=(",", ":")) + "\n"
    )
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/replay-skill-routes.py"), "--root", str(tmp_path)],
        text=True, capture_output=True, timeout=60, check=True,
    )
    assert "1  sessions" in done.stdout and "aleph-debug 1" in done.stdout
    assert "zebra" not in done.stdout + done.stderr
    assert re.search(r"1 +of those, rules suggested one of the same", done.stdout)
