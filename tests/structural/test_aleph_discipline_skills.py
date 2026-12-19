"""Structural & hygiene tests for Wave S1 Aleph* core discipline skills."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SKILLS_DIR = REPO_ROOT / "skills"

ALEPH_WAVE_S1 = {
    "aleph-verify": {
        "supersedes": ["intertest:verification-before-completion"],
        "required_refs": [],
        "must_mention": ["NO COMPLETION CLAIMS WITHOUT FRESH VERIFICATION EVIDENCE", "fleet-policy.yaml"],
    },
    "aleph-tdd": {
        "supersedes": ["intertest:test-driven-development"],
        "required_refs": ["references/examples-and-troubleshooting.md", "references/writing-good-tests.md"],
        "must_mention": ["clavain:aleph-verify", "clavain:aleph-debug"],
    },
    "aleph-debug": {
        "supersedes": ["intertest:systematic-debugging"],
        "required_refs": [
            "references/investigation-notebook.md",
            "references/root-cause-tracing.md",
            "references/defense-in-depth.md",
            "references/condition-based-waiting.md",
            "references/find-polluter.sh",
        ],
        "must_mention": ["NO FIXES WITHOUT ROOT CAUSE INVESTIGATION FIRST", "DEBUG-TEMP:", "clavain:aleph-tdd", "clavain:aleph-verify"],
    },
    "aleph-beads": {
        "supersedes": [
            "interphase:beads-workflow",
            "interlock:coordination-protocol",
            "interlock:conflict-recovery",
        ],
        "required_refs": [
            "references/cli-reference.md",
            "references/file-coordination.md",
            "references/troubleshooting.md",
        ],
        "must_mention": ["--actor", "--claim", "clavain:aleph-verify", "clavain:land"],
    },
}

MAX_SKILL_BYTES = 6144
MAX_COMPACT_BYTES = 2048
FORBIDDEN_PATTERNS = [
    re.compile(r"/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|/root/"),
    re.compile(r"\bgpt-6\.2\b|\bgpt-5(?:\.\d+)?\b", re.IGNORECASE),
    re.compile(r"\bfile-todos\b|\blanding-a-change\b|\bdispatching-parallel-agents\b"),
]


@pytest.mark.parametrize("skill_name", sorted(ALEPH_WAVE_S1))
def test_aleph_skill_budgets_and_structure(skill_name: str) -> None:
    sdir = SKILLS_DIR / skill_name
    skill_md = sdir / "SKILL.md"
    compact_md = sdir / "SKILL-compact.md"
    assert skill_md.is_file(), f"missing {skill_md}"
    assert compact_md.is_file(), f"missing {compact_md}"

    skill_bytes = skill_md.stat().st_size
    compact_bytes = compact_md.stat().st_size
    assert skill_bytes <= MAX_SKILL_BYTES, (
        f"{skill_name}/SKILL.md is {skill_bytes}B (budget <= {MAX_SKILL_BYTES}B)"
    )
    assert compact_bytes <= MAX_COMPACT_BYTES, (
        f"{skill_name}/SKILL-compact.md is {compact_bytes}B (budget <= {MAX_COMPACT_BYTES}B)"
    )

    spec = ALEPH_WAVE_S1[skill_name]
    for rel in spec["required_refs"]:
        assert (sdir / rel).is_file(), f"{skill_name} missing required reference {rel}"

    text = skill_md.read_text(encoding="utf-8")
    for legacy in spec["supersedes"]:
        assert legacy in text, f"{skill_name}/SKILL.md must record legacy supersession of {legacy}"
    for phrase in spec["must_mention"]:
        assert phrase in text, f"{skill_name}/SKILL.md missing required guidance {phrase!r}"


@pytest.mark.parametrize("skill_name", sorted(ALEPH_WAVE_S1))
def test_aleph_skill_public_hygiene(skill_name: str) -> None:
    sdir = SKILLS_DIR / skill_name
    for path in sorted(sdir.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat in FORBIDDEN_PATTERNS:
            m = pat.search(text)
            assert m is None, (
                f"{path.relative_to(REPO_ROOT)} contains forbidden pattern {m.group(0)!r}"
            )


def test_aleph_skills_registered_in_plugin_manifest_and_router() -> None:
    pj = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    listed = set(pj.get("skills", []))
    router_text = (SKILLS_DIR / "using-clavain" / "SKILL.md").read_text(encoding="utf-8")
    for skill_name in sorted(ALEPH_WAVE_S1):
        assert f"./skills/{skill_name}" in listed, f"{skill_name} missing from plugin.json"
        assert f"clavain:{skill_name}" in router_text, f"clavain:{skill_name} missing from using-clavain router"
