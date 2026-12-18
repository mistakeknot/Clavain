"""Pytest wrapper for comms-polish offline structural, compact-parity, and behavioral fixtures."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERIFIER = ROOT / "tests" / "skill-evals" / "comms-polish" / "verify_comms_polish.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_comms_polish", VERIFIER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_comms_polish_structure_and_compact_parity():
    mod = _load_verifier()
    results = mod.verify_structure_and_parity()
    expected_keys = {
        "skill_structural",
        "compact_structural",
        "compact_full_parity",
        "prompt_templates",
        "manifest_registration",
    }
    assert set(results) == expected_keys
    for key, val in results.items():
        assert val.startswith("PASS:"), f"{key} failed: {val}"


def test_comms_polish_offline_eval_fixtures():
    mod = _load_verifier()
    results = mod.verify_eval_cases()
    required_fixtures = {
        "CP-01-external-client-motive-leak",
        "CP-02-public-release-sha-preservation",
        "CP-03-sha-drop-regression-caught",
        "CP-04-internal-fleet-handoff-excluded",
        "CP-05-operator-status-report-excluded",
        "CP-06-private-draft-on-unscanned-neon-blocked",
        "CP-07-hard-2-round-cap-enforced",
        "CP-08-recursion-leaf-guard-refused",
        "CP-09-fail-closed-confidential-and-missing-sensitivity",
        "CP-10-fail-closed-missing-sensitivity",
        "CP-11-fail-closed-review-brief-and-checkpoint-excluded",
        "CP-12-fail-closed-missing-audience",
        "CP-13-substring-mutation-caught",
        "CP-14-wide-tokens-dropped-caught",
        "CP-15-no-fabrication-and-english-word-not-sha",
        "CP-16-leaf-guard-with-spaces-refused",
        "CP-17-invalid-rounds-and-leak-not-removed",
        "CP-18-leak-not-removed-returns-decision",
        "CP-19-leaked-phrase-date-excluded-from-preservation",
        "CP-20-missing-draft-after-rejected",
        "CP-21-trailing-period-and-slash-version-mutation-caught",
        "CP-22-version-moved-to-sentence-end-and-trailing-comma-currency-pass",
        "CP-23-currency-magnitude-suffix-mutation-caught",
        "CP-24-multiletter-currency-suffix-and-attached-code-caught",
        "hex_word_false_positive_guard",
    }
    assert set(results) == required_fixtures
    for key, val in results.items():
        assert val.startswith("PASS:"), f"{key} failed: {val}"


def test_comms_polish_public_hygiene():
    files = [
        ROOT / "skills" / "comms-polish" / "SKILL.md",
        ROOT / "skills" / "comms-polish" / "SKILL-compact.md",
        ROOT / "skills" / "comms-polish" / "references" / "blind-reader-prompt.md",
        ROOT / "tests" / "skill-evals" / "comms-polish" / "eval_cases.json",
        VERIFIER,
    ]
    needles = ("/ho" + "me/", "th" + "r_", "m" + "k-")
    for f in files:
        text = f.read_text(encoding="utf-8")
        for needle in needles:
            assert needle not in text, f"{needle!r} found in {f}"
