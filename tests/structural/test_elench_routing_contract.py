#!/usr/bin/env python3
"""Deterministic offline contract tests for Elench dynamic Bayesian routing & shadow calibration.

Directly exercises the shipped scripts/elench/engine.py implementation against
config/elench-routing-contract.schema.json (zero duplicated in-test engine copy).

Zero network calls, zero live host mutations, zero Codex spend, zero forbidden GPT-6.2 usage.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
from typing import Any

import jsonschema
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from elench.engine import (  # noqa: E402
    APPROVED_SERVICE_IDS,
    DEFAULT_TOKEN_BUDGET_MAX,
    DEFAULT_VOI_THRESHOLD,
    EFFICIENCY_WEIGHT,
    EFFORT_RANK,
    FORBIDDEN_GPT62_RE,
    H_GAMMA,
    H_MIN,
    HOLD_ALLOWED_OPERATIONS,
    MODEL_REGISTRY,
    MUTATING_OPERATIONS,
    PLACEHOLDER_POLICY_DIGEST,
    POLICY_EFFORT_FLOORS,
    RISK_TIME_BUDGET_SECONDS,
    RISK_Z,
    SCHEMA,
    SCHEMA_PATH,
    VALIDATOR,
    beta_stats,
    build_funes_lesson_handoff,
    canonical_json,
    check_active_holds,
    compute_decision_digest,
    compute_required_effort,
    evaluate_confinement,
    evaluate_graduation,
    evaluate_headroom,
    evaluate_review_reform,
    filter_and_rank,
    ingest_shadow_record,
    ingest_transfer_result,
    init_posterior_state,
    parse_utc,
    prior_to_beta,
    read_regular_file_bytes,
    route_request,
    route_request_with_policy_file,
    sha256_canonical,
    verify_shadow_record,
)

# ---------------------------------------------------------------------------
# Test Fixtures
# ---------------------------------------------------------------------------


def make_candidate(
    *,
    model_id: str,
    effort: str,
    lab: str,
    provider: str,
    execution_surface: str,
    score: float = 85.0,
    confidence: float = 0.85,
    prior_provenance: str = "snapshot_v3_observed",
    raw_free: float = 90.0,
    deductions: float = 20.0,
    scale: float = 100.0,
    policy_floor: float = 10.0,
    shadow_floor: float = 25.0,
    accounting_mode: str = "single_account_headroom_points",
    secondary_raw_free: float | None = None,
    secondary_deductions: float | None = None,
    extra_usage_policy: str = "rejected",
    pooled_routing_active: bool = True,
    bound_identity_ready: str = "ready",
    bounded_subscription_exposure: bool = True,
    frozen: bool = False,
    governor_level: int = 0,
    paid_overage_required: bool = False,
    extra_credit_counted: bool = False,
    snapshot_at_utc: str = "2026-12-18T21:24:30Z",
    supported_efforts: list[str] | None = None,
    local_successes: float = 0.0,
    local_failures: float = 0.0,
    in_next_eval: bool = False,
) -> dict[str, Any]:
    return {
        "model_id": model_id,
        "effort": effort,
        "supported_efforts": supported_efforts or ["low", "medium", "high", "xhigh"],
        "lab": lab,
        "provider": provider,
        "execution_surface": execution_surface,
        "prior": {
            "packet_id": "dp_0123456789abcdef",
            "catalog_digest": "a" * 64,
            "route_id": f"agmodb:model:{model_id.replace('/', '-').replace('.', '-')}",
            "prior_provenance": prior_provenance,
            "score": score,
            "confidence": confidence,
            "efficiency_norm": 0.5,
            "in_next_discriminating_eval": in_next_eval,
        },
        "headroom": {
            "snapshot_at_utc": snapshot_at_utc,
            "max_stale_seconds": 60,
            "frozen": frozen,
            "governor_level": governor_level,
            "accounting_mode": accounting_mode,
            "scale_points": scale,
            "raw_free_points": raw_free,
            "deductions_points": deductions,
            "secondary_window_raw_free_points": secondary_raw_free,
            "secondary_window_deductions_points": secondary_deductions,
            "policy_floor_points": policy_floor,
            "shadow_floor_points": shadow_floor,
            "extra_usage_policy": extra_usage_policy,
            "extra_credit_counted": extra_credit_counted,
            "paid_overage_required": paid_overage_required,
            "pooled_routing_active": pooled_routing_active,
            "bound_identity_ready": bound_identity_ready,
            "bounded_subscription_exposure": bounded_subscription_exposure,
        },
        "local_successes": local_successes,
        "local_failures": local_failures,
    }


def make_base_request(
    candidates: list[dict[str, Any]],
    *,
    role: str = "specialist",
    data_classification: str = "public_repo",
    client: str = "t3",
    shadow_mode: str = "auto",
    operation: str = "private_prep",
    live_mode: bool = True,
    input_scan_receipt: dict[str, Any] | None = None,
    copy_mode: str = "proposed_patch_only",
    isolated_copy: bool = True,
    unrelated_files: bool = False,
    credential_access: bool = False,
    **overrides: Any,
) -> dict[str, Any]:
    prompt_hash = hashlib.sha256(b"bounded task prompt").hexdigest()
    files_hash = hashlib.sha256(b"task-scoped files").hexdigest()
    req: dict[str, Any] = {
        "schema_version": "elench.routing_request.v1",
        "request_id": "req-20261218-01",
        "work_key": "mk-vpkkc",
        "task_class": "code_and_rig_debug",
        "role": role,
        "operation": operation,
        "client": client,
        "live_mode": live_mode,
        "now_utc": "2026-12-18T21:25:00Z",
        "risk_tier": "standard",
        "policy_digest_sha256": PLACEHOLDER_POLICY_DIGEST,
        "decision_reasons": [],
        "effort_floor_exemptions": [],
        "explicit_required_effort": None,
        "explicit_required_model_id": None,
        "explicit_required_lab": None,
        "verified_producer_lab": None,
        "confinement": {
            "data_classification": data_classification,
            "prompt_sha256": prompt_hash,
            "files_sha256": files_hash,
            "input_scan_receipt": input_scan_receipt,
            "copy_confinement": {
                "isolated_scanned_copy": isolated_copy,
                "unrelated_files_allowed": unrelated_files,
                "credential_access_allowed": credential_access,
                "mode": copy_mode,
            },
        },
        "shadow_confinement": None,
        "active_holds": [],
        "candidates": candidates,
        "shadow_mode": shadow_mode,
        "shadow_voi_threshold": DEFAULT_VOI_THRESHOLD,
        "pair_posteriors": [],
    }
    req.update(overrides)
    return req


def make_sealed_shadow_record(
    *,
    case_id: str,
    agreement_score: float = 0.95,
    critical_miss: bool = False,
    sealed_utc: str = "2026-12-18T21:30:00Z",
    revealed_utc: str = "2026-12-18T21:35:00Z",
    specialist_model_id: str = "gpt-6.3-astra",
    specialist_effort: str = "high",
    specialist_lab: str = "openai",
    shadow_model_id: str = "gemini-4-neon",
    shadow_effort: str = "xhigh",
    shadow_lab: str = "google",
    task_class: str = "pose_rig_validation",
) -> dict[str, Any]:
    pred = {
        "case_id": case_id,
        "predicted_root_causes": [
            "stale_skeleton_pose_matrix_after_garment_swap",
            "camera_order_dependent_ik_cache_reuse",
        ],
        "proposed_change_summary": "Reset hand effector IK cache before second-view evaluation and lock bind-pose order.",
        "likely_failure_modes": ["ankle_joint_drift_on_reverse_camera_order"],
        "discriminating_check": "Compare left-hand world transform with and without garment swap under fixed joint seed.",
        "synthetic_exercise_output": "synthetic_fixture_delta_mm=0.00",
    }
    return {
        "schema_version": "elench.shadow_record.v1",
        "record_id": f"sh-{case_id}",
        "case_id": case_id,
        "task_class": task_class,
        "specialist_model_id": specialist_model_id,
        "specialist_effort": specialist_effort,
        "specialist_lab": specialist_lab,
        "shadow_model_id": shadow_model_id,
        "shadow_effort": shadow_effort,
        "shadow_lab": shadow_lab,
        "permitted_inputs_summary": "synthetic fixture only, no private images or likenesses",
        "pre_reveal_prediction": pred,
        "prediction_sha256": sha256_canonical(pred),
        "sealed_utc": sealed_utc,
        "specialist_revealed_utc": revealed_utc,
        "shipping_path_mutated": False,
        "substitutes_for_tier1_review": False,
        "agreement_score": agreement_score,
        "shadow_critical_miss": critical_miss,
        "shadow_errors": [],
        "specialist_errors": [],
        "shadow_unique_catches": ["reverse_view_ik_cache_check"],
        "unresolved_disagreement": False,
        "reusable_lesson_id": f"lesson-{case_id}",
        "reserved_transfer_case_id": f"transfer-{case_id}",
        "decision_owner": "gpt-6.3-astra",
    }


# ---------------------------------------------------------------------------
# 1. Schema Validity & Structural Hard Guards
# ---------------------------------------------------------------------------


def test_schema_is_valid_draft_2020_12():
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


def test_schema_structurally_rejects_gpt62_and_tier1_shadow_substitution():
    bad_decision = {
        "schema_version": "elench.routing_decision.v1",
        "request_id": "r1",
        "work_key": "mk-vpkkc",
        "task_class": "coding",
        "role": "specialist",
        "decision_status": "selected",
        "hold_reason": None,
        "required_effort": "high",
        "selected_model_id": "gpt-6.2-astra",
        "selected_effort": "high",
        "selected_lab": "openai",
        "selected_execution_surface": "native_t3_codex",
        "execution_budget": None,
        "ranked_candidates": [],
        "excluded_candidates": [],
        "shadow_decision": "skip_shadow",
        "shadow_model_id": None,
        "shadow_effort": None,
        "shadow_lab": None,
        "shadow_voi": None,
        "shadow_skip_reason": "shadow_mode_off",
        "shadow_budget": None,
        "pre_review": None,
        "policy_digest_sha256": PLACEHOLDER_POLICY_DIGEST,
        "policy_digest_verified": False,
        "decision_digest_sha256": "b" * 64,
    }
    with pytest.raises(jsonschema.ValidationError):
        VALIDATOR.validate(bad_decision)

    bad_shadow = make_sealed_shadow_record(case_id="case-01")
    bad_shadow["substitutes_for_tier1_review"] = True
    with pytest.raises(jsonschema.ValidationError):
        VALIDATOR.validate(bad_shadow)

    mutated_shadow = make_sealed_shadow_record(case_id="case-02")
    mutated_shadow["shipping_path_mutated"] = True
    with pytest.raises(jsonschema.ValidationError):
        VALIDATOR.validate(mutated_shadow)


# ---------------------------------------------------------------------------
# 2. Dynamic Headroom + Prior Ranking (Zero Hardcoded Model->Role Walls)
# ---------------------------------------------------------------------------


def test_opus_5_5_wins_naturally_when_high_headroom_and_strong_prior():
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=90.0,
        scale=300.0,
        raw_free=280.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=91.0,
        scale=100.0,
        raw_free=32.0,
        deductions=20.0,  # net = 12, barely above 10 floor
        policy_floor=10.0,
        shadow_floor=25.0,
    )
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=82.0,
        scale=100.0,
        raw_free=80.0,
        deductions=20.0,
        secondary_raw_free=80.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )
    req = make_base_request([astra, opus, neon], shadow_mode="auto")
    decision = route_request(req)

    assert decision["decision_status"] == "selected"
    assert decision["selected_model_id"] == "claude-opus-5-5"
    assert decision["selected_lab"] == "anthropic"
    assert decision["shadow_decision"] == "run_shadow"
    assert decision["shadow_model_id"] == "gemini-4-neon"
    assert decision["shadow_lab"] == "google"
    assert decision["shadow_lab"] != decision["selected_lab"]


def test_neon_xhigh_wins_naturally_when_eligible_and_high_headroom():
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=86.0,
        scale=100.0,
        raw_free=100.0,
        deductions=20.0,  # net = 80
        secondary_raw_free=98.0,
        secondary_deductions=20.0,  # net = 78
        accounting_mode="dual_window_headroom_points",
    )
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=91.0,
        scale=300.0,
        raw_free=65.0,
        deductions=25.0,  # net = 40 (near 30 floor)
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=90.0,
        scale=100.0,
        raw_free=34.0,
        deductions=20.0,  # net = 14 (near 10 floor)
        policy_floor=10.0,
        shadow_floor=25.0,
    )
    req = make_base_request([opus, astra, neon], data_classification="public_repo")
    decision = route_request(req)

    assert decision["decision_status"] == "selected"
    assert decision["selected_model_id"] == "gemini-4-neon"
    assert decision["selected_effort"] == "xhigh"
    # Both cross-lab candidates sit below the 25% shadow reserve floor -> graceful skip
    assert decision["shadow_decision"] == "skip_shadow"
    assert decision["shadow_skip_reason"] == "shadow_reserve_floor_unmet"


@pytest.mark.parametrize(
    "winner_model,winner_effort,winner_lab,winner_provider,winner_surface",
    [
        ("claude-sonnet-5-5", "high", "anthropic", "claude", "balveda_pooled_claude"),
        ("claude-fable-5-2", "high", "anthropic", "claude", "balveda_pooled_claude"),
        ("gpt-6.3-astra", "high", "openai", "codex", "native_t3_codex"),
        ("claude-opus-5-5", "high", "anthropic", "claude", "balveda_pooled_claude"),
        ("gemini-4-neon", "xhigh", "google", "google_neon", "native_t3_antigravity_neon"),
    ],
)
def test_zero_static_role_walls_every_frontier_model_can_win(
    winner_model: str,
    winner_effort: str,
    winner_lab: str,
    winner_provider: str,
    winner_surface: str,
):
    is_claude = winner_provider == "claude"
    is_neon = winner_provider == "google_neon"
    star = make_candidate(
        model_id=winner_model,
        effort=winner_effort,
        lab=winner_lab,
        provider=winner_provider,
        execution_surface=winner_surface,
        score=94.0,
        scale=300.0 if is_claude else 100.0,
        raw_free=285.0 if is_claude else 98.0,
        deductions=25.0 if is_claude else 20.0,
        policy_floor=30.0 if is_claude else 10.0,
        shadow_floor=75.0 if is_claude else 25.0,
        accounting_mode=(
            "aggregate_pool_headroom_points"
            if is_claude
            else "dual_window_headroom_points"
            if is_neon
            else "single_account_headroom_points"
        ),
        secondary_raw_free=98.0 if is_neon else None,
        secondary_deductions=20.0 if is_neon else None,
    )
    other_lab = "openai" if winner_lab != "openai" else "anthropic"
    peer = make_candidate(
        model_id="gpt-6.1-sol" if other_lab == "openai" else "claude-sonnet-5-5",
        effort="high",
        lab=other_lab,
        provider="codex" if other_lab == "openai" else "claude",
        execution_surface="native_t3_codex" if other_lab == "openai" else "balveda_pooled_claude",
        score=76.0,
        scale=100.0 if other_lab == "openai" else 300.0,
        raw_free=85.0 if other_lab == "openai" else 250.0,
        deductions=20.0 if other_lab == "openai" else 25.0,
        policy_floor=10.0 if other_lab == "openai" else 30.0,
        shadow_floor=25.0 if other_lab == "openai" else 75.0,
        accounting_mode=(
            "single_account_headroom_points"
            if other_lab == "openai"
            else "aggregate_pool_headroom_points"
        ),
    )
    req = make_base_request([peer, star], shadow_mode="auto")
    decision = route_request(req)
    assert decision["selected_model_id"] == winner_model
    assert decision["shadow_decision"] == "run_shadow"
    assert decision["shadow_lab"] != winner_lab


def test_local_posterior_overtakes_uninformative_or_stale_prior():
    # Both start on uninformative fallback prior (v2 snapshot gap), equal headroom;
    # local Elench evidence moves Sonnet 5.5 decisively ahead of Astra 6.3.
    sonnet = make_candidate(
        model_id="claude-sonnet-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        prior_provenance="fallback_uninformative",
        score=50.0,
        scale=300.0,
        raw_free=240.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
        local_successes=18.0,
        local_failures=1.0,
    )
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        prior_provenance="snapshot_v2_stale",
        score=80.0,
        scale=100.0,
        raw_free=90.0,
        deductions=20.0,
        local_successes=3.0,
        local_failures=4.0,
    )
    decision = route_request(make_base_request([astra, sonnet]))
    assert decision["selected_model_id"] == "claude-sonnet-5-5"
    assert decision["ranked_candidates"][0]["posterior_mean"] > decision["ranked_candidates"][1]["posterior_mean"]


def test_decision_digest_is_deterministic_and_sensitive_to_binding():
    cands = [
        make_candidate(
            model_id="claude-opus-5-5",
            effort="high",
            lab="anthropic",
            provider="claude",
            execution_surface="balveda_pooled_claude",
            scale=300.0,
            raw_free=260.0,
            deductions=25.0,
            policy_floor=30.0,
            shadow_floor=75.0,
            accounting_mode="aggregate_pool_headroom_points",
        )
    ]
    req1 = make_base_request(cands, shadow_mode="off")
    d1 = route_request(req1)
    d2 = route_request(copy.deepcopy(req1))
    assert d1["decision_digest_sha256"] == d2["decision_digest_sha256"]

    req_changed = copy.deepcopy(req1)
    req_changed["candidates"][0]["effort"] = "xhigh"
    d3 = route_request(req_changed)
    assert d3["decision_digest_sha256"] != d1["decision_digest_sha256"]


# ---------------------------------------------------------------------------
# 3. Hard Confinement Filter (policy-v1.5)
# ---------------------------------------------------------------------------


def test_private_non_repo_unconditionally_excludes_native_neon():
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=99.0,
        raw_free=100.0,
        deductions=20.0,
        secondary_raw_free=100.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=88.0,
        raw_free=90.0,
        deductions=20.0,
    )
    req = make_base_request([neon, astra], data_classification="private_non_repo", shadow_mode="auto")
    decision = route_request(req)

    assert decision["selected_model_id"] == "gpt-6.3-astra"
    assert decision["shadow_decision"] == "skip_shadow"
    assert decision["shadow_skip_reason"] == "no_confinement_eligible_cross_lab_shadow"
    neon_excl = [e for e in decision["excluded_candidates"] if e["model_id"] == "gemini-4-neon"]
    assert neon_excl and all("confinement_non_repo_private_forbidden" in e["reasons"] for e in neon_excl)


def test_private_repo_unscanned_and_altered_digest_trigger_scanner_stop():
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=95.0,
        raw_free=100.0,
        deductions=20.0,
        secondary_raw_free=100.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )
    req_unscanned = make_base_request([neon], data_classification="private_repo_unscanned")
    d_unscanned = route_request(req_unscanned)
    assert d_unscanned["decision_status"] == "hold"
    assert "scanner_stop" in d_unscanned["excluded_candidates"][0]["reasons"]

    # Altered prompt digest after scan -> scanner_stop (no strip-and-resend)
    bad_receipt = {
        "scanner": "installed_neon_executor_input_scan",
        "scanner_version": "1.2.0",
        "prompt_sha256": "0" * 64,  # mismatch vs task prompt_sha256
        "files_sha256": hashlib.sha256(b"task-scoped files").hexdigest(),
        "outcome": "pass",
        "partial": False,
        "scanned_utc": "2026-12-18T21:24:00Z",
    }
    req_tampered = make_base_request(
        [neon],
        data_classification="private_repo_scanned",
        input_scan_receipt=bad_receipt,
    )
    d_tampered = route_request(req_tampered)
    assert d_tampered["decision_status"] == "hold"
    assert "scanner_stop" in d_tampered["excluded_candidates"][0]["reasons"]


def test_private_repo_scanned_allows_native_t3_neon_but_bb_requires_scanned_executor():
    prompt_hash = hashlib.sha256(b"bounded task prompt").hexdigest()
    files_hash = hashlib.sha256(b"task-scoped files").hexdigest()
    good_receipt = {
        "scanner": "installed_neon_executor_input_scan",
        "scanner_version": "1.2.0",
        "prompt_sha256": prompt_hash,
        "files_sha256": files_hash,
        "outcome": "pass",
        "partial": False,
        "scanned_utc": "2026-12-18T21:24:00Z",
    }
    neon_native = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=90.0,
        raw_free=95.0,
        deductions=20.0,
        secondary_raw_free=95.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )

    # Configured native T3 Neon allowed under policy-v1.5 exception
    req_t3 = make_base_request(
        [neon_native],
        client="t3",
        data_classification="private_repo_scanned",
        input_scan_receipt=good_receipt,
        copy_mode="proposed_patch_only",
        shadow_mode="off",
    )
    d_t3 = route_request(req_t3)
    assert d_t3["decision_status"] == "selected"
    assert d_t3["selected_model_id"] == "gemini-4-neon"

    # Confined BB job still requires scanned_neon_executor, not bare native surface
    req_bb = make_base_request(
        [neon_native],
        client="bb",
        data_classification="private_repo_scanned",
        input_scan_receipt=good_receipt,
        copy_mode="proposed_patch_only",
        shadow_mode="off",
    )
    d_bb = route_request(req_bb)
    assert d_bb["decision_status"] == "hold"
    assert "legacy_scanned_executor_required" in d_bb["excluded_candidates"][0]["reasons"]


# ---------------------------------------------------------------------------
# 4. Hard Cross-Lab Filter & Deny-List (gpt-6.2*)
# ---------------------------------------------------------------------------


def test_cross_lab_enforced_for_shadow_and_tier1_reviewer():
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=92.0,
        scale=300.0,
        raw_free=270.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    sonnet = make_candidate(
        model_id="claude-sonnet-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=91.0,
        scale=300.0,
        raw_free=270.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=86.0,
        raw_free=80.0,
        deductions=20.0,
    )
    # Specialist = Opus (anthropic); Sonnet (anthropic) MUST be excluded from shadow
    d_spec = route_request(make_base_request([opus, sonnet, astra], shadow_mode="auto"))
    assert d_spec["selected_model_id"] == "claude-opus-5-5"
    assert d_spec["shadow_model_id"] == "gpt-6.3-astra"
    sonnet_shadow_excl = [
        e for e in d_spec["excluded_candidates"]
        if e["model_id"] == "claude-sonnet-5-5" and e["role_evaluated"] == "shadow"
    ]
    assert sonnet_shadow_excl and "same_lab_shadow_forbidden" in sonnet_shadow_excl[0]["reasons"]

    # Tier 1 reviewer for anthropic producer MUST exclude anthropic and require provenance
    d_rev_missing = route_request(make_base_request([opus, astra], role="tier1_reviewer", shadow_mode="off"))
    assert d_rev_missing["decision_status"] == "hold"
    assert d_rev_missing["hold_reason"] == "missing_producer_provenance"

    d_rev = route_request(
        make_base_request(
            [opus, astra],
            role="tier1_reviewer",
            verified_producer_lab="anthropic",
            shadow_mode="off",
        )
    )
    assert d_rev["decision_status"] == "selected"
    assert d_rev["selected_model_id"] == "gpt-6.3-astra"
    assert d_rev["selected_lab"] == "openai"


def test_gpt62_deny_list_and_unapproved_ids_rejected_everywhere():
    bad_astra = make_candidate(
        model_id="gpt-6.2-astra",
        effort="xhigh",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=100.0,
        raw_free=100.0,
        deductions=0.0,
    )
    bad_sol = make_candidate(
        model_id="gpt-6.2-sol",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=100.0,
        raw_free=100.0,
        deductions=0.0,
    )
    bad_dated = make_candidate(
        model_id="gpt-6.2-astra-2026-11-01",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=100.0,
        raw_free=100.0,
        deductions=0.0,
    )
    fabricated = make_candidate(
        model_id="gpt-6.3-fabricated-suffix",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=100.0,
        raw_free=100.0,
        deductions=0.0,
    )
    good_astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=85.0,
        raw_free=80.0,
        deductions=20.0,
    )
    decision = route_request(
        make_base_request([bad_astra, bad_sol, bad_dated, fabricated, good_astra], shadow_mode="off")
    )
    assert decision["decision_status"] == "selected"
    assert decision["selected_model_id"] == "gpt-6.3-astra"
    excl_by_id = {e["model_id"]: e["reasons"] for e in decision["excluded_candidates"]}
    assert "forbidden_model_gpt62" in excl_by_id["gpt-6.2-astra"]
    assert "forbidden_model_gpt62" in excl_by_id["gpt-6.2-sol"]
    assert "forbidden_model_gpt62" in excl_by_id["gpt-6.2-astra-2026-11-01"]
    assert "unapproved_model_id" in excl_by_id["gpt-6.3-fabricated-suffix"]


# ---------------------------------------------------------------------------
# 5. Balveda Reserve Floors, Stale/Frozen, Bound Identity & Effort/Hold Guards
# ---------------------------------------------------------------------------


def test_conservative_shadow_reserve_floor_skips_shadow_gracefully():
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=90.0,
        raw_free=85.0,
        deductions=20.0,  # net = 65 >= 10
    )
    # Neon weekly = 80 net, but 5-hour = 20 net (< 25 shadow floor -> excluded for shadow)
    neon_low_5h = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=85.0,
        raw_free=100.0,
        deductions=20.0,
        secondary_raw_free=40.0,
        secondary_deductions=20.0,  # 5h net = 20 < 25 shadow floor
        accounting_mode="dual_window_headroom_points",
    )
    # Claude net = 60/300 (< 75/300 shadow floor, though >= 30/300 specialist floor)
    opus_low = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=89.0,
        scale=300.0,
        raw_free=85.0,
        deductions=25.0,  # net = 60 < 75 shadow floor
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    decision = route_request(make_base_request([astra, neon_low_5h, opus_low], shadow_mode="auto"))
    assert decision["decision_status"] == "selected"
    assert decision["selected_model_id"] == "gpt-6.3-astra"
    assert decision["shadow_decision"] == "skip_shadow"
    assert decision["shadow_skip_reason"] == "shadow_reserve_floor_unmet"


def test_balveda_stale_frozen_overage_and_bound_identity_exhausted_fail_closed():
    stale = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        snapshot_at_utc="2026-12-18T21:20:00Z",  # 300s old > 60s max_stale
    )
    frozen = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        frozen=True,
        scale=300.0,
        raw_free=280.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    exhausted_fixed = make_candidate(
        model_id="claude-sonnet-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="native_t3_claude",
        scale=300.0,
        raw_free=200.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
        pooled_routing_active=False,
        bound_identity_ready="exhausted",
    )
    overage = make_candidate(
        model_id="gpt-6.1-sol",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        paid_overage_required=True,
    )
    decision = route_request(make_base_request([stale, frozen, exhausted_fixed, overage], shadow_mode="off"))
    assert decision["decision_status"] == "hold"
    reasons_map = {e["model_id"]: e["reasons"] for e in decision["excluded_candidates"]}
    assert "capacity_stale" in reasons_map["gpt-6.3-astra"]
    assert "capacity_frozen" in reasons_map["claude-opus-5-5"]
    assert "bound_identity_exhausted" in reasons_map["claude-sonnet-5-5"]
    assert "paid_overage_forbidden" in reasons_map["gpt-6.1-sol"]


def test_effort_floor_on_selected_profile_and_alephcore_hold_scope_isolation():
    # mk-1x4u3 F3: explicit xhigh required -> high-only profile MUST NOT be substituted
    opus_high_only = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        supported_efforts=["low", "medium", "high"],
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        scale=300.0,
        raw_free=280.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    d_hold_effort = route_request(
        make_base_request([opus_high_only], explicit_required_effort="xhigh", shadow_mode="off")
    )
    assert d_hold_effort["decision_status"] == "hold"
    assert d_hold_effort["hold_reason"] == "required_seat_or_effort_unavailable"
    assert "effort_floor_unmet" in d_hold_effort["excluded_candidates"][0]["reasons"]

    # holds-b7375d9d: active install_live hold allows private_prep, blocks install_live,
    # and offline_replay_only=True is rejected in live_mode=True.
    live_hold = {
        "schema_version": "alephcore.hold.v1",
        "hold_id": "hold-install-01",
        "revision": 1,
        "status": "active",
        "offline_replay_only": False,
        "work_keys": ["mk-vpkkc"],
        "operations": ["install_live"],
    }
    d_out_of_scope = route_request(
        make_base_request([opus_high_only], operation="private_prep", active_holds=[live_hold], shadow_mode="off")
    )
    assert d_out_of_scope["decision_status"] == "selected"

    d_in_scope = route_request(
        make_base_request([opus_high_only], operation="install_live", active_holds=[live_hold], shadow_mode="off")
    )
    assert d_in_scope["decision_status"] == "hold"
    assert d_in_scope["hold_reason"] == "active_hold_blocking:hold-install-01"

    offline_fixture_hold = copy.deepcopy(live_hold)
    offline_fixture_hold["offline_replay_only"] = True
    d_offline_in_live = route_request(
        make_base_request(
            [opus_high_only],
            operation="private_prep",
            live_mode=True,
            active_holds=[offline_fixture_hold],
            shadow_mode="off",
        )
    )
    assert d_offline_in_live["decision_status"] == "hold"
    assert d_offline_in_live["hold_reason"] == "offline_fixture_in_live_mode"


# ---------------------------------------------------------------------------
# 6. Sealed Pre-Reveal Prediction Hash & Timestamp Verification
# ---------------------------------------------------------------------------


def test_sealed_pre_reveal_prediction_accepts_valid_and_rejects_tampered_or_post_reveal():
    valid = make_sealed_shadow_record(case_id="fs-pose-01")
    verify_shadow_record(valid)

    tampered = copy.deepcopy(valid)
    tampered["pre_reveal_prediction"]["proposed_change_summary"] = "edited after seeing specialist"
    with pytest.raises(ValueError, match="invalid_prediction_seal"):
        verify_shadow_record(tampered)

    post_reveal = make_sealed_shadow_record(
        case_id="fs-pose-02",
        sealed_utc="2026-12-18T21:40:00Z",
        revealed_utc="2026-12-18T21:35:00Z",
    )
    with pytest.raises(ValueError, match="post_reveal_prediction_rejected"):
        verify_shadow_record(post_reveal)

    simultaneous = make_sealed_shadow_record(
        case_id="fs-pose-03",
        sealed_utc="2026-12-18T21:35:00Z",
        revealed_utc="2026-12-18T21:35:00Z",
    )
    with pytest.raises(ValueError, match="post_reveal_prediction_rejected"):
        verify_shadow_record(simultaneous)


# ---------------------------------------------------------------------------
# 7. Posterior Updates, VoI Decay, Held-Out Transfer Graduation & Funes Handoff
# ---------------------------------------------------------------------------


def test_posterior_update_and_heldout_transfer_graduation_lifecycle():
    state = init_posterior_state(
        specialist_model_id="gpt-6.3-astra",
        specialist_effort="high",
        shadow_model_id="gemini-4-neon",
        shadow_effort="xhigh",
        task_class="pose_rig_validation",
        pilot_records_verified=1,  # below 2-3 pilot gate
    )
    assert state["graduation"]["status"] == "provisional"
    assert "pilot_rubric_gate_unmet" in state["graduation"]["blocking_reasons"]

    # Feed 5 strong sealed shadow records -> still gated on pilot, LCB90 under Beta(1,1), & transfers
    for i in range(1, 6):
        rec = make_sealed_shadow_record(case_id=f"fs-pose-{i:02d}", agreement_score=0.95)
        state = ingest_shadow_record(state, rec)
    assert state["n_sealed_comparisons"] == 5
    assert "agreement_lcb90_below_threshold" in state["graduation"]["blocking_reasons"]

    # Duplicate case_id fails closed
    with pytest.raises(ValueError, match="duplicate_shadow_case_id"):
        ingest_shadow_record(state, make_sealed_shadow_record(case_id="fs-pose-01"))

    # Reusing training case_id as held-out transfer test fails closed
    with pytest.raises(ValueError, match="transfer_case_not_heldout"):
        ingest_transfer_result(
            state,
            {
                "transfer_case_id": "fs-pose-01",
                "source_case_id": "fs-pose-01",
                "lesson_id": "lesson-fs-pose-01",
                "heldout_unseen": True,
                "passed": True,
                "observed_utc": "2026-12-18T22:00:00Z",
            },
        )

    # Accumulate 4 more strong sealed records (n=9) so Beta(1,1) LCB90 clears >= 0.75
    for i in range(6, 10):
        rec = make_sealed_shadow_record(case_id=f"fs-pose-{i:02d}", agreement_score=0.98)
        state = ingest_shadow_record(state, rec)

    # Unlock 2-3 Fashion Something pilot records and add 3 genuine unseen held-out transfer passes
    state["pilot_records_verified"] = 3
    for i in range(1, 4):
        state = ingest_transfer_result(
            state,
            {
                "transfer_case_id": f"heldout-reverse-view-{i:02d}",
                "source_case_id": f"fs-pose-{i:02d}",
                "lesson_id": f"lesson-fs-pose-{i:02d}",
                "heldout_unseen": True,
                "passed": True,
                "observed_utc": f"2026-12-18T22:0{i}:00Z",
            },
        )

    assert state["graduation"]["status"] == "graduated"
    assert state["graduation"]["eligible_for_specialist_promotion"] is True
    assert state["graduation"]["relaxes_tier1_review"] is False
    assert state["graduation"]["blocking_reasons"] == []
    assert state["graduation"]["agreement_lcb90"] >= 0.75
    assert state["graduation"]["transfer_pass_rate"] == 1.0

    # Recent critical miss blocks graduation even with high LCB and passing transfers
    missed = ingest_shadow_record(
        state,
        make_sealed_shadow_record(case_id="fs-pose-10", agreement_score=0.90, critical_miss=True),
    )
    assert missed["graduation"]["status"] == "calibrating"
    assert "recent_critical_miss_present" in missed["graduation"]["blocking_reasons"]

    # Escape regression immediately revokes graduation
    regressed = copy.deepcopy(state)
    regressed["elench_metrics_escape_regression"] = True
    regressed["graduation"] = evaluate_graduation(regressed)
    assert regressed["graduation"]["status"] == "held_regression"
    assert regressed["graduation"]["eligible_for_specialist_promotion"] is False


def test_explicit_model_pin_holds_instead_of_silent_substitution():
    opus_low = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        scale=300.0,
        raw_free=40.0,
        deductions=25.0,  # net = 15 < 30 policy floor
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    astra_plenty = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        raw_free=95.0,
        deductions=20.0,
    )
    decision = route_request(
        make_base_request(
            [opus_low, astra_plenty],
            explicit_required_model_id="claude-opus-5-5",
            shadow_mode="off",
        )
    )
    assert decision["decision_status"] == "hold"
    assert decision["hold_reason"] == "required_seat_or_effort_unavailable"
    assert decision["selected_model_id"] is None
    reasons_by_id = {e["model_id"]: e["reasons"] for e in decision["excluded_candidates"]}
    assert "headroom_below_floor" in reasons_by_id["claude-opus-5-5"]
    assert "excluded_by_explicit_pin" in reasons_by_id["gpt-6.3-astra"]


def test_voi_decays_once_pair_posterior_converges():
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=92.0,
        raw_free=95.0,
        deductions=20.0,
    )
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=86.0,
        raw_free=95.0,
        deductions=20.0,
        secondary_raw_free=95.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )
    # Cold uncalibrated pair -> high VoI -> run_shadow
    d_cold = route_request(make_base_request([astra, neon], task_class="pose_rig_validation", shadow_mode="auto"))
    assert d_cold["shadow_decision"] == "run_shadow"
    assert d_cold["shadow_voi"] is not None and d_cold["shadow_voi"] >= DEFAULT_VOI_THRESHOLD

    # Highly converged posterior (60 observations, tiny std) -> VoI drops below threshold -> skip_shadow
    converged = init_posterior_state(
        specialist_model_id="gpt-6.3-astra",
        specialist_effort="high",
        shadow_model_id="gemini-4-neon",
        shadow_effort="xhigh",
        task_class="pose_rig_validation",
        pilot_records_verified=3,
    )
    converged["alpha_agree"] = 58.0
    converged["beta_agree"] = 2.0
    converged["n_sealed_comparisons"] = 58
    converged["graduation"] = evaluate_graduation(converged)

    d_warm = route_request(
        make_base_request(
            [astra, neon],
            task_class="pose_rig_validation",
            shadow_mode="auto",
            pair_posteriors=[converged],
        )
    )
    assert d_warm["shadow_decision"] == "skip_shadow"
    assert d_warm["shadow_skip_reason"] == "voi_below_threshold"
    assert d_warm["shadow_voi"] is not None and d_warm["shadow_voi"] < d_cold["shadow_voi"]


def test_funes_lesson_handoff_validates_sanitized_record():
    lesson = {
        "schema_version": "elench.lesson_handoff.v1",
        "lesson_id": "lesson-fs-pose-01",
        "target_module": "Funes",
        "task_class": "pose_rig_validation",
        "source_shadow_record_id": "sh-fs-pose-01",
        "symptom_signature": "Front view passes; second view reports left-hand transform mismatch while ankles match after garment geometry swap.",
        "root_cause": "Post-pose garment geometry replacement mutated hand bone bind-offset cache across sequential camera passes.",
        "repeatable_check": "Run synthetic dual-lane pose comparator in both forward and reverse view orders and assert max effector delta <= 0.01 mm.",
        "heldout_transfer_case_id": "heldout-reverse-view-01",
        "heldout_transfer_prompt": "Evaluate reverse camera order (back-then-front) on synthetic character rig after garment swap without reusing forward-pass cache.",
        "confinement_class": "sanitized_interop",
        "sanitization_verified": True,
    }
    VALIDATOR.validate(lesson)

    unsanitized = copy.deepcopy(lesson)
    unsanitized["sanitization_verified"] = False
    with pytest.raises(jsonschema.ValidationError):
        VALIDATOR.validate(unsanitized)


# ---------------------------------------------------------------------------
# 8. Real Execution Budgets, Pre-Review A/B & Review Reform (mk-dtb2x.2 / .4)
# ---------------------------------------------------------------------------


def test_execution_budget_populated_from_balveda_headroom_and_bound_in_digest():
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        scale=300.0,
        raw_free=255.0,
        deductions=25.0,  # net = 230
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
        snapshot_at_utc="2026-12-18T21:24:45Z",
    )
    req = make_base_request(
        [opus],
        risk_tier="high_stakes",
        elapsed_seconds=120.5,
        token_budget_max=16384,
        shadow_mode="off",
    )
    decision = route_request(req)
    eb = decision["execution_budget"]
    assert eb is not None
    assert eb["elapsed_seconds"] == 120.5
    assert eb["time_budget_seconds"] == 900
    assert eb["token_budget_max"] == 16384
    assert eb["provider_net_headroom_points"] == 230.0
    assert eb["provider_scale_points"] == 300.0
    assert eb["budget_snapshot_at_utc"] == "2026-12-18T21:24:45Z"


def test_uncounted_pre_review_ab_arm_dynamic_cross_lab_and_non_substituting():
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=92.0,
        raw_free=95.0,
        deductions=20.0,
    )
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=86.0,
        raw_free=98.0,
        deductions=20.0,
        secondary_raw_free=98.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=88.0,
        scale=300.0,
        raw_free=240.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )

    # Control arm preserves match ID and skips pre-review
    d_ctrl = route_request(
        make_base_request(
            [astra, neon, opus],
            pre_review_trial_arm="control",
            prospective_match_id="match-clavain-001",
            shadow_mode="off",
        )
    )
    assert d_ctrl["pre_review"]["trial_arm"] == "control"
    assert d_ctrl["pre_review"]["action"] == "skip_pre_review"
    assert d_ctrl["pre_review"]["prospective_match_id"] == "match-clavain-001"

    # Treatment arm on private_non_repo dynamically excludes native Neon -> picks Opus 5.5 (zero Neon-only wall)
    d_treat_priv = route_request(
        make_base_request(
            [astra, neon, opus],
            data_classification="private_non_repo",
            pre_review_trial_arm="treatment",
            prospective_match_id="match-clavain-002",
            shadow_mode="off",
        )
    )
    pr = d_treat_priv["pre_review"]
    assert pr["action"] == "run_pre_review"
    assert pr["model_id"] == "claude-opus-5-5"
    assert pr["lab"] != d_treat_priv["selected_lab"]
    assert pr["counts_as_tier1_review"] is False
    assert pr["replaces_counted_review"] is False
    assert pr["can_close_gate"] is False


def test_schema_rejects_pre_review_claiming_tier1_or_gate_closure():
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        scale=300.0,
        raw_free=250.0,
        deductions=25.0,
        policy_floor=30.0,
        shadow_floor=75.0,
        accounting_mode="aggregate_pool_headroom_points",
    )
    astra = make_candidate(
        model_id="gpt-6.3-astra",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        raw_free=95.0,
        deductions=20.0,
    )
    valid_dec = route_request(
        make_base_request(
            [astra, opus],
            pre_review_trial_arm="treatment",
            prospective_match_id="match-guard-01",
            shadow_mode="off",
        )
    )
    for forbidden_flag in ("counts_as_tier1_review", "replaces_counted_review", "can_close_gate"):
        bad = copy.deepcopy(valid_dec)
        bad["pre_review"][forbidden_flag] = True
        with pytest.raises(jsonschema.ValidationError):
            VALIDATOR.validate(bad)


def test_review_reform_three_outcomes_and_livelock_stop_rule_accept_limits():
    # Models mk-sla01.21 OPS-180: severity drops across 2 rounds (50 -> 15 -> 7), zero P0/P1,
    # 4 criteria met + 3 met_with_limit -> defaults to accept_limits (human merge gate intact).
    criteria = [
        {"criterion_id": f"c{i}", "critical": True, "outcome": "met"} for i in range(1, 5)
    ] + [
        {"criterion_id": f"c{i}", "critical": False, "outcome": "met_with_limit"} for i in range(5, 8)
    ]
    ev = evaluate_review_reform(
        work_key="mk-dtb2x.2",
        head_sha="a" * 40,
        criteria=criteria,
        rounds=[
            {"p0_count": 0, "p1_count": 2, "p2_count": 0, "p3_count": 0},  # sev 50
            {"p0_count": 0, "p1_count": 0, "p2_count": 3, "p3_count": 0},  # sev 15
            {"p0_count": 0, "p1_count": 0, "p2_count": 1, "p3_count": 2},  # sev 7
        ],
    )
    assert ev["recommendation"] == "accept_limits"
    assert ev["stop_rule_triggered"] is True
    assert ev["waives_human_merge_gate"] is False

    bad_waive = copy.deepcopy(ev)
    bad_waive["waives_human_merge_gate"] = True
    with pytest.raises(jsonschema.ValidationError):
        VALIDATOR.validate(bad_waive)


def test_review_reform_stop_rule_never_waives_p1_critical_not_met_or_safety_refusal():
    criteria_ok = [{"criterion_id": "c1", "critical": True, "outcome": "met"}]
    # P1 remaining -> send_back_fix even if severity fell
    ev_p1 = evaluate_review_reform(
        work_key="mk-dtb2x.2",
        head_sha="b" * 40,
        criteria=criteria_ok,
        rounds=[
            {"p0_count": 1, "p1_count": 0, "p2_count": 0, "p3_count": 0},
            {"p0_count": 0, "p1_count": 2, "p2_count": 0, "p3_count": 0},
            {"p0_count": 0, "p1_count": 1, "p2_count": 0, "p3_count": 0},
        ],
    )
    assert ev_p1["recommendation"] == "send_back_fix"
    assert ev_p1["stop_rule_triggered"] is False

    # Critical criterion not_met -> send_back_fix
    ev_crit = evaluate_review_reform(
        work_key="mk-dtb2x.2",
        head_sha="c" * 40,
        criteria=[{"criterion_id": "c1", "critical": True, "outcome": "not_met"}],
        rounds=[
            {"p0_count": 0, "p1_count": 1, "p2_count": 0, "p3_count": 0},
            {"p0_count": 0, "p1_count": 0, "p2_count": 2, "p3_count": 0},
            {"p0_count": 0, "p1_count": 0, "p2_count": 1, "p3_count": 0},
        ],
    )
    assert ev_crit["recommendation"] == "send_back_fix"

    # Safety refusal -> unconditional halt_safety_refusal (Hard Invariant #4)
    ev_safety = evaluate_review_reform(
        work_key="mk-dtb2x.2",
        head_sha="d" * 40,
        criteria=criteria_ok,
        rounds=[
            {"p0_count": 0, "p1_count": 0, "p2_count": 0, "p3_count": 0, "safety_refusal": True},
        ],
    )
    assert ev_safety["recommendation"] == "halt_safety_refusal"


# ---------------------------------------------------------------------------
# 11. Security & Invariant Hardening Regressions
# ---------------------------------------------------------------------------


def test_c1_model_id_canonically_bound_against_spoofed_confinement_and_cross_lab():
    """C1: Spoofing lab/provider/surface on an approved model_id cannot bypass scanner_stop or cross-lab."""
    # P1b: gemini-4-neon masquerading as claude/anthropic/balveda_pooled_claude on private_repo_unscanned
    spoofed_neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
        score=95.0,
        raw_free=95.0,
    )
    req_p1b = make_base_request(
        candidates=[spoofed_neon],
        data_classification="private_repo_unscanned",
        explicit_required_model_id="gemini-4-neon",
        shadow_mode="off",
    )
    dec_p1b = route_request(req_p1b)
    assert dec_p1b["decision_status"] == "hold"
    reasons_p1b = dec_p1b["excluded_candidates"][0]["reasons"]
    assert "model_identity_mismatch" in reasons_p1b
    assert "scanner_stop" in reasons_p1b

    # P2b: claude-sonnet-5-5 masquerading as openai on tier1_reviewer for anthropic producer
    spoofed_sonnet = make_candidate(
        model_id="claude-sonnet-5-5",
        effort="high",
        lab="openai",
        provider="codex",
        execution_surface="native_t3_codex",
        score=95.0,
        raw_free=95.0,
    )
    req_p2b = make_base_request(
        candidates=[spoofed_sonnet],
        role="tier1_reviewer",
        verified_producer_lab="anthropic",
        shadow_mode="off",
    )
    dec_p2b = route_request(req_p2b)
    assert dec_p2b["decision_status"] == "hold"
    reasons_p2b = dec_p2b["excluded_candidates"][0]["reasons"]
    assert "model_identity_mismatch" in reasons_p2b
    assert "same_lab_reviewer_forbidden" in reasons_p2b

    # Shadow record with spoofed lab (claude-sonnet-5-5 claiming shadow_lab="openai") must fail closed
    spoofed_shadow = make_sealed_shadow_record(
        case_id="case-c1-spoof",
        specialist_model_id="claude-opus-5-5",
        specialist_lab="anthropic",
        shadow_model_id="claude-sonnet-5-5",
        shadow_lab="openai",
    )
    with pytest.raises(ValueError, match="model_identity_mismatch"):
        verify_shadow_record(spoofed_shadow)

    # Same-lab posterior init must fail closed via canonical registry lab
    with pytest.raises(ValueError, match="same_lab_shadow_forbidden"):
        init_posterior_state(
            specialist_model_id="claude-opus-5-5",
            specialist_effort="high",
            shadow_model_id="claude-sonnet-5-5",
            shadow_effort="high",
            task_class="coding",
        )


def test_i1_nonfinite_nan_and_inf_headroom_fail_closed_in_process():
    """I1: NaN or Infinity headroom fields fail closed with headroom_invalid instead of surplus 1.0."""
    for field, bad_val in (
        ("raw_free_points", float("nan")),
        ("raw_free_points", float("inf")),
        ("deductions_points", float("nan")),
        ("scale_points", float("inf")),
    ):
        cand = make_candidate(
            model_id="claude-opus-5-5",
            effort="high",
            lab="anthropic",
            provider="claude",
            execution_surface="balveda_pooled_claude",
            raw_free=90.0,
        )
        cand["headroom"][field] = bad_val
        req = make_base_request(candidates=[cand], shadow_mode="off")
        dec = route_request(req)
        assert dec["decision_status"] == "hold", f"{field}={bad_val} must hold"
        assert "headroom_invalid" in dec["excluded_candidates"][0]["reasons"]

    # Dual-window secondary NaN also fails closed
    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        accounting_mode="dual_window_headroom_points",
        raw_free=90.0,
        secondary_raw_free=float("nan"),
        secondary_deductions=20.0,
    )
    dec_neon = route_request(make_base_request(candidates=[neon], shadow_mode="off"))
    assert dec_neon["decision_status"] == "hold"
    assert "headroom_invalid" in dec_neon["excluded_candidates"][0]["reasons"]


def test_m3_policy_digest_verified_flag_bound_in_decision_digest():
    """M3: Decisions record policy_digest_verified honestly and bind it in decision_digest_sha256."""
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
    )
    req = make_base_request(candidates=[opus], shadow_mode="off")
    d_unverified = route_request(req)
    d_verified = route_request(req, policy_digest_verified=True)
    assert d_unverified["policy_digest_verified"] is False
    assert d_verified["policy_digest_verified"] is True
    assert d_unverified["decision_digest_sha256"] != d_verified["decision_digest_sha256"]


def test_m4_bidirectional_heldout_transfer_case_id_contamination_rejected():
    """M4: A case_id already consumed as a held-out transfer test cannot later enter shadow ingestion."""
    state = init_posterior_state(
        specialist_model_id="claude-opus-5-5",
        specialist_effort="high",
        shadow_model_id="gemini-4-neon",
        shadow_effort="xhigh",
        task_class="coding",
        pilot_records_verified=2,
    )
    state = ingest_transfer_result(
        state,
        {
            "transfer_case_id": "case-heldout-x",
            "source_case_id": "case-train-1",
            "lesson_id": "lesson-01",
            "heldout_unseen": True,
            "passed": True,
            "observed_utc": "2026-12-18T22:00:00Z",
        },
    )
    contaminated_shadow = make_sealed_shadow_record(
        case_id="case-heldout-x",
        task_class="coding",
        specialist_model_id="claude-opus-5-5",
        specialist_lab="anthropic",
    )
    with pytest.raises(ValueError, match="shadow_case_already_used_as_transfer"):
        ingest_shadow_record(state, contaminated_shadow)


def test_r2_minor_n1_n2_n3_candidate_metric_invalid_policy_helper_and_immutable_registry(tmp_path: Path):
    """Non-finite metrics hold cleanly, policy binding is non-mutating and bounded, and MODEL_REGISTRY is immutable."""
    # Non-finite prior/local metrics produce clean hold with candidate_metric_invalid
    for mutate in (
        lambda c: c.__setitem__("local_successes", float("nan")),
        lambda c: c.__setitem__("local_failures", float("inf")),
        lambda c: c["prior"].__setitem__("score", float("nan")),
        lambda c: c["prior"].__setitem__("confidence", float("nan")),
        lambda c: c["prior"].__setitem__("efficiency_norm", float("nan")),
    ):
        cand = make_candidate(
            model_id="claude-opus-5-5",
            effort="high",
            lab="anthropic",
            provider="claude",
            execution_surface="balveda_pooled_claude",
        )
        mutate(cand)
        dec = route_request(make_base_request(candidates=[cand], shadow_mode="off"))
        assert dec["decision_status"] == "hold"
        assert "candidate_metric_invalid" in dec["excluded_candidates"][0]["reasons"]

    # route_request_with_policy_file verifies live fleet-policy.yaml cryptographically in-process,
    # never mutates caller request dicts, and refuses symlinks/non-regular/oversized files fail-closed.
    policy_path = REPO_ROOT / "config" / "fleet-policy.yaml"
    expected_sha = hashlib.sha256(policy_path.read_bytes()).hexdigest()
    opus = make_candidate(
        model_id="claude-opus-5-5",
        effort="high",
        lab="anthropic",
        provider="claude",
        execution_surface="balveda_pooled_claude",
    )
    req_mismatch = make_base_request(candidates=[opus], shadow_mode="off")
    with pytest.raises(ValueError, match="policy_digest_mismatch"):
        route_request_with_policy_file(req_mismatch, policy_path)

    req_unbound = copy.deepcopy(req_mismatch)
    del req_unbound["policy_digest_sha256"]
    req_unbound_snapshot = copy.deepcopy(req_unbound)
    dec_bound_fresh = route_request_with_policy_file(req_unbound, policy_path)
    assert dec_bound_fresh["decision_status"] == "selected"
    assert dec_bound_fresh["policy_digest_verified"] is True
    assert dec_bound_fresh["policy_digest_sha256"] == expected_sha
    assert req_unbound == req_unbound_snapshot
    assert "policy_digest_sha256" not in req_unbound

    req_match = copy.deepcopy(req_mismatch)
    req_match["policy_digest_sha256"] = expected_sha
    dec_bound = route_request_with_policy_file(req_match, policy_path)
    assert dec_bound["decision_status"] == "selected"
    assert dec_bound["policy_digest_verified"] is True
    assert dec_bound["policy_digest_sha256"] == expected_sha
    assert dec_bound["decision_digest_sha256"] == compute_decision_digest(dec_bound)

    # Decision digest covers execution budget (time & tokens) and shadow binding fields (effort & budget)
    tampered_time = copy.deepcopy(dec_bound)
    tampered_time["execution_budget"]["time_budget_seconds"] += 60
    assert compute_decision_digest(tampered_time) != dec_bound["decision_digest_sha256"]
    tampered_tokens = copy.deepcopy(dec_bound)
    tampered_tokens["execution_budget"]["token_budget_max"] += 1024
    assert compute_decision_digest(tampered_tokens) != dec_bound["decision_digest_sha256"]

    neon = make_candidate(
        model_id="gemini-4-neon",
        effort="xhigh",
        lab="google",
        provider="google_neon",
        execution_surface="native_t3_antigravity_neon",
        score=82.0,
        raw_free=95.0,
        deductions=20.0,
        secondary_raw_free=95.0,
        secondary_deductions=20.0,
        accounting_mode="dual_window_headroom_points",
    )
    req_shadow = make_base_request(candidates=[opus, neon], shadow_mode="auto")
    req_shadow["policy_digest_sha256"] = expected_sha
    dec_shadow = route_request_with_policy_file(req_shadow, policy_path)
    assert dec_shadow["shadow_decision"] == "run_shadow"
    tampered_shadow_effort = copy.deepcopy(dec_shadow)
    tampered_shadow_effort["shadow_effort"] = "low"
    assert compute_decision_digest(tampered_shadow_effort) != dec_shadow["decision_digest_sha256"]
    tampered_shadow_budget = copy.deepcopy(dec_shadow)
    tampered_shadow_budget["shadow_budget"]["timeout_seconds"] = 360
    assert compute_decision_digest(tampered_shadow_budget) != dec_shadow["decision_digest_sha256"]

    # Strict UTC timestamp parsing rejects trailing newlines
    with pytest.raises(ValueError, match="invalid_utc_timestamp"):
        parse_utc("2026-12-19T08:00:00Z\n")

    sym_policy = tmp_path / "fleet-policy-link.yaml"
    sym_policy.symlink_to(policy_path)
    with pytest.raises(ValueError, match="cannot_open_policy_file"):
        route_request_with_policy_file(req_match, sym_policy)

    # Non-regular directory, FIFO, and oversized regular files fail closed
    with pytest.raises(ValueError, match="policy_file_not_regular"):
        route_request_with_policy_file(req_match, tmp_path)
    fifo_policy = tmp_path / "policy.fifo"
    os.mkfifo(fifo_policy)
    with pytest.raises(ValueError, match="policy_file_not_regular"):
        route_request_with_policy_file(req_match, fifo_policy)
    oversized = tmp_path / "oversized.txt"
    oversized.write_bytes(b"a" * 128)
    with pytest.raises(ValueError, match="policy_file_too_large"):
        read_regular_file_bytes(oversized, label="policy_file", max_bytes=64)

    # MODEL_REGISTRY and every inner spec mapping are immutable MappingProxyType instances
    with pytest.raises(TypeError):
        MODEL_REGISTRY["rogue-model"] = {"lab": "openai", "provider": "codex", "allowed_surfaces": frozenset()}  # type: ignore[index]
    for model_id, spec in MODEL_REGISTRY.items():
        with pytest.raises(TypeError, match="does not support item assignment"):
            spec["provider"] = f"mutated-{model_id}"  # type: ignore[index]
