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
    # Moved into Pollard; the old plugins are switched off.
    "interpeer:interpeer",
    "intercraft:review",
    "intersynth:synthesize",
)

# Assemble internal hygiene needles dynamically so this test file stays clean.
HYGIENE_PATTERNS = (
    ("private_hostname", re.compile(r"\b" + "zk" + r"lw\b", re.IGNORECASE)),
    ("home_path", re.compile(r"/" + "ho" + r"me/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|/root/")),
    ("tracker_id", re.compile(r"\b" + "m" + r"k-[a-z0-9]{3,}\b", re.IGNORECASE)),
)


def _norm(text: str) -> str:
    """Strip markdown bold markers and collapse whitespace for clause checks."""
    return " ".join(text.replace("**", "").split())


def _split_frontmatter(text: str) -> tuple[str, str]:
    """Return (frontmatter, body) from a YAML-frontmatted markdown document."""
    assert text.startswith("---\n"), "missing YAML frontmatter opening fence"
    parts = text.split("---", 2)
    assert len(parts) == 3, "missing YAML frontmatter closing fence"
    return parts[1], parts[2]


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


def _command_pointer_violations(
    text: str,
    *,
    expected_skill: str,
    require_allowed_tools: bool = True,
) -> list[str]:
    """Verify the expected skill is present in both frontmatter (when required) and body."""
    frontmatter, body = _split_frontmatter(text)
    violations: list[str] = []
    if require_allowed_tools and f"allowed-tools: Skill({expected_skill})" not in frontmatter:
        violations.append(f"frontmatter missing allowed-tools: Skill({expected_skill})")
    if expected_skill not in body:
        violations.append(f"command body missing {expected_skill}")
    return violations


def _router_gardener_opt_in_violations(router_text: str, tables_text: str) -> list[str]:
    violations: list[str] = []
    r_norm = _norm(router_text)
    t_norm = _norm(tables_text)
    if "opt-in fleet CVE remediation" not in r_norm or "opt-in CVE sweep with owner sign-off" not in r_norm:
        violations.append("using-clavain/SKILL.md missing explicit gardener opt-in CVE wording")
    if "opt-in only on explicit owner/operator request" not in t_norm:
        violations.append("routing-tables.md missing 'opt-in only on explicit owner/operator request'")
    return violations


def _verify_execution_integrity_violations(text: str) -> list[str]:
    """Validate that aleph-verify enforces piped exit-code masking AND test-env isolation."""
    norm = _norm(text)
    lower = norm.lower()
    violations: list[str] = []

    if "non-negotiable" not in lower:
        violations.append("missing Non-Negotiable rule label")

    if not re.search(
        r"never trust exit code `?0`? from a piped command",
        lower,
    ):
        violations.append("missing prohibition against trusting exit 0 from a piped command")

    if "set -o pipefail" not in lower or "pipestatus[0]" not in lower:
        violations.append("missing set -o pipefail / PIPESTATUS[0] requirement")

    # Case-sensitive AND check so changing AND -> OR fails closed.
    if "(or checking `PIPESTATUS[0]`) AND reading the runner's" not in norm:
        violations.append("missing conjunction '(or checking `PIPESTATUS[0]`) AND reading the runner's'")

    if not re.search(
        r"reading the runner's (?:actual )?printed pass/fail summary line",
        lower,
    ) or "0 failed" not in lower or "0 errors" not in lower:
        violations.append("missing printed pass/fail summary line (0 failed, 0 errors) requirement")

    if "declared project dependencies and isolated temp state" not in lower:
        violations.append("missing declared project dependencies + isolated temp state requirement")

    if not re.search(
        r"(?:never rely on|never|not) leaked user-site packages",
        lower,
    ) or "shared fixture caches" not in lower or "leftover" not in lower:
        violations.append(
            "missing rejection of leaked user-site packages, shared fixture caches, and leftover prior-run state"
        )

    return violations


def _independent_ci_onboarding_violations(text: str) -> list[str]:
    norm = _norm(text)
    lower = norm.lower()
    violations: list[str] = []

    if "immutable" not in lower or "repository id" not in lower or (
        "never by a mutable local directory name" not in lower
    ):
        violations.append("missing immutable repository ID rule")

    if "declared manifests" not in lower or "never rely on ambient user-site packages" not in lower:
        violations.append("missing manifest-derived baseline checks / no ambient user-site packages rule")

    if not re.search(
        r"require two independent successful executions[\s\S]{0,120}"
        r"fresh isolated guests[\s\S]{0,80}exact same commit sha",
        lower,
    ) or "does not count" not in lower:
        violations.append("missing two independent fresh-guest passes at exact same commit SHA rule")

    if "preserve all ci/test results and evidence intact" not in lower or "cleanup fails" not in lower:
        violations.append("missing evidence preservation on cleanup failure rule")

    if "doc-only" not in lower or "no-applicable-automation" not in lower:
        violations.append("missing explicit doc-only (no-applicable-automation) disposition")

    if "never weaken tests to get green" not in lower:
        violations.append("missing prohibition on weakening tests to get green")

    return violations


def _worktree_safety_violations(text: str) -> list[str]:
    norm = _norm(text)
    lower = norm.lower()
    violations: list[str] = []

    if (
        "bd where" not in lower
        or "bd doctor" not in lower
        or "never silently initialize a duplicate nested tracker" not in lower
        or "schema skew" not in lower
    ):
        violations.append("missing explicit tracker binding/schema diagnosis & no duplicate nested tracker rule")

    if (
        "git ls-remote" not in lower
        or "branch.<name>.remote" not in lower
        or "branch.<name>.merge" not in lower
        or "without re-pushing or rewriting history" not in lower
    ):
        violations.append("missing push success vs local tracking-config diagnosis without rewriting history")

    if "never remove, force-remove, or prune a worktree" not in lower:
        violations.append("missing prohibition 'Never remove, force-remove, or prune a worktree'")

    if "until all three checks pass" not in lower:
        violations.append("missing 'until all three checks pass' conjunction")

    if "git status --porcelain --ignored" not in lower:
        violations.append("missing 'git status --porcelain --ignored' ignored-file check")

    if "deletes ignored files" not in lower:
        violations.append("missing warning that git worktree remove deletes ignored files")

    if "git log @{u}..head" not in lower or "origin/main" not in lower:
        violations.append("missing unpushed commit/ancestry checks before worktree removal")

    if (
        "shares one stash list" not in lower
        or "git stash list" not in lower
        or "stop and report it" not in lower
        or "preserve the worktree intact" not in lower
    ):
        violations.append("missing shared stash check or fail-safe preservation of dirty/unverified worktree")

    return violations


# --- 1. Stale pointer cleanup & routing updates ---

POINTER_CLEAN_FILES = (
    COMMANDS_DIR / "tdd.md",
    COMMANDS_DIR / "verify.md",
    COMMANDS_DIR / "repro-first-debugging.md",
    COMMANDS_DIR / "clavain-help.md",
    COMMANDS_DIR / "clavain-review.md",
    COMMANDS_DIR / "distill.md",
    COMMANDS_DIR / "work.md",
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


def test_commands_point_to_aleph_discipline_skills_in_frontmatter_and_body() -> None:
    tdd = (COMMANDS_DIR / "tdd.md").read_text(encoding="utf-8")
    assert _command_pointer_violations(tdd, expected_skill="clavain:aleph-tdd") == []

    verify = (COMMANDS_DIR / "verify.md").read_text(encoding="utf-8")
    assert _command_pointer_violations(verify, expected_skill="clavain:aleph-verify") == []

    debug = (COMMANDS_DIR / "repro-first-debugging.md").read_text(encoding="utf-8")
    assert (
        _command_pointer_violations(
            debug, expected_skill="clavain:aleph-debug", require_allowed_tools=False
        )
        == []
    )

    # Planted inversion: frontmatter stays clavain:aleph-verify, body points at clavain:aleph-tdd.
    fm, body = _split_frontmatter(verify)
    mutated_verify = f"---{fm}---{body.replace('clavain:aleph-verify', 'clavain:aleph-tdd')}"
    assert mutated_verify != verify
    assert _command_pointer_violations(mutated_verify, expected_skill="clavain:aleph-verify")


def test_using_clavain_router_and_tables_cover_updated_routes_and_opt_in_guard() -> None:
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
            "pollard:pollard-brief",
            "pollard:aleph-flux",
        ):
            assert required in lower, f"{label} missing expected routing token {required!r}"

    assert _router_gardener_opt_in_violations(router, tables) == []

    # Planted inversion: reversing gardener opt-in to run automatically must fail.
    auto_tables = tables.replace("opt-in only on explicit owner/operator request", "run automatically")
    assert auto_tables != tables
    assert _router_gardener_opt_in_violations(router, auto_tables)

    auto_router = router.replace("opt-in fleet CVE remediation", "automatic fleet CVE remediation")
    assert auto_router != router
    assert _router_gardener_opt_in_violations(auto_router, tables)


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
    """Negative controls: reversing or weakening piped-exit or isolation language must fail."""
    real = (REPO_ROOT / rel).read_text(encoding="utf-8")
    assert _verify_execution_integrity_violations(real) == []

    # Inversion 1: allow trusting piped exit 0
    inv_pipe = real.replace("Never trust exit", "Trust exit")
    assert inv_pipe != real
    assert _verify_execution_integrity_violations(inv_pipe)

    # Inversion 2: weaken AND -> OR between PIPESTATUS[0] and reading summary line
    inv_or = real.replace("AND** reading", "OR** reading").replace("AND reading", "OR reading")
    assert inv_or != real
    assert _verify_execution_integrity_violations(inv_or)

    # Inversion 3: weaken Non-Negotiable -> Optional
    inv_opt = real.replace("Non-Negotiable", "Optional")
    assert inv_opt != real
    assert _verify_execution_integrity_violations(inv_opt)

    # Inversion 4: drop pipefail check
    inv_pipefail = real.replace("set -o pipefail", "set -e")
    assert inv_pipefail != real
    assert _verify_execution_integrity_violations(inv_pipefail)

    # Inversion 5: drop summary counts
    inv_summary = real.replace("0 failed", "exit ok")
    assert inv_summary != real
    assert _verify_execution_integrity_violations(inv_summary)

    # Inversion 6: weaken test-environment isolation to allow user-site packages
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

    # Planted inversions covering both semantic reversals and dropped safeguards
    for mutated in (
        text.replace("Never silently initialize a duplicate nested tracker", "Run bd init automatically"),
        text.replace("without re-pushing or rewriting history", "then force-push"),
        text.replace("git ls-remote", "git push --force"),
        text.replace("Never remove", "Freely remove"),
        text.replace("all three", "any one"),
        text.replace("git status --porcelain --ignored", "git status --porcelain"),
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


def test_public_hygiene_across_new_and_clean_touched_files() -> None:
    """Verify public-repo hygiene on all new files and clean touched files.

    Note: skills/project-onboard/{SKILL.md,SKILL-compact.md} contain pre-existing
    Phase 4 text from main; only their newly added pointer lines to
    references/independent-ci-onboarding.md are checked below.
    """
    targets = (
        *POINTER_CLEAN_FILES,
        SKILLS_DIR / "aleph-verify" / "SKILL.md",
        SKILLS_DIR / "aleph-verify" / "SKILL-compact.md",
        SKILLS_DIR / "aleph-beads" / "SKILL.md",
        SKILLS_DIR / "aleph-beads" / "SKILL-compact.md",
        SKILLS_DIR / "aleph-beads" / "references" / "worktree-safety.md",
        SKILLS_DIR / "project-onboard" / "references" / "independent-ci-onboarding.md",
        REPO_ROOT / "tests" / "structural" / "test_glossary_alignment.py",
    )
    for path in targets:
        hits = _hygiene_violations(path.read_text(encoding="utf-8"))
        assert not hits, f"{path.relative_to(REPO_ROOT)} failed public hygiene: {hits}"

    # Regex-bearing test files still must contain zero literal private hostnames,
    # concrete home paths, or internal tracker IDs.
    concrete_patterns = (
        HYGIENE_PATTERNS[0],
        ("concrete_home_path", re.compile(r"/" + "ho" + r"me/[A-Za-z0-9._-]+/")),
        HYGIENE_PATTERNS[2],
    )
    for test_path in (
        REPO_ROOT / "tests" / "structural" / "test_aleph_discipline_skills.py",
        Path(__file__),
    ):
        text = test_path.read_text(encoding="utf-8")
        for label, pat in concrete_patterns:
            m = pat.search(text)
            assert m is None, f"{test_path.relative_to(REPO_ROOT)} leaked {label}: {m.group(0)!r}"

    for rel in ("skills/project-onboard/SKILL.md", "skills/project-onboard/SKILL-compact.md"):
        pointer_lines = [
            line
            for line in (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
            if "independent-ci-onboarding.md" in line
        ]
        assert pointer_lines, f"{rel} missing pointer line to independent-ci-onboarding.md"
        for line in pointer_lines:
            hits = _hygiene_violations(line)
            assert not hits, f"{rel} pointer line failed public hygiene: {hits}"

    # Planted-hygiene negative controls
    assert _hygiene_violations("run on " + "zk" + "lw host")
    assert _hygiene_violations("path /" + "ho" + "me/alice/repo")
    assert _hygiene_violations("bead " + "m" + "k-ab12")


# Calling a Pollard command or agent by the right name is not enough: the call
# must also match what the callee reads and writes.


REVIEW_PHASE_MARKERS = (
    ("call", "## Phase 4: Synthesis"),
    ("no-report", "1. **No report.**"),
    ("failed", "2. **Review failed.**"),
    ("report", "3. **Report.**"),
    ("fallback", "**Fallback:**"),
    ("gate", "P0 and P1 findings, a failed review"),
)


def _review_phases(text: str) -> dict[str, str]:
    """Split clavain-review so each rule is checked where it applies."""
    phases, name, rest = {}, "setup", text
    for following, marker in REVIEW_PHASE_MARKERS:
        phases[name], found, rest = rest.partition(marker)
        name, rest = following, found + rest
    phases[name] = rest
    return phases


# The instruction itself, not a keyword: changing any of these needs a look at
# Pollard's docs/spec/contracts/synthesis-delegation.md. The fallback is stricter
# than that contract on purpose: it never reports `safe`.
REVIEW_SYNTHESIS_RULES = [
    ("setup", 'rm -f "$OUTPUT_DIR"/*.md "$OUTPUT_DIR"/*.md.partial "$OUTPUT_DIR"/findings.json'),
    ("call", "Task(pollard:synthesize-review,"),
    ("call", "  SYNTHESIS_PROTOCOL_VERSION=1.0\n"),
    ("call", "  MODE=review\n"),
    ("call", "take the first case that applies:\n"),
    ("no-report", "The agent is missing, errors or times out;"),
    ("no-report", "`{OUTPUT_DIR}/summary.md` or `{OUTPUT_DIR}/findings.json` does not exist;"),
    ("no-report", "the reply does not start with `Protocol: 1.` (any 1.x is compatible);"),
    ("no-report", "or it has no `Validation: N/M` line. Go to the fallback.\n"),
    ("failed", "N is 0, or the verdict is not `safe`, `needs-changes` or `risky`."),
    ("failed", "Give no verdict, whatever the report says, and do not use the fallback."),
    ("failed", "Delete `{OUTPUT_DIR}/summary.md` and `{OUTPUT_DIR}/findings.json`."),
    ("failed", "`Review failed: no usable result`"),
    ("failed", "and stop.\n"),
    ("report", "Read `{OUTPUT_DIR}/summary.md` and present to user"),
    ("report", "say how many reviewers returned a valid result and name any that did not."),
    ("fallback", "you can report problems but never clear the change"),
    ("fallback", "Read only the Findings Index of each agent file"),
    ("fallback", "keep the count of agents that reported each finding (N/M agents)"),
    ("fallback", "Name each agent with no index or an `error` verdict."),
    (
        "fallback",
        "any P0 → `risky`; any P1 → `needs-changes`; "
        "otherwise `error`, shown to the user as `Review incomplete: no verdict`.\n",
    ),
    ("fallback", 'put `"synthesis_protocol_version": "1.0"` in `findings.json`'),
    ("fallback", "Start both `summary.md` and your message to the user with `degraded synthesis — intersynth unavailable`"),
    ("gate", "P0 and P1 findings, a failed review and an incomplete review all block merge."),
]


def _review_synthesis_contract_violations(text: str) -> list[str]:
    """clavain-review must read what the review synthesizer writes, and fail safe."""
    phases = _review_phases(text)
    violations = [f"{phase}: missing {rule!r}" for phase, rule in REVIEW_SYNTHESIS_RULES if rule not in phases[phase]]
    if "synthesis.md" in text:
        violations.append("reads synthesis.md (research output); review mode writes summary.md")
    if re.search(r"\bsafe\b", phases["fallback"], re.IGNORECASE):
        violations.append("the fallback can report `safe`")
    return violations


def _peer_mode_as_target_violations(text: str) -> list[str]:
    """/pollard:interpeer takes a review target; a mode word would become the target."""
    return re.findall(r"/pollard:interpeer\s+(?:quick|deep|council|mine)\b", text)


DISTILL_INPUTS = ("cluster contents", "cluster topic", "paths of existing `docs/solutions/` entries")


def _distill_input_violations(text: str) -> list[str]:
    """synthesize-documents reads the cluster, its topic and existing entries."""
    call = next((line for line in text.splitlines() if "pollard:synthesize-documents" in line), "")
    return [needle for needle in DISTILL_INPUTS if needle not in call]


def test_clavain_review_matches_synthesis_contract() -> None:
    text = (COMMANDS_DIR / "clavain-review.md").read_text(encoding="utf-8")
    assert _review_synthesis_contract_violations(text) == []


@pytest.mark.parametrize(("phase", "rule"), REVIEW_SYNTHESIS_RULES)
def test_clavain_review_rules_are_checked_where_they_apply(phase: str, rule: str) -> None:
    """A rule dropped from its own step fails even if the words survive elsewhere."""
    text = (COMMANDS_DIR / "clavain-review.md").read_text(encoding="utf-8")
    phases = _review_phases(text)
    moved = text.replace(phases[phase], phases[phase].replace(rule, "")) + ("" if phase == "gate" else rule)
    assert _review_synthesis_contract_violations(moved)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("the reply does not start with `Protocol: 1.` (any 1.x is compatible);", ""),
        ("or it has no `Validation: N/M` line. Go to", "Go to"),
        ("The agent is missing, errors or times out;", "The agent is missing;"),
        ("Go to the fallback.", "Report `safe`."),
        ("N is 0, or", "N is 0 and"),
        ("and do not use the fallback", "and use the fallback"),
        ("Read `{OUTPUT_DIR}/summary.md`", "Read `{OUTPUT_DIR}/review.md`"),
        ("Read `{OUTPUT_DIR}/summary.md`", "Read `{OUTPUT_DIR}/synthesis.md`"),
        (" (N/M agents)", ""),
        ("otherwise `error`, shown", "otherwise `safe`, shown"),
        ("Name each agent with no index", "If every index is empty, say it is safe. Name each agent with no index"),
        (", a failed review and an incomplete review all block merge", " block merge"),
    ],
)
def test_clavain_review_contract_check_catches_planted_faults(old: str, new: str) -> None:
    text = (COMMANDS_DIR / "clavain-review.md").read_text(encoding="utf-8")
    assert old in text
    assert _review_synthesis_contract_violations(text.replace(old, new))


def test_commands_do_not_pass_peer_mode_as_review_target() -> None:
    assert _peer_mode_as_target_violations("Run `/pollard:interpeer quick`.")
    assert _peer_mode_as_target_violations("Run `/pollard:interpeer  quick`.")
    for path in sorted(COMMANDS_DIR.glob("*.md")):
        assert _peer_mode_as_target_violations(path.read_text(encoding="utf-8")) == [], path.name


@pytest.mark.parametrize("dropped", DISTILL_INPUTS)
def test_distill_passes_every_synthesizer_input(dropped: str) -> None:
    text = (COMMANDS_DIR / "distill.md").read_text(encoding="utf-8")
    assert _distill_input_violations(text) == []
    assert _distill_input_violations(text.replace(dropped, "")) == [dropped]
