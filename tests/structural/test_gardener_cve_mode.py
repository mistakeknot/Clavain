"""Structural and hygiene tests for gardener's Fleet CVE remediation mode."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GARDENER_DIR = REPO_ROOT / "skills" / "gardener"
SKILL_MD = GARDENER_DIR / "SKILL.md"
CVE_REF = GARDENER_DIR / "references" / "cve-remediation.md"

MAX_SKILL_BYTES = 9728  # 9.5 KiB ceiling; stays well below the 16 KiB budget
MIN_CVE_REF_BYTES = 2000
MAX_CVE_REF_BYTES = 5120

MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)\s#]+)(?:#[^)]*)?\)")

FORBIDDEN_HYGIENE_PATTERNS = [
    ("home_path", re.compile(r"/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+|/root/")),
    ("tracker_id", re.compile(r"\bmk-[a-z0-9]{3,}\b", re.IGNORECASE)),
    (
        "internal_host",
        re.compile(
            r"\b[a-z0-9-]+\.(?:internal|local|lan|ts\.net|corp)\b"
            r"|\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3})\b"
            r"|\b127\.0\.0\.1:\d+\b",
            re.IGNORECASE,
        ),
    ),
]


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def test_cve_reference_exists_and_is_linked_from_skill() -> None:
    assert SKILL_MD.is_file(), f"missing {SKILL_MD}"
    assert CVE_REF.is_file(), f"missing {CVE_REF}"

    skill_text = SKILL_MD.read_text(encoding="utf-8")
    links = MD_LINK_RE.findall(skill_text)
    assert "references/cve-remediation.md" in links, (
        "skills/gardener/SKILL.md must link to references/cve-remediation.md"
    )


def test_gardener_skill_and_cve_reference_size_budgets() -> None:
    skill_bytes = SKILL_MD.stat().st_size
    ref_bytes = CVE_REF.stat().st_size

    assert skill_bytes <= MAX_SKILL_BYTES, (
        f"skills/gardener/SKILL.md is {skill_bytes}B (target <= {MAX_SKILL_BYTES}B)"
    )
    assert MIN_CVE_REF_BYTES <= ref_bytes <= MAX_CVE_REF_BYTES, (
        f"skills/gardener/references/cve-remediation.md is {ref_bytes}B "
        f"(expected {MIN_CVE_REF_BYTES}..{MAX_CVE_REF_BYTES}B)"
    )


def test_skill_reconciles_routine_bumps_with_opt_in_cve_mode() -> None:
    text = _normalized(SKILL_MD.read_text(encoding="utf-8"))
    for phrase in (
        "upstreams.json",
        "owner sign-off",
        "opt-in",
        "references/cve-remediation.md",
        "same-major",
        "no forced major upgrades",
        "incomplete",
        "residual ledger",
    ):
        assert phrase in text, f"skills/gardener/SKILL.md missing required phrase {phrase!r}"


@pytest.mark.parametrize(
    "guardrail,patterns",
    [
        (
            "advisory_and_range_pinning",
            [r"\bcve\b", r"\bghsa\b", r"vulnerable semver ranges", r"minimum patched versions"],
        ),
        (
            "complete_surface_enumeration",
            [
                r"never stop at lockfiles",
                r"outside dependabot",
                r"node_modules",
                r"virtualenvs",
                r"global caches",
                r"binary installs",
                r"running processes",
                r"network listeners",
                r"\bss\b",
                r"port exposure",
                r"unreachable host",
                r"unscanned repo",
            ],
        ),
        (
            "exposure_and_priority_triage",
            [
                r"reachable / network-listening services",
                r"default/release branches",
                r"dev-only",
                r"without dropping them",
            ],
        ),
        (
            "minimal_same_major_no_forced_major",
            [
                r"smallest same-major version bump",
                r"targeted package-manager override",
                r"one dependency family per commit",
                r"no forced major upgrades",
                r"explicit owner approval",
                r"separate compatibility tracking",
            ],
        ),
        (
            "exact_head_and_gate_preservation",
            [
                r"exact commit sha",
                r"git rev-parse head",
                r"ci, signing, review, and merge gates",
                r"zero merge, deploy, publish, or auto-merge authority",
            ],
        ),
        (
            "fail_closed_and_residual_ledger",
            [
                r"missing, skipped, partial, or unreachable scan",
                r"`incomplete`",
                r"never \**`pass`\**",
                r"never claim \"fixed\" from lockfile diffs alone",
                r"residual ledger",
                r"major-version incompatibility",
                r"named owner",
            ],
        ),
    ],
)
def test_cve_reference_encodes_mandatory_guardrails(
    guardrail: str, patterns: list[str]
) -> None:
    text = _normalized(CVE_REF.read_text(encoding="utf-8"))
    for pat in patterns:
        assert re.search(pat, text), (
            f"cve-remediation.md missing {guardrail} clause matching {pat!r}"
        )


@pytest.mark.parametrize("path", [SKILL_MD, CVE_REF], ids=lambda p: p.name)
def test_gardener_cve_files_satisfy_public_repo_hygiene(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for label, pat in FORBIDDEN_HYGIENE_PATTERNS:
        m = pat.search(text)
        assert m is None, (
            f"{path.relative_to(REPO_ROOT)} contains forbidden {label}: {m.group(0)!r}"
        )


def test_public_hygiene_patterns_catch_planted_violations() -> None:
    samples = [
        ("home_path", "See " + "/ho" + "me/alice/projects/secret for details"),
        ("tracker_id", "Tracked in bead " + "m" + "k-abc12 for rollout"),
        ("internal_host", "Scan host box.internal and 192.168.1.10"),
    ]
    by_label = dict(FORBIDDEN_HYGIENE_PATTERNS)
    for label, sample in samples:
        assert by_label[label].search(sample), f"hygiene regex {label!r} failed to catch {sample!r}"
