"""Structural & planted-inversion tests for W5 stale pointers, aleph-verify hardening,
and independent-CI / worktree-safety references."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
COMMANDS_DIR = REPO_ROOT / "commands"

MAX_SKILL_BYTES = 6144
MAX_COMPACT_BYTES = 2048

MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s#]+)(?:#[^)]*)?\)")

RETIRED_POINTERS = (
    "test-driven-development",
    "verification-before-completion",
    "systematic-debugging",
    "interscribe:interscribe",
    "interwatch:doc-watch",
)

# Assemble internal hygiene needles dynamically so this test file stays clean.
HYGIENE_PATTERNS = (
    ("private_hostname", re.compile(r"\b" + "zk" + r"lw\b", re.IGNORECASE)),
    ("home_path", re.compile(r"/" + "ho" + r"me/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|/root/")),
    ("tracker_id", re.compile(r"\b" + "m" + r"k-[a-z0-9]{3,}\b", re.IGNORECASE)),
)


def _stale_pointer_violations(text: str) -> list[str]:
    lower = text.lower()
    return [needle for needle in RETIRED_POINTERS if needle in lower]


def _hygiene_violations(text: str) -> list[str]:
    hits: list[str] = []
    for label, pat in HYGIENE_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(f"{label}:{m.group(0)}")
    return hits


def _verify_execution_integrity_violations(text: str) -> list[str]:
    """Validate that aleph-verify enforces piped exit-code masking AND test-env isolation."""
    lower = text.lower()
    violations: list[str] = []

    if not re.search(
        r"never\s+trust\s+exit\s+code\s+`?0`?\s+from\s+a\s+piped\s+command",
        lower,
    ):
        violations.append("missing prohibition against trusting exit 0 from a piped command")

    if "set -o pipefail" not in lower or "pipestatus[0]" not in lower:
        violations.append("missing set -o pipefail / PIPESTATUS[0] requirement")

    if not re.search(
        r"(?:reading|read)\s+the\s+runner'?s\s+(?:actual\s+)?printed\s+pass/fail\s+summary\s+line",
        lower,
    ) or "0 failed" not in lower or "0 errors" not in lower:
        violations.append("missing printed pass/fail summary line (0 failed, 0 errors) requirement")

    if not re.search(
        r"declared\s+project\s+dependencies\s+and\s+isolated\s+temp\s+state",
        lower,
    ):
        violations.append("missing declared project dependencies + isolated temp state requirement")

    if not re.search(
        r"(?:never\s+rely\s+on|never|not)\s+leaked\s+user-site\s+packages",
        lower,
    ) or "shared fixture caches" not in lower or "leftover" not in lower:
        violations.append(
            "missing rejection of leaked user-site packages, shared fixture caches, and leftover prior-run state"
        )

    return violations


def _independent_ci_onboarding_violations(text: str) -> list[str]:
    lower = text.lower()
    violations: list[str] = []

    if "immutable" not in lower or "repository id" not in lower or not re.search(
        r"never\s+by\s+a\s+mutable\s+local\s+directory\s+name", lower
    ):
        violations.append("missing immutable repository ID rule")

    if "declared manifests" not in lower or not re.search(
        r"never\s+rely\s+on\s+ambient\s+user-site\s+packages", lower
    ):
        violations.append("missing manifest-derived baseline checks / no ambient user-site packages rule")

    if not re.search(
        r"require\s+\*\*two\*\*\s+independent\s+successful\s+executions[\s\S]{0,120}"
        r"fresh\s+isolated\s+guests[\s\S]{0,80}exact\s+same\s+commit\s+sha",
        lower,
    ) or "does not count" not in lower:
        violations.append("missing two independent fresh-guest passes at exact same commit SHA rule")

    if not re.search(
        r"preserve\s+all\s+ci/test\s+results\s+and\s+evidence\s+intact", lower
    ) or "cleanup fails" not in lower:
        violations.append("missing evidence preservation on cleanup failure rule")

    if "doc-only" not in lower or "no-applicable-automation" not in lower:
        violations.append("missing explicit doc-only (no-applicable-automation) disposition")

    if not re.search(r"never\s+weaken\s+tests\s+to\s+get\s+green", lower):
        violations.append("missing prohibition on weakening tests to get green")

    return violations


def _worktree_safety_violations(text: str) -> list[str]:
    lower = text.lower()
    violations: list[str] = []

    if "bd where" not in lower or "bd doctor" not in lower or not re.search(
        r"never\s+silently\s+initialize\s+a\s+duplicate\s+nested\s+tracker", lower
    ) or "schema skew" not in lower:
        violations.append("missing explicit tracker binding/schema diagnosis & no duplicate nested tracker rule")

    if "git ls-remote" not in lower or "branch.<name>.remote" not in lower or "branch.<name>.merge" not in lower:
        violations.append("missing push success vs local tracking-config diagnosis")

    if "git status --porcelain" not in lower or "git log @{u}..head" not in lower or "origin/main" not in lower:
        violations.append("missing clean working tree + unpushed commit/ancestry checks before worktree removal")

    if "git stash list" not in lower or "preserve the worktree intact" not in lower:
        violations.append("missing stash check or fail-safe preservation of dirty/unverified worktree")

    return violations


# --- 1. Stale pointer cleanup & routing updates ---

POINTER_CLEAN_FILES = (
    COMMANDS_DIR / "tdd.md",
    COMMANDS_DIR / "verify.md",
    COMMANDS_DIR / "repro-first-debugging.md",
    SKILLS_DIR / "using-clavain" / "SKILL.md",
    SKILLS_DIR / "using-clavain" / "references" / "routing-tables.md",
)


@pytest.mark.parametrize(
    "path", POINTER_CLEAN_FILES, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_no_retired_skill_pointers_in_commands_or_router(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    stale = _stale_pointer_violations(text)
    assert not stale, f"{path.relative_to(REPO_ROOT)} still references retired pointers: {stale}"


def test_stale_pointer_guard_catches_planted_regressions() -> None:
    for retired in RETIRED_POINTERS:
        assert retired in _stale_pointer_violations(f"Invoke {retired} here")


def test_commands_point_to_aleph_discipline_skills() -> None:
    tdd = (COMMANDS_DIR / "tdd.md").read_text(encoding="utf-8")
    assert "allowed-tools: Skill(clavain:aleph-tdd)" in tdd
    assert "clavain:aleph-tdd" in tdd

    verify = (COMMANDS_DIR / "verify.md").read_text(encoding="utf-8")
    assert "allowed-tools: Skill(clavain:aleph-verify)" in verify
    assert "clavain:aleph-verify" in verify

    debug = (COMMANDS_DIR / "repro-first-debugging.md").read_text(encoding="utf-8")
    assert "clavain:aleph-debug" in debug


def test_using_clavain_router_and_tables_cover_updated_routes() -> None:
    router = (SKILLS_DIR / "using-clavain" / "SKILL.md").read_text(encoding="utf-8")
    tables = (SKILLS_DIR / "using-clavain" / "references" / "routing-tables.md").read_text(
        encoding="utf-8"
    )
    for label, text in (("using-clavain/SKILL.md", router), ("routing-tables.md", tables)):
        lower = text.lower()
        for required in (
            "interwatch:aleph-docs",
            "clavain:gardener",
            "opt-in fleet cve",
            "interlab:aleph-lab",
            "`profile` mode",
            "experiment loop",
            "interflux:pollard-brief",
            "interflux:aleph-flux",
        ):
            assert required in lower, f"{label} missing expected routing token {required!r}"


# --- 2. aleph-verify execution integrity + planted-inversion negative controls ---

@pytest.mark.parametrize(
    "rel",
    ("skills/aleph-verify/SKILL.md", "skills/aleph-verify/SKILL-compact.md"),
)
def test_aleph_verify_enforces_pipefail_and_isolation(rel: str) -> None:
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    violations = _verify_execution_integrity_violations(text)
    assert not violations, f"{rel} execution integrity gaps: {violations}"


@pytest.mark.parametrize(
    "rel",
    ("skills/aleph-verify/SKILL.md", "skills/aleph-verify/SKILL-compact.md"),
)
def test_aleph_verify_planted_inversions_fail(rel: str) -> None:
    """Negative controls: weakening piped-exit or isolation language on the real files must fail."""
    real = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert _verify_execution_integrity_violations(real) == []

    # Inversion 1: allow trusting piped exit 0
    inv_pipe = real.replace("Never trust exit", "Trust exit")
    assert inv_pipe != real
    assert _verify_execution_integrity_violations(inv_pipe)

    # Inversion 2: drop pipefail check
    inv_pipefail = real.replace("set -o pipefail", "set -e")
    assert inv_pipefail != real
    assert _verify_execution_integrity_violations(inv_pipefail)

    # Inversion 3: drop summary counts
    inv_summary = real.replace("0 failed", "exit ok")
    assert inv_summary != real
    assert _verify_execution_integrity_violations(inv_summary)

    # Inversion 4: weaken test-environment isolation to allow user-site packages
    inv_iso = re.sub(
        r"(never rely on|never|not)\s+leaked user-site packages",
        "may use leaked user-site packages",
        real,
        flags=re.IGNORECASE,
    )
    assert inv_iso != real
    assert _verify_execution_integrity_violations(inv_iso)


# --- 3 & 4. New references: coverage, planted inversions, link resolution, budgets, hygiene ---

def test_independent_ci_onboarding_reference_and_planted_inversions() -> None:
    ref = SKILLS_DIR / "project-onboard" / "references" / "independent-ci-onboarding.md"
    assert ref.is_file()
    size = ref.stat().st_size
    assert 2500 <= size <= 3600, f"independent-ci-onboarding.md size {size}B outside ~2.5-3.5KB target"

    text = ref.read_text(encoding="utf-8")
    assert _independent_ci_onboarding_violations(text) == []
    assert _hygiene_violations(text) == []

    # Planted inversions
    for mutated in (
        text.replace("**two** independent successful executions", "**one** successful execution"),
        text.replace("exact same commit SHA", "any recent commit SHA"),
        text.replace("Never rely on ambient user-site packages", "May rely on ambient user-site packages"),
        text.replace("preserve all CI/test results and evidence intact", "discard results if cleanup fails"),
        text.replace("Never weaken tests to get green", "Weaken flaky tests to get green"),
        text.replace("no-applicable-automation", "placeholder-green"),
    ):
        assert mutated != text
        assert _independent_ci_onboarding_violations(mutated)


def test_worktree_safety_reference_and_planted_inversions() -> None:
    ref = SKILLS_DIR / "aleph-beads" / "references" / "worktree-safety.md"
    assert ref.is_file()
    size = ref.stat().st_size
    assert 2000 <= size <= 3100, f"worktree-safety.md size {size}B outside ~2-3KB target"

    text = ref.read_text(encoding="utf-8")
    assert _worktree_safety_violations(text) == []
    assert _hygiene_violations(text) == []

    # Planted inversions
    for mutated in (
        text.replace("Never silently initialize a duplicate nested tracker", "Run bd init automatically"),
        text.replace("git ls-remote", "git push --force"),
        text.replace("git status --porcelain", "skip status check"),
        text.replace("git stash list", "ignore stashes"),
        text.replace("preserve the worktree intact", "remove the worktree anyway"),
    ):
        assert mutated != text
        assert _worktree_safety_violations(mutated)


@pytest.mark.parametrize(
    "skill_name,ref_rel",
    (
        ("project-onboard", "references/independent-ci-onboarding.md"),
        ("aleph-beads", "references/worktree-safety.md"),
    ),
)
def test_new_references_resolve_from_skill_and_compact(skill_name: str, ref_rel: str) -> None:
    sdir = SKILLS_DIR / skill_name
    expected = (sdir / ref_rel).resolve()
    assert expected.is_file()

    for filename in ("SKILL.md", "SKILL-compact.md"):
        doc = sdir / filename
        text = doc.read_text(encoding="utf-8")
        targets = [t for t in MD_LINK_RE.findall(text) if t.endswith(Path(ref_rel).name)]
        assert targets, f"{doc.relative_to(REPO_ROOT)} missing markdown link to {ref_rel}"
        for target in targets:
            assert (doc.parent / target).resolve() == expected


def test_aleph_verify_and_beads_size_budgets() -> None:
    for skill_name in ("aleph-verify", "aleph-beads"):
        sdir = SKILLS_DIR / skill_name
        full_bytes = (sdir / "SKILL.md").stat().st_size
        compact_bytes = (sdir / "SKILL-compact.md").stat().st_size
        assert full_bytes <= MAX_SKILL_BYTES, (
            f"{skill_name}/SKILL.md is {full_bytes}B (max {MAX_SKILL_BYTES}B)"
        )
        assert compact_bytes <= MAX_COMPACT_BYTES, (
            f"{skill_name}/SKILL-compact.md is {compact_bytes}B (max {MAX_COMPACT_BYTES}B)"
        )


def test_public_hygiene_across_touched_and_new_files() -> None:
    targets = (
        *POINTER_CLEAN_FILES,
        SKILLS_DIR / "aleph-verify" / "SKILL.md",
        SKILLS_DIR / "aleph-verify" / "SKILL-compact.md",
        SKILLS_DIR / "aleph-beads" / "SKILL.md",
        SKILLS_DIR / "aleph-beads" / "SKILL-compact.md",
        SKILLS_DIR / "aleph-beads" / "references" / "worktree-safety.md",
        SKILLS_DIR / "project-onboard" / "references" / "independent-ci-onboarding.md",
    )
    for path in targets:
        hits = _hygiene_violations(path.read_text(encoding="utf-8"))
        assert not hits, f"{path.relative_to(REPO_ROOT)} failed public hygiene: {hits}"

    # Planted-hygiene negative controls
    assert _hygiene_violations("run on " + "zk" + "lw host")
    assert _hygiene_violations("path /" + "ho" + "me/alice/repo")
    assert _hygiene_violations("bead " + "m" + "k-ab12")
