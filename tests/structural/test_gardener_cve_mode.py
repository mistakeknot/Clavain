"""Structural, semantic guardrail, and hygiene tests for gardener's CVE mode."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from helpers import parse_frontmatter

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GARDENER_DIR = REPO_ROOT / "skills" / "gardener"
SKILL_MD = GARDENER_DIR / "SKILL.md"
CVE_REF = GARDENER_DIR / "references" / "cve-remediation.md"
COMPONENT_REF = REPO_ROOT / "docs" / "component-reference.md"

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

# Whole-clause semantic checks on cve-remediation.md so partial wording tweaks or
# inversions cannot pass by keeping isolated keywords.
CVE_REF_REQUIRED_CLAUSES: list[tuple[str, str]] = [
    (
        "opt_in_authorization",
        r"opt in only by explicit repository owner or operator request"
        r" \(or an authorized security campaign with recorded scope\);"
        r" an agent never opts itself in\.",
    ),
    (
        "authority_boundary",
        r"this playbook grants zero merge, deploy, publish, or auto-merge authority"
        r" beyond existing repository policy\.",
    ),
    (
        "advisory_and_range_pinning",
        r"exact advisory id \(`cve-\*` / `ghsa-\*`\), affected package\(s\)/ecosystem\(s\),"
        r" vulnerable semver ranges, and minimum patched versions per major line\.",
    ),
    (
        "surface_lockfiles_and_installed",
        r"\*\*never stop at lockfiles\.\*\*.*?"
        r"outside dependabot.*?"
        r"`node_modules`, python virtualenvs \(`site-packages`\), global caches,"
        r" toolchains, and binary installs",
    ),
    (
        "surface_listeners_and_ss_privilege_caveat",
        r"without elevated privileges, `ss -tulpn` hides process names for other users' listeners:"
        r" treat any unattributed listener on an in-scope port as an unverified partial scan"
        r" \(`incomplete`\), not safe",
    ),
    (
        "explicit_unscanned_gaps",
        r"explicitly list every unreachable host, inaccessible path, or unscanned repo;"
        r" never silently omit gaps\.",
    ),
    (
        "triage_processes_and_dev_only",
        r"reachable / network-listening services first\..*?"
        r"non-listening running processes \(workers, daemons, cli/batch jobs loading vulnerable libraries\)"
        r" and default/release branches next\..*?"
        r"isolate unexposed dev-only copies in a lower-priority tier \*\*without dropping them\*\*\.",
    ),
    (
        "minimal_same_major_no_forced_major",
        r"apply the \*\*smallest same-major version bump\*\* or targeted package-manager override"
        r" per dependency family \(\*\*one dependency family per commit\*\*, separate from unrelated changes\)\..*?"
        r"\*\*no forced major upgrades\*\* without explicit owner approval and separate compatibility tracking\.",
    ),
    (
        "exact_head_and_reverify_runtime",
        r"run isolated tests, builds, and audit checks at the \*\*exact commit sha\*\* \(`git rev-parse head`\)\..*?"
        r"re-verify rebuilt/reinstalled paths and restarted processes/listeners directly;"
        r" a clean lockfile diff does not update installed trees or running processes\.",
    ),
    (
        "gate_preservation_no_urgent_skip",
        r"preserve all ci, signing, review, and merge gates;"
        r" urgent cves never excuse skipping gates, using `--no-verify`, weakening tests, or bypassing approvals\.",
    ),
    (
        "strict_pass_definition",
        r"a campaign may report `pass` only when every in-scope surface"
        r" \(lockfiles, installed paths, running processes, and network listeners\)"
        r" was scanned at the recorded exact commit sha and there are zero `open`, `blocked`"
        r" \(e\.g\., major-version incompatibility\), `pending-restart`, or `unreachable`"
        r" rows in the residual ledger\.",
    ),
    (
        "fail_closed_incomplete",
        r"any missing, skipped, partial, or unreachable scan — or any remaining vulnerable,"
        r" blocked, or pending-restart copy — is `incomplete`, never `pass`\.",
    ),
    (
        "no_lockfile_only_closure",
        r"never claim \"fixed\" from lockfile diffs alone while vulnerable copies remain"
        r" installed on disk or running in processes or listeners\.",
    ),
    (
        "residual_ledger_named_owner",
        r"emit a residual ledger naming every unresolved repo/path/process/host,"
        r" reason \(major-version incompatibility, unreachable host, pending restart\),"
        r" and \*\*named owner\*\*\.",
    ),
    (
        "disclosure_rule_no_public_leak",
        r"never post unpatched hostnames, internal paths, listening ports/pids,"
        r" live exploit/exposure details, or other repos' status in public prs, commits, or public issues\."
        r" keep full operational residual ledgers in private/internal operator trackers or channels;"
        r" public prs carry only that repo's own facts\.",
    ),
    (
        "template_includes_process_surface_and_pending_restart",
        r"lockfile/installed/process/listener.*?open/blocked/pending-restart/unreachable",
    ),
]


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def _extract_rule4(skill_text: str) -> str:
    rules_section = skill_text[skill_text.index("## Rules") :]
    m = re.search(r"(?ms)^4\.\s+.*?(?=^5\.\s+)", rules_section)
    assert m is not None, "could not locate Rule 4 in skills/gardener/SKILL.md"
    return m.group(0)


def _extract_report_section(skill_text: str) -> str:
    idx = skill_text.index("## Report")
    return skill_text[idx:]


def _missing_cve_ref_clauses(ref_text: str) -> list[str]:
    norm = _normalized(ref_text)
    missing: list[str] = []
    for name, pattern in CVE_REF_REQUIRED_CLAUSES:
        if not re.search(pattern, norm):
            missing.append(name)
    return missing


def _missing_skill_rule4_clauses(skill_text: str) -> list[str]:
    rule4 = _normalized(_extract_rule4(skill_text))
    required = {
        "routine_upstreams_cherry_pick": "upstreams.json",
        "routine_owner_sign_off": "owner sign-off",
        "owner_operator_opt_in": "explicit owner/operator-requested security/cve campaigns",
        "routes_to_cve_ref": "[references/cve-remediation.md](references/cve-remediation.md)",
    }
    return [name for name, phrase in required.items() if phrase not in rule4]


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


def test_skill_rule4_and_report_reconcile_cve_mode() -> None:
    skill_text = SKILL_MD.read_text(encoding="utf-8")
    missing_r4 = _missing_skill_rule4_clauses(skill_text)
    assert not missing_r4, f"SKILL.md Rule 4 missing clauses: {missing_r4}"

    norm_skill = _normalized(skill_text)
    for phrase in (
        "opt in only on explicit owner/operator request or authorized security campaign (never self-opt-in).",
        "zero extra merge/deploy/auto-merge authority",
        "report `pass` only with full surface coverage and zero residual rows (else `incomplete`)",
        "keep operational residual ledgers private",
    ):
        assert phrase in norm_skill, f"SKILL.md missing required phrase {phrase!r}"

    report = _normalized(_extract_report_section(skill_text))
    assert "for cve campaigns: verdict (`pass`/`incomplete`) and private residual ledger pointer" in report
    assert "no host/path/port exposure in public prs" in report


def test_cve_reference_encodes_all_semantic_guardrails() -> None:
    missing = _missing_cve_ref_clauses(CVE_REF.read_text(encoding="utf-8"))
    assert not missing, f"cve-remediation.md missing semantic guardrail clauses: {missing}"


def test_component_reference_gardener_description_matches_skill() -> None:
    fm, _ = parse_frontmatter(SKILL_MD)
    assert fm is not None
    skill_desc = str(fm["description"]).strip()
    comp_text = COMPONENT_REF.read_text(encoding="utf-8")
    assert skill_desc in comp_text, (
        "docs/component-reference.md gardener row is out of sync with skills/gardener/SKILL.md description"
    )
    assert "opt-in fleet CVE remediation" in comp_text, (
        "docs/component-reference.md summary table should mention opt-in fleet CVE remediation"
    )


def test_guardrail_checks_reject_deliberate_inversions() -> None:
    """Positive controls: semantic inversions and deletions must fail validation."""
    ref_text = CVE_REF.read_text(encoding="utf-8")
    skill_text = SKILL_MD.read_text(encoding="utf-8")

    # 1. Weakening gate preservation for urgent CVEs
    mut_gate = ref_text.replace(
        "urgent CVEs never excuse skipping gates",
        "gates may be skipped for urgent CVEs",
    )
    assert mut_gate != ref_text
    assert "gate_preservation_no_urgent_skip" in _missing_cve_ref_clauses(mut_gate)

    # 2. Inverting authority boundary
    mut_auth = ref_text.replace(
        "grants zero merge, deploy, publish, or auto-merge authority",
        "grants more than zero merge, deploy, publish, or auto-merge authority",
    )
    assert mut_auth != ref_text
    assert "authority_boundary" in _missing_cve_ref_clauses(mut_auth)

    # 3. Allowing PASS with blocked rows (I1)
    mut_pass = ref_text.replace(
        "there are zero `open`, `blocked`",
        "there may be `open` or `blocked`",
    )
    assert mut_pass != ref_text
    assert "strict_pass_definition" in _missing_cve_ref_clauses(mut_pass)

    # 4. Weakening INCOMPLETE fail-closed verdict
    mut_incomplete = ref_text.replace(
        "is `INCOMPLETE`, never `PASS`",
        "is `INCOMPLETE`, or `PASS` when lockfiles match",
    )
    assert mut_incomplete != ref_text
    assert "fail_closed_incomplete" in _missing_cve_ref_clauses(mut_incomplete)

    # 5. Dropping public disclosure guardrail (I2)
    mut_disclosure = ref_text.replace(
        "never post unpatched hostnames, internal paths, listening ports/PIDs",
        "post unpatched hostnames, internal paths, listening ports/PIDs",
    )
    assert mut_disclosure != ref_text
    assert "disclosure_rule_no_public_leak" in _missing_cve_ref_clauses(mut_disclosure)

    # 6. Deleting Step 5 runtime re-verification bullet
    mut_reverify = re.sub(r"(?m)^- Re-verify rebuilt/reinstalled paths.*\n", "", ref_text)
    assert mut_reverify != ref_text
    assert "exact_head_and_reverify_runtime" in _missing_cve_ref_clauses(mut_reverify)

    # 7. Deleting named-owner clause from residual ledger bullet
    mut_owner = ref_text.replace("and **named owner**.", "for follow-up.")
    assert mut_owner != ref_text
    assert "residual_ledger_named_owner" in _missing_cve_ref_clauses(mut_owner)

    # 8. Deleting Rule 4 route to cve-remediation.md
    mut_r4 = skill_text.replace(
        "Explicit owner/operator-requested security/CVE campaigns follow [references/cve-remediation.md](references/cve-remediation.md).",
        "",
    )
    assert mut_r4 != skill_text
    assert "routes_to_cve_ref" in _missing_skill_rule4_clauses(mut_r4)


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
