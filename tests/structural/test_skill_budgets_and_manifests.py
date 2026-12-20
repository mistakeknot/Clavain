"""Structural budget, reference-link, anchor, and compact-manifest integrity tests."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = REPO_ROOT / "skills"

# clavain-doctor.sh runs `skill_check_budget "$skills_dir" 16000 32000`, which
# warns when any SKILL.md exceeds 16,000 bytes. Enforcing <= 16,000 bytes also
# guarantees every skill stays strictly under 16,384 bytes (16 KiB).
DOCTOR_SKILL_BUDGET_BYTES = 16_000
HARD_SKILL_BUDGET_BYTES = 16_384
TRIMMED_SKILL_BUDGET_BYTES = 10_240
TRIMMED_SKILLS = ("delegate-work", "executing-plans", "land")

_FENCE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*$", re.MULTILINE)
_MD_LINK_RE = re.compile(r"\]\(\s*(?!https?://|mailto:)([^)\s]+)\s*\)")
_REF_PATH_RE = re.compile(r"(?:^|[\s(`\"'])(?:\./)?(references/[A-Za-z0-9._/-]+\.md)(?:#[A-Za-z0-9._-]+)?")
_COMPACT_REF_LIST_RE = re.compile(r"`references/`\s*\(([^)]+)\)")


def _all_skill_dirs() -> list[Path]:
    return sorted(
        d for d in SKILLS_DIR.iterdir()
        if d.is_dir() and (d / "SKILL.md").is_file()
    )


ALL_SKILL_DIRS = _all_skill_dirs()


def _gfm_slug(heading: str) -> str:
    """GitHub-flavored Markdown heading slug."""
    text = re.sub(r"`([^`]*)`", r"\1", heading)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.strip().lower()
    # Strip punctuation except ASCII letters, digits, spaces, hyphens, underscores.
    text = re.sub(r"[^\w\s-]", "", text)
    return text.replace(" ", "-")


def _heading_anchors(path: Path) -> set[str]:
    """Return all valid GFM heading anchors in a markdown file, skipping code fences."""
    stripped = _FENCE_BLOCK_RE.sub("", path.read_text(encoding="utf-8"))
    counts: dict[str, int] = {}
    anchors: set[str] = set()
    for raw in _HEADING_RE.findall(stripped):
        base = _gfm_slug(raw)
        if not base:
            continue
        idx = counts.get(base, 0)
        anchors.add(base if idx == 0 else f"{base}-{idx}")
        counts[base] = idx + 1
    return anchors


def _broken_links_and_anchors(doc: Path) -> list[str]:
    """Check all relative links and #anchors in a markdown file (outside code fences)."""
    stripped = _FENCE_BLOCK_RE.sub("", doc.read_text(encoding="utf-8"))
    broken: list[str] = []
    anchor_cache: dict[Path, set[str]] = {}

    for raw_target in _MD_LINK_RE.findall(stripped):
        if raw_target.startswith("#"):
            target_path = doc.resolve()
            anchor = raw_target[1:]
        else:
            file_part, _, anchor = raw_target.partition("#")
            target_path = (doc.parent / file_part).resolve()
            if not target_path.is_file():
                broken.append(f"{doc.name}: missing target {raw_target!r}")
                continue
        if anchor:
            if target_path not in anchor_cache:
                anchor_cache[target_path] = _heading_anchors(target_path)
            if anchor not in anchor_cache[target_path]:
                broken.append(f"{doc.name}: missing anchor {raw_target!r}")
    return broken


def _broken_compact_references(skill_dir: Path) -> list[str]:
    """Verify every reference filename named in SKILL-compact.md exists on disk."""
    compact = skill_dir / "SKILL-compact.md"
    if not compact.is_file():
        return [f"{skill_dir.name}: missing SKILL-compact.md"]
    text = compact.read_text(encoding="utf-8")
    broken: list[str] = []
    for rel in _REF_PATH_RE.findall(text):
        if not (skill_dir / rel).is_file():
            broken.append(f"SKILL-compact.md: missing {rel!r}")
    for group in _COMPACT_REF_LIST_RE.findall(text):
        for fname in re.findall(r"`([A-Za-z0-9._-]+\.md)`", group):
            if not (skill_dir / "references" / fname).is_file():
                broken.append(f"SKILL-compact.md: missing 'references/{fname}'")
    broken.extend(_broken_links_and_anchors(compact))
    return broken


@pytest.mark.parametrize("skill_dir", ALL_SKILL_DIRS, ids=lambda p: p.name)
def test_every_skill_md_is_under_16k_budget(skill_dir: Path) -> None:
    """Every skills/*/SKILL.md stays strictly under 16 KiB and within doctor's 16,000 B cap."""
    skill_md = skill_dir / "SKILL.md"
    size = skill_md.stat().st_size
    assert size < HARD_SKILL_BUDGET_BYTES, (
        f"{skill_dir.name}/SKILL.md is {size} B (must be < {HARD_SKILL_BUDGET_BYTES} B)"
    )
    assert size <= DOCTOR_SKILL_BUDGET_BYTES, (
        f"{skill_dir.name}/SKILL.md is {size} B (exceeds clavain-doctor 16K budget {DOCTOR_SKILL_BUDGET_BYTES} B)"
    )


@pytest.mark.parametrize("skill_name", TRIMMED_SKILLS)
def test_trimmed_skills_are_within_10k_budget(skill_name: str) -> None:
    """delegate-work, executing-plans, and land each stay <= 10,240 bytes."""
    skill_md = SKILLS_DIR / skill_name / "SKILL.md"
    size = skill_md.stat().st_size
    assert size <= TRIMMED_SKILL_BUDGET_BYTES, (
        f"{skill_name}/SKILL.md is {size} B (target <= {TRIMMED_SKILL_BUDGET_BYTES} B)"
    )


@pytest.mark.parametrize("skill_name", TRIMMED_SKILLS)
def test_trimmed_skill_links_anchors_and_compact_refs_resolve(skill_name: str) -> None:
    """All relative markdown links, #anchors, and compact references resolve cleanly."""
    skill_dir = SKILLS_DIR / skill_name
    skill_md = skill_dir / "SKILL.md"
    refs_dir = skill_dir / "references"
    assert refs_dir.is_dir(), f"{skill_name}/references/ directory missing"

    ref_links = _REF_PATH_RE.findall(skill_md.read_text(encoding="utf-8"))
    assert ref_links, f"{skill_name}/SKILL.md must link to extracted references/"

    broken: list[str] = []
    broken.extend(_broken_links_and_anchors(skill_md))
    for ref_file in sorted(refs_dir.glob("*.md")):
        broken.extend(_broken_links_and_anchors(ref_file))
    broken.extend(_broken_compact_references(skill_dir))

    assert not broken, f"{skill_name} has broken links/anchors/refs:\n" + "\n".join(broken)


def test_link_and_anchor_checks_catch_planted_mutations(tmp_path: Path) -> None:
    """Rejection controls: broken #anchor, non-references link, and missing compact ref are caught."""
    skill_dir = tmp_path / "demo"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "references" / "ok.md").write_text("# Real Heading\n\nBody.\n", encoding="utf-8")
    (skill_dir / "SKILL.md").write_text(
        "# Top\n\n"
        "[good](references/ok.md#real-heading)\n"
        "[bad-anchor](references/ok.md#nonexistent-anchor)\n"
        "[bad-self](#missing-local)\n"
        "[bad-sibling](implementer-prompt.md)\n",
        encoding="utf-8",
    )
    (skill_dir / "SKILL-compact.md").write_text(
        "Read `references/missing.md` and `references/` (`ghost.md`).\n",
        encoding="utf-8",
    )

    skill_errors = _broken_links_and_anchors(skill_dir / "SKILL.md")
    assert any("nonexistent-anchor" in e for e in skill_errors), skill_errors
    assert any("missing-local" in e for e in skill_errors), skill_errors
    assert any("implementer-prompt.md" in e for e in skill_errors), skill_errors
    assert not any("real-heading" in e for e in skill_errors), skill_errors

    compact_errors = _broken_compact_references(skill_dir)
    assert any("references/missing.md" in e for e in compact_errors), compact_errors
    assert any("references/ghost.md" in e for e in compact_errors), compact_errors


@pytest.mark.parametrize("skill_name", TRIMMED_SKILLS)
def test_trimmed_skill_compact_manifest_matches_skill_md_sha256(skill_name: str) -> None:
    """Each trimmed skill's .skill-compact-manifest.json matches the exact SHA-256 of its SKILL.md."""
    skill_dir = SKILLS_DIR / skill_name
    skill_md = skill_dir / "SKILL.md"
    compact_md = skill_dir / "SKILL-compact.md"
    manifest_path = skill_dir / ".skill-compact-manifest.json"

    assert compact_md.is_file(), f"{skill_name}/SKILL-compact.md missing"
    assert manifest_path.is_file(), f"{skill_name}/.skill-compact-manifest.json missing"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual_sha = hashlib.sha256(skill_md.read_bytes()).hexdigest()
    assert manifest.get("SKILL.md") == actual_sha, (
        f"{skill_name}/.skill-compact-manifest.json is stale: "
        f"recorded {manifest.get('SKILL.md')!r}, actual {actual_sha!r}"
    )


def test_doctor_skill_check_budget_reports_zero_over_16k() -> None:
    """hooks/lib.sh skill_check_budget passes with 0 WARN and 0 ERROR across skills/."""
    lib_sh = REPO_ROOT / "hooks" / "lib.sh"
    proc = subprocess.run(
        ["bash", "-c", 'source "$1" && skill_check_budget "$2" 16000 32000', "_", str(lib_sh), str(SKILLS_DIR)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"skill_check_budget exited {proc.returncode}:\n{proc.stdout}\n{proc.stderr}"
    offenders = [line for line in proc.stdout.splitlines() if line.startswith(("WARN", "ERROR"))]
    assert not offenders, "Skills over 16K budget:\n" + "\n".join(offenders)
