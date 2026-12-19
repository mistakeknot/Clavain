#!/usr/bin/env python3
"""Deterministic offline tests for the interim Funes lesson intake registry & pre-reveal injector.

Verifies:
  - config/elench-funes-registry.schema.json Draft 2020-12 validity
  - config/elench-funes-lessons.json shipped registry passes fail-closed verify with >= 3 G1 lessons
  - Idempotent re-ingest, tag merging, and fail-closed rejection of conflicting lesson_id
  - Tamper detection on registry_sha256 and per-lesson handoff_sha256
  - Values-blind sanitization enforcement (rejects local /home paths, HANDOFF.md, tokens, private classes)
  - Deterministic pre-reveal injection (funes.lesson_injection.v1) with pre_reveal_only=True and
    substitutes_for_tier1_review=False
  - CLI surface (`elench-route.py funes {init,ingest,verify,list,inject}`) exit-2 guards on NaN,
    tampered registries, and deeply nested JSON
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys

import jsonschema
import pytest

from elench.engine import build_funes_lesson_handoff, seal_prediction
from elench.funes import (
    FUNES_SCHEMA,
    _compute_registry_sha256,
    build_pre_reveal_injection,
    format_pre_reveal_injection_markdown,
    ingest_lesson_handoff,
    init_funes_registry,
    verify_funes_registry,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTE_SCRIPT = REPO_ROOT / "scripts" / "elench-route.py"
SHIPPED_REGISTRY = REPO_ROOT / "config" / "elench-funes-lessons.json"


def _run_funes(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-IB", str(ROUTE_SCRIPT), "funes", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _make_handoff(
    *,
    lesson_id: str = "lesson-test-01",
    task_class: str = "code_review_public_pilot",
    symptom: str = "Pipe into grep -q under pipefail fails open on large diff.",
    root_cause: str = "SIGPIPE 141 flips pipeline exit status to non-zero.",
    check: str = "Use here-string <<< instead of piping into grep -q.",
    confinement: str = "public_repo",
) -> dict:
    sealed = seal_prediction(
        {
            "case_id": "case-src-01",
            "predicted_root_causes": [root_cause],
            "proposed_change_summary": check,
            "likely_failure_modes": [symptom],
            "discriminating_check": check,
            "synthetic_exercise_output": None,
        },
        sealed_utc="2026-12-18T23:00:00Z",
    )
    sr = {
        "schema_version": "elench.shadow_record.v1",
        "record_id": "sr-test-01",
        "case_id": "case-src-01",
        "task_class": task_class,
        "specialist_model_id": "claude-opus-5-5",
        "specialist_effort": "high",
        "specialist_lab": "anthropic",
        "shadow_model_id": "gemini-4-neon",
        "shadow_effort": "xhigh",
        "shadow_lab": "google",
        "permitted_inputs_summary": "Public repo diff only.",
        "pre_reveal_prediction": sealed["pre_reveal_prediction"],
        "prediction_sha256": sealed["prediction_sha256"],
        "sealed_utc": sealed["sealed_utc"],
        "specialist_revealed_utc": "2026-12-18T23:10:00Z",
        "shipping_path_mutated": False,
        "substitutes_for_tier1_review": False,
        "agreement_score": 0.9,
        "shadow_critical_miss": False,
        "shadow_errors": [],
        "specialist_errors": [],
        "shadow_unique_catches": [],
        "unresolved_disagreement": False,
        "reusable_lesson_id": lesson_id,
        "reserved_transfer_case_id": "case-heldout-01",
        "decision_owner": "elench-lead",
    }
    return build_funes_lesson_handoff(
        shadow_record=sr,
        symptom_signature=symptom,
        root_cause=root_cause,
        repeatable_check=check,
        heldout_transfer_prompt="Verify unseen public PR for SIGPIPE fail-open.",
        confinement_class=confinement,
    )


def test_funes_schema_is_valid_draft_2020_12():
    jsonschema.Draft202012Validator.check_schema(FUNES_SCHEMA)


def test_shipped_funes_registry_verified_with_eight_lessons():
    reg = json.loads(SHIPPED_REGISTRY.read_text(encoding="utf-8"))
    receipt = verify_funes_registry(reg)
    assert receipt["verified"] is True
    assert receipt["compatible_epic"] == "mk-f313"
    assert receipt["lesson_count"] == 8
    assert receipt["active_lesson_count"] == 8
    ids = {item["lesson_id"] for item in reg["lessons"]}
    assert {
        "lesson-bash-pipefail-early-exit-and-fail-closed-defaults-v1",
        "lesson-full-file-lock-scope-and-projection-persistence-v1",
        "lesson-state-machine-lifecycle-bounds-and-external-writes-v1",
        "lesson-render-visibility-pose-solver-coupling-v1",
        "lesson-parametric-two-point-sensitivity-and-buffer-unit-probe-v1",
        "lesson-upstream-producer-schema-contract-audit-v1",
        "lesson-subprocess-sandbox-orphan-and-env-leak-audit-v1",
        "lesson-heuristic-negation-and-public-hygiene-audit-v1",
    }.issubset(ids)

    proc = _run_funes("verify", "--registry", str(SHIPPED_REGISTRY))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["registry_sha256"] == reg["registry_sha256"]


def test_ingest_idempotent_and_rejects_conflicting_lesson_id_and_tampering():
    reg0 = init_funes_registry(updated_utc="2026-12-19T08:00:00Z")
    h1 = _make_handoff(lesson_id="lesson-pipefail-v1")
    reg1 = ingest_lesson_handoff(
        reg0,
        h1,
        tags=["bash", "pipefail"],
        ingested_utc="2026-12-19T08:01:00Z",
    )
    # Identical re-ingest with same tags is idempotent
    reg1_dup = ingest_lesson_handoff(
        reg1,
        h1,
        tags=["pipefail", "bash"],
        ingested_utc="2026-12-19T08:02:00Z",
    )
    assert reg1_dup["registry_sha256"] == reg1["registry_sha256"]

    # Adding a new tag on identical handoff merges deterministically
    reg1_tag = ingest_lesson_handoff(
        reg1,
        h1,
        tags=["wrappers"],
        ingested_utc="2026-12-19T08:03:00Z",
    )
    assert reg1_tag["lessons"][0]["tags"] == ["bash", "pipefail", "wrappers"]

    # Divergent content under same lesson_id fails closed
    h1_conflict = _make_handoff(
        lesson_id="lesson-pipefail-v1",
        root_cause="Different conflicting root cause.",
    )
    with pytest.raises(ValueError, match="conflicting_lesson_id"):
        ingest_lesson_handoff(reg1, h1_conflict)

    # Tampered registry_sha256 fails closed
    tampered_reg = copy.deepcopy(reg1)
    tampered_reg["lessons"][0]["root_cause"] = "altered"
    with pytest.raises(ValueError, match="tampered_funes_registry"):
        verify_funes_registry(tampered_reg)

    # Even if attacker recomputes a valid registry_sha256, per-lesson handoff_sha256 catches tampering
    tampered_reg["registry_sha256"] = _compute_registry_sha256(tampered_reg)
    with pytest.raises(ValueError, match="tampered_lesson_handoff_sha"):
        verify_funes_registry(tampered_reg)

    # Duplicate lesson_id with recomputed valid registry_sha256 fails closed
    dup_reg = copy.deepcopy(reg1)
    dup_reg["lessons"].append(copy.deepcopy(dup_reg["lessons"][0]))
    dup_reg["registry_sha256"] = _compute_registry_sha256(dup_reg)
    with pytest.raises(ValueError, match="duplicate_lesson_id"):
        verify_funes_registry(dup_reg)

    # Inactive lessons are excluded from pre-reveal injection
    inactive_reg = copy.deepcopy(reg1)
    inactive_reg["lessons"][0]["active"] = False
    inactive_reg["registry_sha256"] = _compute_registry_sha256(inactive_reg)
    assert verify_funes_registry(inactive_reg)["active_lesson_count"] == 0
    assert build_pre_reveal_injection(inactive_reg)["lessons"] == []


def test_ingest_enforces_values_blind_sanitization_fail_closed():
    reg0 = init_funes_registry(updated_utc="2026-12-19T08:00:00Z")
    for bad_text, expected in (
        ("Read " + "/home/" + "alice/secret/file.py", "local_home_path"),
        ("Inspect HANDOFF.md for private details", "private_handoff_doc"),
        ("Leaked " + "ghp_" + "1234567890abcdef token", "credential_token_marker"),
        ("Contains private_non_repo data", "private_classification"),
    ):
        h_bad = _make_handoff(lesson_id="lesson-bad", root_cause=bad_text)
        with pytest.raises(ValueError, match=expected):
            ingest_lesson_handoff(reg0, h_bad)

    h_unsanitized = _make_handoff(lesson_id="lesson-unsan")
    h_unsanitized["sanitization_verified"] = False
    with pytest.raises(jsonschema.ValidationError):
        ingest_lesson_handoff(reg0, h_unsanitized)


def test_pre_reveal_injection_filtering_determinism_and_cli(tmp_path: Path):
    reg = json.loads(SHIPPED_REGISTRY.read_text(encoding="utf-8"))
    inj_all = build_pre_reveal_injection(reg)
    assert inj_all["pre_reveal_only"] is True
    assert inj_all["substitutes_for_tier1_review"] is False
    assert len(inj_all["lessons"]) == 8

    inj_cr = build_pre_reveal_injection(reg, task_class="code_review_public_pilot")
    assert len(inj_cr["lessons"]) == 6

    inj_bash = build_pre_reveal_injection(reg, tags=["bash"])
    assert inj_bash["injected_lesson_ids"] == [
        "lesson-bash-pipefail-early-exit-and-fail-closed-defaults-v1"
    ]
    md = format_pre_reveal_injection_markdown(inj_bash)
    assert inj_bash["injection_digest_sha256"] in md
    assert "lesson-bash-pipefail-early-exit-and-fail-closed-defaults-v1" in md

    # CLI inject JSON & Markdown
    p_json = _run_funes("inject", "--registry", str(SHIPPED_REGISTRY), "--tag", "lock_scope", "--json")
    assert p_json.returncode == 0, p_json.stderr
    parsed = json.loads(p_json.stdout)
    assert parsed["injected_lesson_ids"] == [
        "lesson-full-file-lock-scope-and-projection-persistence-v1"
    ]

    p_md = _run_funes("inject", "--registry", str(SHIPPED_REGISTRY), "--markdown")
    assert p_md.returncode == 0, p_md.stderr
    assert "Funes Pre-Reveal Shadow Checklist" in p_md.stdout

    # CLI list works cleanly
    p_list = _run_funes("list", "--registry", str(SHIPPED_REGISTRY))
    assert p_list.returncode == 0, p_list.stderr
    assert json.loads(p_list.stdout)["lesson_count"] == 8

    # CLI fails closed with exit 2 on NaN, tampered registry, and deep nesting (no traceback)
    nan_file = tmp_path / "nan.json"
    nan_file.write_text('{"x": NaN}', encoding="utf-8")
    p_nan = _run_funes("verify", "--registry", str(nan_file))
    assert p_nan.returncode == 2
    assert "non_finite_number" in p_nan.stderr

    deep_file = tmp_path / "deep.json"
    deep_file.write_text('{"a":' * 12000 + "1" + "}" * 12000, encoding="utf-8")
    p_deep = _run_funes("verify", "--registry", str(deep_file))
    assert p_deep.returncode == 2
    assert "Traceback" not in p_deep.stderr
    assert "internal_error:RecursionError" in p_deep.stderr
