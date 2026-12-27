"""Retired companions stay out of the install lists and out of the text agents follow."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RETIRED = {
    "interpath", "intertest", "interpeer", "intersynth", "intercraft", "intercheck",
    "interlock", "interdeep", "intermonk", "intermap", "intertrace", "intertrust",
    "interpub", "tldr-swinton", "tuivision",
}

# `interpeer:x`, `/interpath:roadmap`, `tldr-swinton:x`; not `/pollard:interpeer`.
# Their skills are caught by bare name too.
SKILLS = "tldrs-agent-workflow|test-driven-development|verification-before-completion|systematic-debugging"
POINTER = re.compile(
    r"(?<![\w:-])(?:%s):[a-z*]|(?<![\w:-])(?:%s)\b|\bTUI ?Vision\b" % ("|".join(sorted(RETIRED)), SKILLS), re.I
)


def _name(entry) -> str:
    return (entry if isinstance(entry, str) else entry["source"]).split("@")[0]


def _rig() -> dict:
    return json.loads((ROOT / "agent-rig.json").read_text())["plugins"]


def _pointers(text: str) -> list[str]:
    # "supersedes intertest:..." tells agents that know an old name where it went.
    name = r"`?[a-z-]+:[a-z-]+`?"
    text = re.sub(rf"(?i)(?:supersedes|replaces) {name}(?:,? (?:and )?{name})*", "", text)
    return POINTER.findall(text)


def test_agent_rig_lists_no_retired_companion() -> None:
    rig = _rig()
    listed = {_name(e) for key in ("recommended", "optional", "required") for e in rig.get(key, [])}
    for entries in rig["profiles"].values():
        assert entries, "every profile keeps at least one companion"
        listed |= {_name(e) for e in entries}
    assert "pollard" in listed
    assert not listed & RETIRED


def test_update_checker_lists_no_retired_companion() -> None:
    updates = (ROOT / "scripts" / "check-install-updates.sh").read_text().split()
    assert "interdoc" in updates and not set(updates) & RETIRED


def test_configs_name_no_retired_companion() -> None:
    fleet = yaml.safe_load((ROOT / "config/fleet-registry.yaml").read_text())["agents"]
    assert not {a["source"] for a in fleet.values()} & RETIRED
    spawned = [a.get("runtime", {}).get("subagent_type") or "" for a in fleet.values()]
    assert not {s.split(":")[0] for s in spawned} & RETIRED
    spec = yaml.safe_load((ROOT / "config/agency-spec.yaml").read_text())
    assert not set(spec["companions"]) & RETIRED
    tools = (ROOT / "config/tool-composition.yaml").read_text()
    assert not set(re.findall(r"[a-z][a-z-]+", tools)) & RETIRED


def test_every_required_capability_still_has_a_companion() -> None:
    spec = yaml.safe_load((ROOT / "config/agency-spec.yaml").read_text())
    provided = {c for comp in spec["companions"].values() for c in comp["provides"]}
    needed: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "capabilities" and isinstance(value, list):
                    needed.update(value)
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec["stages"])
    assert "test_discipline" in needed
    assert not needed - provided


def test_text_agents_follow_names_no_retired_companion() -> None:
    hits = {}
    # docs/reference and docs/canon hold the guides that commands send agents to.
    for folder in ("commands", "skills", "agents", "docs/reference", "docs/canon"):
        for path in sorted((ROOT / folder).rglob("*")):
            rel = path.relative_to(ROOT).as_posix()
            if path.suffix not in {".md", ".tmpl"}:
                continue
            if found := _pointers(path.read_text()):
                hits[rel] = found
    assert not hits


def test_agents_get_no_reservation_commands() -> None:
    # Hand-written reservations let two agents hold one file. The skill gives each agent
    # its own worktree, or lets one edit at a time; only orchestrate.py reserves files.
    folder = ROOT / "skills/aleph-beads"
    for path in sorted(folder.rglob("*.md")):
        text = path.read_text()
        assert not re.search(r"(?i)ic coordination|file-coordination|reservation", text), path.name
    for name in ("SKILL.md", "SKILL-compact.md"):
        assert re.search(r"(?i)only one edits at a time", (folder / name).read_text()), name


def test_parallel_runs_split_the_files_first() -> None:
    # The rule above excepts a coordinator's parallel run because it splits the files.
    for rel, words in {
        "commands/campaign.md": "files don't overlap",
        "commands/resolve.md": "Items that touch the same file aren't independent",
        "skills/executing-plans/references/execution-modes.md": "Tasks that touch the same file aren't independent",
        "skills/executing-plans/references/parallel-agents-and-burn.md": "agents would edit the same files",
        "skills/delegate-work/references/backends-and-modes.md": "If two tasks touch the same file, combine",
        "skills/delegate-work/SKILL.md": "remove file overlaps",
    }.items():
        assert words in (ROOT / rel).read_text(), rel


def test_pointer_check_catches_planted_names() -> None:
    for text in ("Run `/interpath:roadmap`.", "`interdeep:deep-research`", "use tldrs-agent-workflow", "use TUI Vision", "run `/interpath:cuj` for each flow",
                 "- Use `test-driven-development` skill", "load `verification-before-completion`",
                 "Replaces `intertest:x`. Run `interpath:prd`.", "supersedes `interlock:x`, then run `interlock:y`"):
        assert _pointers(text)
    for text in ("`/pollard:interpeer` reviews", "x; supersedes intertest:systematic-debugging.",
                 "Replaces `intertest:systematic-debugging`.",
                 "supersedes `interphase:x`, `interlock:y`, and `interlock:z`."):
        assert not _pointers(text)


def test_running_parts_name_neither_interlock_nor_interpath() -> None:
    files = [
        "hooks/lib.sh", "scripts/clavain-doctor.sh", "scripts/orchestrate.py",
        "scripts/nested-repo-freshness.sh", "commands/clavain-doctor.md", "commands/clavain-status.md",
        *(p.relative_to(ROOT).as_posix() for p in (ROOT / "skills/aleph-beads").rglob("*.md")),
    ]
    for rel in files:
        text = re.sub(r"(?i)supersedes [^\n]*", "", (ROOT / rel).read_text())
        assert not re.search(r"(?i)interlock|interpath", text), rel
