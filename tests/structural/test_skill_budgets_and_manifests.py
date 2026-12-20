"""Structural budget, reference-link, and compact-manifest integrity tests for skills."""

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

_REF_LINK_RE = re.compile(r"\]\(\s*(?:\./)?(references/[^)\s#]+)(?:#[^)]*)?\s*\)")
_REL_MD_LINK_RE = re.compile(r"\]\(\s*(?!https?://|mailto:|#)([^)\s#]+\.md)(?:#[^)]*)?\s*\)")


def _all_skill_dirs() -> list[Path]:
    return sorted(
        d for d in SKILLS_DIR.iterdir()
        if d.is_dir() and (d / "SKILL.md").is_file()
    )


ALL_SKILL_DIRS = _all_skill_dirs()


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
def test_trimmed_skill_reference_links_resolve(skill_name: str) -> None:
    """All markdown links to references/ from SKILL.md and relative .md links inside references/ resolve."""
    skill_dir = SKILLS_DIR / skill_name
    skill_md = skill_dir / "SKILL.md"
    ref_links = _REF_LINK_RE.findall(skill_md.read_text(encoding="utf-8"))
    assert ref_links, f"{skill_name}/SKILL.md must link to extracted references/"

    missing = [rel for rel in ref_links if not (skill_dir / rel).is_file()]
    assert not missing, f"{skill_name}/SKILL.md has broken references/ links: {missing}"

    refs_dir = skill_dir / "references"
    assert refs_dir.is_dir(), f"{skill_name}/references/ directory missing"
    broken_internal = []
    for ref_file in sorted(refs_dir.glob("*.md")):
        for target in _REL_MD_LINK_RE.findall(ref_file.read_text(encoding="utf-8")):
            if not (ref_file.parent / target).resolve().is_file():
                broken_internal.append(f"{ref_file.name} -> {target}")
    assert not broken_internal, (
        f"{skill_name}/references/ has broken relative markdown links: {broken_internal}"
    )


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
    assert not offenders, f"Skills over 16K budget:\n" + "\n".join(offenders)
