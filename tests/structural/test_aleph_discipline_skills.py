"""Structural & hygiene tests for Wave S1 Aleph* core discipline skills."""

from __future__ import annotations

import hashlib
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
        "must_mention_full": [
            "NO COMPLETION CLAIMS WITHOUT FRESH VERIFICATION EVIDENCE",
            "fleet-policy.yaml",
            "set -o pipefail",
            "PIPESTATUS[0]",
            "0 failed",
            "isolated temp state",
            "user-site packages",
        ],
        "must_mention_compact": [
            "fresh post-edit verification",
            "fleet-policy.yaml",
            "set -o pipefail",
            "PIPESTATUS[0]",
            "0 failed",
            "isolated temp state",
            "user-site packages",
        ],
    },
    "aleph-tdd": {
        "supersedes": ["intertest:test-driven-development"],
        "required_refs": [
            "references/examples-and-troubleshooting.md",
            "references/writing-good-tests.md",
            "references/defect-and-boundary-patterns.md",
        ],
        "must_mention_full": [
            "clavain:aleph-verify",
            "clavain:aleph-debug",
            "never excuses new behavior from writing its failing test first",
            "references/defect-and-boundary-patterns.md",
        ],
        "must_mention_compact": [
            "clavain:aleph-verify",
            "clavain:aleph-debug",
            "report the planted bug and failing output",
            "references/defect-and-boundary-patterns.md",
        ],
    },
    "aleph-debug": {
        "supersedes": ["intertest:systematic-debugging"],
        "required_refs": [
            "references/investigation-notebook.md",
            "references/root-cause-tracing.md",
            "references/defense-in-depth.md",
            "references/condition-based-waiting.md",
            "references/condition-based-waiting-example.ts",
            "references/find-polluter.sh",
        ],
        "must_mention_full": [
            "NO FIXES WITHOUT ROOT CAUSE INVESTIGATION FIRST",
            "DEBUG-TEMP:",
            "retaining the underlying operation",
            "3-Fix Architectural Stop",
            "Falsified hypotheses",
            "clavain:aleph-tdd",
            "clavain:aleph-verify",
        ],
        "must_mention_compact": [
            "retaining the underlying operation",
            "3+ failed fixes",
            "Falsified hypotheses",
            "find-polluter.sh",
        ],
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
            "references/worktree-safety.md",
        ],
        "must_mention_full": [
            "--actor",
            "--claim",
            "bd export",
            "bd backup sync",
            "work is not done until pushed",
            "do NOT edit the file",
            "Preserve overlapping holds",
            "clavain:aleph-verify",
            "clavain:land",
            "references/worktree-safety.md",
        ],
        "must_mention_compact": [
            "--actor",
            "--claim",
            "bd export",
            "`bd backup sync` if configured",
            "work is not done until pushed",
            "do NOT edit the conflicted file",
            "Preserve overlapping holds",
            "references/worktree-safety.md",
        ],
    },
}

MAX_SKILL_BYTES = 6144
MAX_COMPACT_BYTES = 2048
HOME_PATH_RE = re.compile(r"/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|/root/")
TRACKER_ID_RE = re.compile(r"\bmk-[a-z0-9]{3,}\b", re.IGNORECASE)
FORBIDDEN_PATTERNS = [
    HOME_PATH_RE,
    TRACKER_ID_RE,
    re.compile(r"\b" + "zk" + r"lw\b", re.IGNORECASE),
    re.compile(r"\bgpt-6\.2\b|\bgpt-5(?:\.\d+)?\b", re.IGNORECASE),
    re.compile(r"\bfile-todos\b|\blanding-a-change\b|\bdispatching-parallel-agents\b"),
]
FORBIDDEN_BEADS_COMMANDS = [
    re.compile(r"`bd sync\b"),
    re.compile(r"`bd daemons?\b"),
    re.compile(r"`bd resolve-conflicts\b"),
    re.compile(r"--no-daemon\b"),
    re.compile(r"`bd backup`"),
    re.compile(r"--source=jsonl\b"),
]
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s#]+)(?:#[^)]*)?\)")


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

    full_text = skill_md.read_text(encoding="utf-8")
    compact_text = compact_md.read_text(encoding="utf-8")
    for legacy in spec["supersedes"]:
        assert legacy in full_text, f"{skill_name}/SKILL.md must record legacy supersession of {legacy}"
    for phrase in spec["must_mention_full"]:
        assert phrase in full_text, f"{skill_name}/SKILL.md missing required guidance {phrase!r}"
    for phrase in spec["must_mention_compact"]:
        assert phrase in compact_text, f"{skill_name}/SKILL-compact.md missing required guidance {phrase!r}"


@pytest.mark.parametrize("skill_name", sorted(ALEPH_WAVE_S1))
def test_aleph_skill_public_hygiene_and_recursive_links(skill_name: str) -> None:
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
        if skill_name == "aleph-beads":
            for pat in FORBIDDEN_BEADS_COMMANDS:
                m = pat.search(text)
                assert m is None, (
                    f"{path.relative_to(REPO_ROOT)} documents removed/no-op bd command {m.group(0)!r}"
                )
        if path.suffix == ".md":
            for target in MD_LINK_RE.findall(text):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                resolved = (path.parent / target).resolve()
                assert resolved.exists(), (
                    f"broken relative link {target!r} in {path.relative_to(REPO_ROOT)}"
                )


def test_aleph_skills_registered_in_plugin_manifest_and_router() -> None:
    pj = json.loads((REPO_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    listed = set(pj.get("skills", []))
    router_text = (SKILLS_DIR / "using-clavain" / "SKILL.md").read_text(encoding="utf-8")
    for skill_name in sorted(ALEPH_WAVE_S1):
        assert f"./skills/{skill_name}" in listed, f"{skill_name} missing from plugin.json"
        assert f"clavain:{skill_name}" in router_text, f"clavain:{skill_name} missing from using-clavain router"


def test_defect_and_boundary_patterns_coverage_and_pointers() -> None:
    ref = SKILLS_DIR / "aleph-tdd" / "references" / "defect-and-boundary-patterns.md"
    assert ref.is_file(), f"missing {ref}"
    ref_text = ref.read_text(encoding="utf-8")
    ref_lower = ref_text.lower()

    required_categories = (
        ("logic_and_spec_drift", ("logic bugs & spec drift", "off-by-one", "match", "measured baselines")),
        (
            "security_boundaries",
            (
                "security & access boundaries",
                "parent-directory symlink",
                "o_nofollow",
                "openat2",
                "resolve_beneath",
                "legal http-grammar whitespace",
                "before",
                "truncation",
                "chmod",
                "fsmonitor",
            ),
        ),
        ("concurrency", ("shared state & concurrency", "deferred promises", "request/run id", "fence")),
        ("docs_and_contracts", ("docs claims", "data contracts", "unknown fields")),
        ("money_and_quota", ("money, quota & spend boundaries", "idempotency", "fail-closed")),
        ("failure_paths", ("failure paths & input ranges", "iteration-time", "state-machine", "empty or missing targets")),
    )
    for label, terms in required_categories:
        missing = [t for t in terms if t not in ref_lower]
        assert not missing, f"defect-and-boundary-patterns.md missing {label} coverage: {missing}"

    assert re.search(
        r"missing, failed, timed-out, or partial security scan is \*\*`INCOMPLETE`\*\*, never \*\*`PASS`\*\*",
        ref_text,
    ), (
        "defect-and-boundary-patterns.md must enforce fail-closed INCOMPLETE (never PASS) "
        "for missing, failed, timed-out, or partial security scans"
    )
    assert "static/local" in ref_lower and "explicit owner authorization" in ref_lower, (
        "defect-and-boundary-patterns.md must specify static/local scans by default "
        "and require explicit owner authorization for active testing"
    )
    assert "never emit secret values" in ref_lower, (
        "defect-and-boundary-patterns.md must forbid emitting secret values in logs/diffs/PRs"
    )

    pointer_targets = (
        SKILLS_DIR / "aleph-tdd" / "SKILL.md",
        SKILLS_DIR / "aleph-tdd" / "SKILL-compact.md",
        SKILLS_DIR / "code-review-discipline" / "SKILL.md",
        SKILLS_DIR / "code-review-discipline" / "SKILL-compact.md",
    )
    for doc in pointer_targets:
        text = doc.read_text(encoding="utf-8")
        for pat in (HOME_PATH_RE, TRACKER_ID_RE):
            m = pat.search(text)
            assert m is None, (
                f"{doc.relative_to(REPO_ROOT)} contains forbidden hygiene pattern {m.group(0)!r}"
            )
        assert "defect-and-boundary-patterns.md" in text, (
            f"{doc.relative_to(REPO_ROOT)} must reference defect-and-boundary-patterns.md"
        )
        matched_links = [
            target for target in MD_LINK_RE.findall(text)
            if target.endswith("defect-and-boundary-patterns.md")
        ]
        assert matched_links, f"{doc.relative_to(REPO_ROOT)} must link to defect-and-boundary-patterns.md"
        for target in matched_links:
            assert (doc.parent / target).resolve() == ref.resolve(), (
                f"{doc.relative_to(REPO_ROOT)} link {target!r} does not resolve to {ref.relative_to(REPO_ROOT)}"
            )


def test_code_review_discipline_compact_manifest_matches_skill() -> None:
    crd_dir = SKILLS_DIR / "code-review-discipline"
    skill_md = crd_dir / "SKILL.md"
    manifest = json.loads((crd_dir / ".skill-compact-manifest.json").read_text(encoding="utf-8"))
    actual = hashlib.sha256(skill_md.read_bytes()).hexdigest()
    assert manifest.get("SKILL.md") == actual, (
        f"skills/code-review-discipline/.skill-compact-manifest.json is stale: "
        f"recorded {manifest.get('SKILL.md')!r}, actual {actual!r}"
    )
