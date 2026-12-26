"""Structural invariants for the full-stop mode in the land skill and the describe-pr review footer."""

import json
from pathlib import Path

from helpers import parse_frontmatter as _parse_frontmatter


def _read(project_root: Path, relative: str) -> str:
    return (project_root / relative).read_text(encoding="utf-8")


def test_full_stop_skill_is_registered(project_root):
    plugin = json.loads(_read(project_root, ".claude-plugin/plugin.json"))
    assert "./skills/land" in plugin["skills"]
    assert (project_root / "skills/land/SKILL.md").is_file()
    assert (project_root / "skills/land/SKILL-compact.md").is_file()


def test_full_stop_states_hard_limits_and_loop(project_root):
    for relative in ("skills/land/SKILL.md", "skills/land/SKILL-compact.md"):
        text = _read(project_root, relative).lower()
        for needle in (
            "trunk-land",
            "quick-ship",
            "pr-full-stop",
            "never merge",
            "auto-merge",
            "force-push",
            "not draft",
            "watch_pull_request",
            "cross-lab-review",
            "block",
            "decision card",
            "-s read-only",
            "producer-identity",
            "code-review-discipline",
        ):
            assert needle in text, (relative, needle)


def test_land_does_not_name_the_retired_pr_watcher(project_root):
    pages = sorted((project_root / "skills/land").rglob("*.md"))
    assert pages
    named = [str(page.relative_to(project_root)) for page in pages if "sonnerie" in page.read_text(encoding="utf-8").lower()]
    assert named == []


def test_describe_pr_has_review_footer(project_root):
    text = _read(project_root, "commands/describe-pr.md")
    assert "## Review" in text
    for field in ("Rounds:", "Reviewer model:", "Verdicts by round:", "Final verdict:"):
        assert field in text, field
    assert "BLOCK" in text and "none run" in text


def test_land_registers_landed_artifact_without_command_collision(project_root):
    plugin = json.loads(_read(project_root, ".claude-plugin/plugin.json"))
    assert not (project_root / "commands/land.md").exists()
    assert "./commands/land.md" not in plugin["commands"]
    for relative in ("skills/land/SKILL.md", "skills/land/SKILL-compact.md"):
        text = _read(project_root, relative)
        assert 'clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "landed"' in text, relative


def test_same_name_command_and_skill_keep_matching_invocation_policy(project_root):
    """Prevent silent shadowing where a command disables model invocation on a model-invocable skill."""
    commands_dir = project_root / "commands"
    skills_dir = project_root / "skills"
    mismatches = []
    for cmd_path in sorted(commands_dir.glob("*.md")):
        skill_md = skills_dir / cmd_path.stem / "SKILL.md"
        if not skill_md.is_file():
            continue
        cmd_fm, _ = _parse_frontmatter(cmd_path)
        skill_fm, _ = _parse_frontmatter(skill_md)
        cmd_disabled = bool((cmd_fm or {}).get("disable-model-invocation", False))
        skill_disabled = bool((skill_fm or {}).get("disable-model-invocation", False))
        if cmd_disabled != skill_disabled:
            mismatches.append((cmd_path.stem, cmd_disabled, skill_disabled))
    assert mismatches == [], f"command/skill invocation mismatch: {mismatches}"
