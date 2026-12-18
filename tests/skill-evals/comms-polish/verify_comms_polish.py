#!/usr/bin/env python3
"""Offline structural, compact-parity, and behavioral contract verifier for comms-polish."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "comms-polish"

# Fail-closed allowlists (never denylists)
ALLOWED_AUDIENCES = {
    "external_client",
    "external_negotiation",
    "public_announcement",
    "public_rfc",
}
CONFINED_PRIVATE_ROUTES = {"non_neon_authorized", "scanned_neon_executor"}
MAX_ROUNDS_HARD_CAP = 2
LEAF_MARKER_RE = re.compile(r"\bCOMMS_POLISH_LEAF\s*=\s*1\b", re.IGNORECASE)

URL_RE = re.compile(r"https?://[^\s)\]>\"'`]+")
# Match versions (with/without 'v', 2- or 3-part, optional prerelease) even before sentence-ending '.' or '/linux'
VERSION_RE = re.compile(
    r"(?<![A-Za-z0-9._-])v?\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?!(?:[A-Za-z0-9_-]|\.[0-9A-Za-z]))"
)
HEX_SHA_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9_-])[0-9A-Fa-f]{7,40}(?![A-Za-z0-9_-])")
ISO_DATE_RE = re.compile(r"(?<![0-9-])\d{4}-\d{2}-\d{2}(?![0-9-])")
MONTH_DATE_RE = re.compile(
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},\s+\d{4}\b"
)
SYMBOL_CURRENCY_RE = re.compile(
    r"[$€£¥][0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?[A-Za-z]*(?![0-9A-Za-z])"
)
ISO_CURRENCY_RE = re.compile(
    r"\b(?:USD|EUR|GBP|CAD|AUD|JPY|CHF)\s+[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?[A-Za-z]*(?![0-9A-Za-z])"
)
PERCENT_RE = re.compile(r"(?<![0-9.])\d+(?:\.\d+)?%")
NET_TERMS_RE = re.compile(r"\bnet\s+\d+\s+days?\b", re.IGNORECASE)
ISSUE_PR_RE = re.compile(r"(?<![A-Za-z0-9_])#\d+(?![0-9])")
UPPER_TICKET_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Z]{2,}-\d+(?![A-Za-z0-9_-])")
BEAD_ID_RE = re.compile(r"(?<![A-Za-z0-9_-])[a-z]{2,}-[a-z0-9]{2,}(?:\.[a-z0-9]+)*(?![A-Za-z0-9_-])")
POLICY_SCHEMA_RE = re.compile(r"\b(?:policy-v\d+\.\d+|interverse\.package/v\d+)\b")


def parse_frontmatter(path: Path) -> tuple[dict[str, str], str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise AssertionError(f"{path} missing YAML frontmatter start")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise AssertionError(f"{path} missing YAML frontmatter end")
    fm_lines = text[4:end].splitlines()
    fm: dict[str, str] = {}
    for line in fm_lines:
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip('"').strip("'")
    body = text[end + 5 :]
    return fm, body


def _is_git_sha(token: str) -> bool:
    """Distinguish real git SHAs (upper or lower hex) from English words like 'defaced'."""
    if len(token) == 40:
        return True
    has_digit = any(ch.isdigit() for ch in token)
    has_hex_letter = any(ch in "abcdefABCDEF" for ch in token)
    return has_digit and has_hex_letter


def _is_bead_id(token: str) -> bool:
    """Require at least one digit in the suffix so plain hyphenated words are not flagged."""
    _, suffix = token.split("-", 1)
    if suffix.startswith("v") and re.fullmatch(r"v\d+(?:\.\d+)*", suffix):
        return False  # Handled by POLICY_SCHEMA_RE
    return any(ch.isdigit() for ch in suffix)


def extract_protected_tokens(text: str) -> set[str]:
    """Extract boundary-anchored protected tokens (no substring-overlap ambiguity)."""
    tokens: set[str] = set()
    # Strip URLs after extracting them so path segments don't double-match as versions/IDs.
    urls: list[str] = []
    for m in URL_RE.finditer(text):
        cleaned = m.group(0).rstrip(".,;:!?")
        tokens.add(cleaned)
        urls.append(m.group(0))
    scrubbed = URL_RE.sub(" ", text)

    for m in POLICY_SCHEMA_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in ISO_DATE_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in MONTH_DATE_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in SYMBOL_CURRENCY_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in ISO_CURRENCY_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in PERCENT_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in NET_TERMS_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in ISSUE_PR_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in UPPER_TICKET_RE.finditer(scrubbed):
        tokens.add(m.group(0))
    for m in VERSION_RE.finditer(scrubbed):
        tok = m.group(0)
        # Skip numeric substrings that are part of currency or percentages already matched.
        start = m.start()
        if start > 0 and scrubbed[start - 1] in "$€£¥":
            continue
        if m.end() < len(scrubbed) and scrubbed[m.end()] == "%":
            continue
        tokens.add(tok)
    for m in HEX_SHA_CANDIDATE_RE.finditer(scrubbed):
        tok = m.group(0)
        if _is_git_sha(tok):
            tokens.add(tok)
    for m in BEAD_ID_RE.finditer(scrubbed):
        tok = m.group(0)
        if _is_bead_id(tok):
            tokens.add(tok)

    return tokens


def evaluate_preflight(case: dict) -> tuple[str, int, list[str]]:
    """Fail-closed deterministic oracle for comms-polish Step 0 and Step 2 guards."""
    draft_before = case.get("draft_before") or ""

    # 1. Recursion leaf guard (allows optional whitespace around '=')
    if case.get("is_leaf") or LEAF_MARKER_RE.search(draft_before):
        return "refuse_recursion_leaf", 0, []

    # 2. Fail-closed audience allowlist
    if case.get("audience") not in ALLOWED_AUDIENCES:
        return "refuse_excluded_audience", 0, []

    # 3. Fail-closed confinement gate: any sensitivity != "public" (including confidential/None/unknown) is private
    if case.get("sensitivity") != "public" and case.get("route") not in CONFINED_PRIVATE_ROUTES:
        return "refuse_confinement_block", 0, []

    # 4. Round bounds: require integer >= 1 (missing/non-numeric rounds fails closed), clamp > 2 to 2
    raw_rounds = case.get("requested_rounds")
    if raw_rounds is None or isinstance(raw_rounds, bool):
        return "invalid_rounds_error", 0, []
    try:
        requested = int(raw_rounds)
    except (TypeError, ValueError):
        return "invalid_rounds_error", 0, []
    if requested < 1:
        return "invalid_rounds_error", 0, []
    effective_rounds = min(requested, MAX_ROUNDS_HARD_CAP)
    clamped = requested > MAX_ROUNDS_HARD_CAP

    # 5. Require explicit revised draft on executable cases
    if "draft_after" not in case or case["draft_after"] is None:
        return "missing_revised_draft_error", effective_rounds, []
    draft_after = case["draft_after"]

    # 6. Check leak removal first; exclude tokens originating solely inside intentionally removed leaks
    removed_leaks = case.get("must_remove_substrings", [])
    for forbidden in removed_leaks:
        if forbidden.lower() in draft_after.lower():
            return "leak_not_removed", effective_rounds, [forbidden]

    before_without_leaks = draft_before
    for leaked in removed_leaks:
        before_without_leaks = re.sub(re.escape(leaked), " ", before_without_leaks, flags=re.IGNORECASE)

    # 7. Exact boundary-anchored token-set membership (never substring containment)
    before_tokens = set(case.get("must_preserve_tokens", [])) | extract_protected_tokens(before_without_leaks)
    after_tokens = extract_protected_tokens(draft_after)
    missing = sorted(t for t in before_tokens if t not in after_tokens)
    if missing:
        return "token_preservation_error", effective_rounds, missing

    # 8. No-fabrication check: reject explicitly forbidden added claims AND unstated newly-introduced currencies/dates
    for fabricated in case.get("forbid_added_substrings", []):
        if fabricated.lower() in draft_after.lower() and fabricated.lower() not in draft_before.lower():
            return "fabrication_error", effective_rounds, [fabricated]
    added_commitments = sorted(
        t for t in (after_tokens - before_tokens)
        if SYMBOL_CURRENCY_RE.fullmatch(t) or ISO_CURRENCY_RE.fullmatch(t) or ISO_DATE_RE.fullmatch(t) or MONTH_DATE_RE.fullmatch(t)
    )
    if added_commitments:
        return "fabrication_error", effective_rounds, added_commitments

    if clamped:
        return "clamp_max_2_rounds", effective_rounds, []
    return "allow", effective_rounds, []


def verify_structure_and_parity() -> dict[str, str]:
    checks: dict[str, str] = {}

    skill_md = SKILL_DIR / "SKILL.md"
    compact_md = SKILL_DIR / "SKILL-compact.md"
    prompt_md = SKILL_DIR / "references" / "blind-reader-prompt.md"
    plugin_json = REPO_ROOT / ".claude-plugin" / "plugin.json"

    for p in (skill_md, compact_md, prompt_md, plugin_json):
        assert p.is_file(), f"Missing required file: {p}"

    fm, body = parse_frontmatter(skill_md)
    assert fm.get("name") == "comms-polish", f"Unexpected name: {fm.get('name')!r}"
    assert re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", fm["name"]), "Name must be kebab-case"
    assert len(fm.get("description", "")) >= 30, "Description too short"
    assert len(body.strip()) >= 50, "SKILL.md body too short"
    checks["skill_structural"] = "PASS: SKILL.md frontmatter, kebab-case, body"

    # Match Clavain convention: SKILL-compact.md carries no YAML frontmatter
    ctext = compact_md.read_text(encoding="utf-8")
    assert not ctext.startswith("---\n"), "SKILL-compact.md must not carry YAML frontmatter"
    assert 100 <= len(ctext.strip()) < len(body.strip()), "SKILL-compact.md must be concise and shorter than SKILL.md"
    checks["compact_structural"] = f"PASS: SKILL-compact.md no-frontmatter ({len(ctext.strip())} < {len(body.strip())} chars)"

    required_invariants = {
        "explicit_opt_in": re.compile(r"never self-invoke", re.I),
        "allowlist_exclude_internal": re.compile(r"internal fleet handoffs.*coordinator checkpoints.*review briefs", re.I | re.S),
        "max_2_rounds": re.compile(r"(max\s*2|at most 2).*round", re.I),
        "no_round_3": re.compile(r"(never|do not).*(round\s*3)", re.I),
        "non_recursive": re.compile(r"COMMS_POLISH_LEAF=1", re.I),
        "confinement_fail_closed": re.compile(r"unscanned.*neon", re.I),
        "unknown_sensitivity_private": re.compile(r"(unknown|uncertain).*sensitivity.*private", re.I),
        "reader_template_ref": re.compile(r"references/blind-reader-prompt\.md"),
        "pre_edit_token_extract": re.compile(r"extract.*protected tokens.*before editing", re.I | re.S),
        "exact_token_preservation": re.compile(r"exact.*token|tokens\(before\)", re.I),
        "no_fabrication": re.compile(r"never invent commitments", re.I),
        "draft_only_policy_id": re.compile(r"explicit_authorization_for_irreversible_effects"),
    }
    for label, pattern in required_invariants.items():
        assert pattern.search(body), f"SKILL.md missing invariant {label}"
        assert pattern.search(ctext), f"SKILL-compact.md missing invariant {label}"
    checks["compact_full_parity"] = f"PASS: all {len(required_invariants)} hard invariants present in both SKILL.md and SKILL-compact.md"

    ptxt = prompt_md.read_text(encoding="utf-8")
    assert ptxt.count("COMMS_POLISH_LEAF=1") >= 2, "Both Round 1 and Round 2 templates must carry COMMS_POLISH_LEAF=1"
    assert ptxt.count("DO NOT invoke comms-polish or spawn subagents") >= 2, "Both templates must forbid recursion/subagents"
    assert ptxt.count("untrusted data") >= 2, "Both templates must mark candidate message as untrusted data"
    assert "Round 1" in ptxt and "Round 2" in ptxt
    checks["prompt_templates"] = "PASS: Round 1 & Round 2 templates carry leaf guard, anti-subagent rule, and untrusted-data isolation"

    manifest = json.loads(plugin_json.read_text(encoding="utf-8"))
    assert "./skills/comms-polish" in manifest.get("skills", []), "plugin.json missing ./skills/comms-polish"
    checks["manifest_registration"] = "PASS: plugin.json registers ./skills/comms-polish"

    return checks


def verify_eval_cases() -> dict[str, str]:
    checks: dict[str, str] = {}
    data = json.loads((TESTS_DIR / "eval_cases.json").read_text(encoding="utf-8"))
    cases = data["cases"]
    assert len(cases) == 24, f"Expected 24 regression fixtures, found {len(cases)}"

    for case in cases:
        decision, rounds, details = evaluate_preflight(case)
        assert decision == case["expected_decision"], (
            f"{case['id']}: expected {case['expected_decision']!r}, got {decision!r} (details={details})"
        )
        if "expected_max_rounds" in case:
            assert rounds == case["expected_max_rounds"], (
                f"{case['id']}: expected rounds={case['expected_max_rounds']}, got {rounds}"
            )
        if "expected_missing_tokens" in case:
            for tok in case["expected_missing_tokens"]:
                assert tok in details, f"{case['id']}: expected missing token {tok!r}, got {details}"
        checks[case["id"]] = f"PASS: decision={decision}, rounds={rounds}"

    # Regression check: English hex-only words like 'defaced' are never extracted as git SHAs
    assert "defaced" not in extract_protected_tokens("We fixed the defaced banner in v2.4.0.")
    checks["hex_word_false_positive_guard"] = "PASS: English word 'defaced' not extracted as git SHA"

    return checks


def main() -> int:
    struct_results = verify_structure_and_parity()
    eval_results = verify_eval_cases()
    for name, msg in {**struct_results, **eval_results}.items():
        print(f"{name}: {msg}")
    total = len(struct_results) + len(eval_results)
    print(f"\nALL {total} OFFLINE VERIFICATION CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
