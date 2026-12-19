#!/usr/bin/env python3
"""Deterministic offline test suite for Elench M2 engine, Balveda/Alephrank adapters, and CLI.

Zero network calls, zero live mutations, zero credentials, zero Codex burn, zero GPT-6.2 usage.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import types
from typing import Any

import jsonschema
import pytest

from elench.adapters import AlephrankAdapter, BalvedaAdapter
from elench.cli import main as cli_main
from elench.engine import (
    PLACEHOLDER_POLICY_DIGEST,
    build_funes_lesson_handoff,
    format_route_preview_markdown,
    ingest_shadow_record,
    ingest_transfer_result,
    init_posterior_state,
    prior_to_beta,
    route_request,
    seal_prediction,
    validate_def,
    verify_shadow_record,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "elench"
SAMPLE_REQUEST = FIXTURES_DIR / "sample_routing_request.json"
SAMPLE_BALVEDA = FIXTURES_DIR / "sample_balveda_view.json"
SAMPLE_ALEPHRANK = FIXTURES_DIR / "sample_alephrank_packet.json"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SCRIPTS_DIR)
    return subprocess.run(
        [sys.executable, "-B", "-m", "elench", *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def make_prediction(case_id: str = "fs-pose-01") -> dict[str, Any]:
    return {
        "case_id": case_id,
        "predicted_root_causes": [
            "stale_skeleton_pose_matrix_after_garment_swap",
            "camera_order_dependent_ik_cache_reuse",
        ],
        "proposed_change_summary": (
            "Reset hand effector IK cache before second-view evaluation and lock bind-pose order."
        ),
        "likely_failure_modes": ["ankle_joint_drift_on_reverse_camera_order"],
        "discriminating_check": (
            "Compare left-hand world transform with and without garment swap under fixed joint seed."
        ),
        "synthetic_exercise_output": "synthetic_fixture_delta_mm=0.00",
    }


def make_shadow_record(
    *,
    case_id: str = "fs-pose-01",
    sealed_utc: str = "2026-12-18T21:30:00Z",
    revealed_utc: str = "2026-12-18T21:35:00Z",
    agreement_score: float = 0.96,
    critical_miss: bool = False,
) -> dict[str, Any]:
    sealed = seal_prediction(make_prediction(case_id), sealed_utc=sealed_utc)
    return {
        "schema_version": "elench.shadow_record.v1",
        "record_id": f"sh-{case_id}",
        "case_id": case_id,
        "task_class": "pose_rig_validation",
        "specialist_model_id": "gpt-6.3-astra",
        "specialist_effort": "high",
        "specialist_lab": "openai",
        "shadow_model_id": "gemini-4-neon",
        "shadow_effort": "xhigh",
        "shadow_lab": "google",
        "permitted_inputs_summary": "synthetic fixture only; zero private photos or credentials",
        "pre_reveal_prediction": sealed["pre_reveal_prediction"],
        "prediction_sha256": sealed["prediction_sha256"],
        "sealed_utc": sealed["sealed_utc"],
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


def load_sample_request() -> dict[str, Any]:
    return json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. BalvedaAdapter Tests (view.mjs v1, frozen/stale propagation, providers)
# ---------------------------------------------------------------------------


def test_balveda_parse_view_v1_valid_and_fail_closed_checks():
    valid = {
        "version": 1,
        "at": 1797629070250,  # 2026-12-18T21:24:30.25Z
        "limit": 1000,
        "charged": 250,
        "held": 50,
        "unsettled": 10,
        "remaining": 700,
        "frozen": False,
    }
    parsed = BalvedaAdapter.parse_balveda_view(valid)
    assert parsed["version"] == 1
    assert parsed["snapshot_at_utc"] == "2026-12-18T21:24:30.25Z"
    assert parsed["remaining"] == 700
    assert parsed["frozen"] is False

    # Over-limit with frozen=True and remaining=0 is valid per view.mjs
    over_frozen = copy.deepcopy(valid)
    over_frozen.update({"charged": 900, "held": 200, "remaining": 0, "frozen": True})
    assert BalvedaAdapter.parse_balveda_view(over_frozen)["frozen"] is True

    # Over-limit with frozen=False MUST fail closed
    over_unfrozen = copy.deepcopy(over_frozen)
    over_unfrozen["frozen"] = False
    with pytest.raises(ValueError, match="balveda_view_overlimit_must_be_frozen"):
        BalvedaAdapter.parse_balveda_view(over_unfrozen)

    # Wrong remaining balance MUST fail closed
    bad_remaining = copy.deepcopy(valid)
    bad_remaining["remaining"] = 701
    with pytest.raises(ValueError, match="balveda_view_remaining_mismatch"):
        BalvedaAdapter.parse_balveda_view(bad_remaining)

    # Unknown extra field MUST fail closed
    extra_field = copy.deepcopy(valid)
    extra_field["unexpected"] = 1
    with pytest.raises(ValueError, match="balveda_view_unknown_fields"):
        BalvedaAdapter.parse_balveda_view(extra_field)

    # Wrong version or bool-as-int MUST fail closed
    bad_ver = copy.deepcopy(valid)
    bad_ver["version"] = 2
    with pytest.raises(ValueError, match="balveda_view_unsupported_version"):
        BalvedaAdapter.parse_balveda_view(bad_ver)

    bool_as_int = copy.deepcopy(valid)
    bool_as_int["held"] = True
    with pytest.raises(ValueError, match="invalid_safe_nonneg_int"):
        BalvedaAdapter.parse_balveda_view(bool_as_int)

    # Credential key MUST fail closed
    with_cred = copy.deepcopy(valid)
    with_cred["token"] = "redacted"
    with pytest.raises(ValueError, match="credential_material_forbidden"):
        BalvedaAdapter.parse_balveda_view(with_cred)


def test_balveda_frozen_and_staleness_propagation_from_view_and_window():
    # View frozen=True propagates even when provider window frozen=False
    frozen_view = {
        "version": 1,
        "at": 1797629070000,  # 2026-12-18T21:24:30Z
        "limit": 1000,
        "charged": 100,
        "held": 50,
        "unsettled": 0,
        "remaining": 850,
        "frozen": True,
    }
    codex_window = {
        "snapshot_at_utc": "2026-12-18T21:24:55Z",
        "frozen": False,
        "raw_free_points": 90.0,
        "committed_points": 10.0,
    }
    hr = BalvedaAdapter.build_provider_headroom(
        "codex", balveda_view=frozen_view, provider_window=codex_window
    )
    assert hr["frozen"] is True
    # Oldest timestamp (view :30Z vs window :55Z) wins
    assert hr["snapshot_at_utc"] == "2026-12-18T21:24:30Z"

    # Stale balveda_view (300s old) propagates and fails closed in route_request
    stale_view = copy.deepcopy(frozen_view)
    stale_view["frozen"] = False
    stale_view["at"] = 1797629070000 - 300_000  # 2026-12-18T21:19:30Z
    hr_stale = BalvedaAdapter.build_provider_headroom(
        "codex", balveda_view=stale_view, provider_window=codex_window
    )
    assert hr_stale["snapshot_at_utc"] == "2026-12-18T21:19:30Z"
    req = load_sample_request()
    req["candidates"] = [c for c in req["candidates"] if c["model_id"] == "gpt-6.3-astra"]
    req["candidates"][0]["headroom"] = hr_stale
    dec = route_request(req)
    assert dec["decision_status"] == "hold"
    assert "capacity_stale" in dec["excluded_candidates"][0]["reasons"]


def test_balveda_claude_300pt_pool_vs_exhausted_fixed_identity():
    # Models standalone-05/review-hold.json: 3 accounts [0.68, 0.02, 1.0], match=True exhausted
    review_hold_accounts = [
        {"match": False, "ready": "ready", "inFlight": 1, "extra": "rejected", "weekly": [0.68]},
        {"match": False, "ready": "ready", "inFlight": 0, "extra": "rejected", "weekly": [0.02]},
        {"match": True, "ready": "exhausted", "inFlight": 0, "extra": "rejected", "weekly": [1.0]},
    ]
    unpooled_hr = BalvedaAdapter.build_provider_headroom(
        "claude",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "pooled_routing_active": False,
            "accounts": review_hold_accounts,
        },
    )
    # 32 + 98 + 0 = 130 raw free out of 300; deductions = 10 + 10 + 5*1 = 25
    assert unpooled_hr["scale_points"] == 300.0
    assert unpooled_hr["raw_free_points"] == 130.0
    assert unpooled_hr["deductions_points"] == 25.0
    assert unpooled_hr["policy_floor_points"] == 30.0
    assert unpooled_hr["shadow_floor_points"] == 75.0
    assert unpooled_hr["extra_usage_policy"] == "rejected"
    assert unpooled_hr["bound_identity_ready"] == "exhausted"

    # Fixed T3 Claude identity MUST fail closed despite 105 net pool points
    req = load_sample_request()
    opus = copy.deepcopy([c for c in req["candidates"] if c["model_id"] == "claude-opus-5-5"][0])
    opus["execution_surface"] = "native_t3_claude"
    opus["headroom"] = unpooled_hr
    req["candidates"] = [opus]
    req["shadow_mode"] = "off"
    req["pre_review_trial_arm"] = "off"
    dec_hold = route_request(req)
    assert dec_hold["decision_status"] == "hold"
    assert "bound_identity_exhausted" in dec_hold["excluded_candidates"][0]["reasons"]

    # Switching to pooled transport makes the 3-account pool eligible
    pooled_hr = BalvedaAdapter.build_provider_headroom(
        "claude",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "pooled_routing_active": True,
            "accounts": review_hold_accounts,
        },
    )
    opus_pooled = copy.deepcopy(opus)
    opus_pooled["execution_surface"] = "balveda_pooled_claude"
    opus_pooled["headroom"] = pooled_hr
    req["candidates"] = [opus_pooled]
    dec_ok = route_request(req)
    assert dec_ok["decision_status"] == "selected"
    assert dec_ok["execution_budget"]["provider_net_headroom_points"] == 105.0


def test_balveda_neon_dual_windows_codex_exposure_and_shortcuts():
    # Google Neon dual-window: weekly + five_hour, 10+10 deductions each
    neon_hr = BalvedaAdapter.build_provider_headroom(
        "google_neon",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:50Z",
            "weekly": {"raw_free_points": 90.0, "snapshot_at_utc": "2026-12-18T21:24:40Z"},
            "five_hour": {"used_fraction": 0.25},  # 75.0 raw free
        },
    )
    assert neon_hr["accounting_mode"] == "dual_window_headroom_points"
    assert neon_hr["raw_free_points"] == 90.0
    assert neon_hr["deductions_points"] == 20.0
    assert neon_hr["secondary_window_raw_free_points"] == 75.0
    assert neon_hr["secondary_window_deductions_points"] == 20.0
    assert neon_hr["snapshot_at_utc"] == "2026-12-18T21:24:40Z"
    assert neon_hr["policy_floor_points"] == 10.0
    assert neon_hr["shadow_floor_points"] == 25.0

    # Missing secondary window on Neon fails closed
    with pytest.raises(ValueError, match="missing_neon_dual_window"):
        BalvedaAdapter.build_provider_headroom(
            "google_neon",
            balveda_view=None,
            provider_window={"snapshot_at_utc": "2026-12-18T21:24:50Z", "raw_free_points": 90.0},
        )

    # Codex extra_usage_policy="allowed" requires bounded_subscription_exposure=True
    codex_unbounded = BalvedaAdapter.build_provider_headroom(
        "codex",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "raw_free_points": 80.0,
            "committed_points": 10.0,
            "extra_usage_policy": "allowed",
            "bounded_subscription_exposure": False,
        },
    )
    req = load_sample_request()
    astra = copy.deepcopy([c for c in req["candidates"] if c["model_id"] == "gpt-6.3-astra"][0])
    astra["headroom"] = codex_unbounded
    req["candidates"] = [astra]
    req["shadow_mode"] = "off"
    req["pre_review_trial_arm"] = "off"
    dec_unbounded = route_request(req)
    assert dec_unbounded["decision_status"] == "hold"
    assert "codex_unbounded_exposure" in dec_unbounded["excluded_candidates"][0]["reasons"]

    # Bounded exposure with explicit ready identity passes
    codex_bounded = BalvedaAdapter.build_provider_headroom(
        "codex",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "raw_free_points": 80.0,
            "committed_points": 10.0,
            "extra_usage_policy": "allowed",
            "bounded_subscription_exposure": True,
            "bound_identity_ready": "ready",
        },
    )
    astra["headroom"] = codex_bounded
    assert route_request(req)["decision_status"] == "selected"

    # I2: Missing bound_identity_ready and extra_usage_policy default to "unknown" for neon/codex/kimi
    assert neon_hr["bound_identity_ready"] == "unknown"
    assert neon_hr["extra_usage_policy"] == "unknown"
    assert codex_unbounded["bound_identity_ready"] == "unknown"

    # Caller-supplied net shortcut rejected fail-closed
    with pytest.raises(ValueError, match="caller_net_shortcut_forbidden"):
        BalvedaAdapter.build_provider_headroom(
            "codex",
            balveda_view=None,
            provider_window={
                "snapshot_at_utc": "2026-12-18T21:24:45Z",
                "remaining_points": 70.0,
            },
        )

    # Raw extra_credit_counted=True preserved so engine rejects fail-closed
    credit_hr = BalvedaAdapter.build_provider_headroom(
        "kimi",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "raw_free_points": 90.0,
            "extra_credit_counted": True,
        },
    )
    assert credit_hr["extra_credit_counted"] is True
    astra["headroom"] = credit_hr
    dec_credit = route_request(req)
    assert dec_credit["decision_status"] == "hold"
    assert "extra_credit_counted_forbidden" in dec_credit["excluded_candidates"][0]["reasons"]


def test_balveda_overlay_fails_closed_on_missing_provider_and_non_pooled_surface():
    req = load_sample_request()
    bundle = json.loads(SAMPLE_BALVEDA.read_text(encoding="utf-8"))
    del bundle["providers"]["google_neon"]
    with pytest.raises(ValueError, match="missing_balveda_provider:google_neon"):
        BalvedaAdapter.apply_balveda_overlay(req, bundle)

    # Non-pooled native_t3_claude surface never inherits pooled_routing_active=True
    bundle_full = json.loads(SAMPLE_BALVEDA.read_text(encoding="utf-8"))
    bundle_full["providers"]["claude"]["accounts"][0]["ready"] = "exhausted"
    req_fixed = copy.deepcopy(req)
    req_fixed["candidates"] = [
        c for c in req_fixed["candidates"] if c["model_id"] == "claude-opus-5-5"
    ]
    req_fixed["candidates"][0]["execution_surface"] = "native_t3_claude"
    overlaid = BalvedaAdapter.apply_balveda_overlay(req_fixed, bundle_full)
    assert overlaid["candidates"][0]["headroom"]["pooled_routing_active"] is False
    assert overlaid["candidates"][0]["headroom"]["bound_identity_ready"] == "exhausted"
    dec = route_request(overlaid)
    assert dec["decision_status"] == "hold"
    assert "bound_identity_exhausted" in dec["excluded_candidates"][0]["reasons"]


# ---------------------------------------------------------------------------
# 2. AlephrankAdapter Tests (decision-packet.v1, gpt-6.2*, v2/v3 snapshots)
# ---------------------------------------------------------------------------


def test_alephrank_decision_packet_mapping_eval_gap_and_gpt62_refusal():
    packet = json.loads(SAMPLE_ALEPHRANK.read_text(encoding="utf-8"))
    # Inject forbidden gpt-6.2*, blocked alias, and unapproved model into alternatives
    packet["alternatives"].extend([
        {
            "route": {"id": "agmodb:model:gpt-6-2-astra", "runnableModel": "gpt-6.2-astra"},
            "score": 99.0,
            "uncertainty": {"confidence": 0.99},
        },
        {
            "route": {"id": "agmodb:model:gpt-6.2-sol", "runnableModel": "gpt-6.2-sol"},
            "score": 99.0,
            "uncertainty": {"confidence": 0.99},
        },
        {
            "route": {"id": "agmodb:model:unapproved-model-x", "runnableModel": "unapproved-model-x"},
            "score": 98.0,
            "uncertainty": {"confidence": 0.9},
        },
        {
            "route": {
                "id": "agmodb:model:claude-fable-5-2",
                "runnableModel": "claude-fable-5-2",
                "blockedRoutingAliases": ["claude-fable-5-2"],
            },
            "score": 88.0,
            "uncertainty": {"confidence": 0.8},
        },
    ])

    priors = AlephrankAdapter.priors_from_decision_packet(packet)
    assert set(priors.keys()) == {
        "claude-opus-5-5",
        "gpt-6.3-astra",
        "claude-sonnet-5-5",
        "gemini-4-neon",
        "kimi-code/k3",
    }
    # Forbidden, unapproved, and blocked entries are strictly excluded
    assert "gpt-6.2-astra" not in priors
    assert "gpt-6.2-sol" not in priors
    assert "unapproved-model-x" not in priors
    assert "claude-fable-5-2" not in priors

    # nextDiscriminatingEval propagation verified
    assert priors["claude-opus-5-5"]["in_next_discriminating_eval"] is True
    assert priors["gemini-4-neon"]["in_next_discriminating_eval"] is True
    assert priors["gpt-6.3-astra"]["in_next_discriminating_eval"] is False
    assert priors["kimi-code/k3"]["prior_provenance"] == "snapshot_v3_predicted"

    # Attempting to whitelist gpt-6.2* via approved_models raises fail-closed
    with pytest.raises(ValueError, match="forbidden_model_gpt62"):
        AlephrankAdapter.priors_from_decision_packet(
            packet, approved_models={"agmodb:model:gpt-6-2-astra": "gpt-6.2-astra"}
        )

    # Wrong schemaVersion / policyVersion fails closed
    bad_schema = copy.deepcopy(packet)
    bad_schema["schemaVersion"] = "agmodb.decision-packet.v0"
    with pytest.raises(ValueError, match="invalid_decision_packet_schema_version"):
        AlephrankAdapter.priors_from_decision_packet(bad_schema)

    bad_policy = copy.deepcopy(packet)
    bad_policy["policyVersion"] = "agmodb.recommendation.v0"
    with pytest.raises(ValueError, match="invalid_decision_packet_policy_version"):
        AlephrankAdapter.priors_from_decision_packet(bad_policy)


def test_alephrank_v2_stale_snapshot_yields_fallback_beta_2_2_without_fabrication():
    # Models live mistakeknot/interrank 2026-03-23 v2 snapshot where runnableModel is null/absent
    v2_snapshot = {
        "snapshotVersion": 2,
        "generatedAt": "2026-03-23T00:00:00Z",
        "models": [
            {"id": "claude-3-7-sonnet", "runnableModel": None, "scores": {"coding": 78.0}},
            {"id": "gpt-6.2-astra", "runnableModel": None, "scores": {"coding": 95.0}},
            {"id": "kimi-code/k3", "runnableModel": None, "scores": {"coding": 76.0}},
        ],
    }
    priors = AlephrankAdapter.priors_from_snapshot(
        v2_snapshot, task_domain="coding", now_utc="2026-12-18T21:25:00Z"
    )
    # Missing frontier models get explicit fallback_uninformative -> exact Beta(2.0, 2.0)
    for model_id in ("claude-opus-5-5", "gpt-6.3-astra", "gemini-4-neon", "claude-sonnet-5-5"):
        p = priors[model_id]
        assert p["prior_provenance"] == "fallback_uninformative"
        assert p["score"] == 50.0
        assert p["confidence"] == 0.0
        assert p["route_id"] is None
        assert prior_to_beta(p) == (2.0, 2.0)

    # Exact approved ID present in v2 gets snapshot_v2_stale (0.6 freshness discount)
    assert priors["kimi-code/k3"]["prior_provenance"] == "snapshot_v2_stale"
    assert priors["kimi-code/k3"]["score"] == 76.0
    assert "gpt-6.2-astra" not in priors

    # v3 snapshot freshness check: > 30d becomes snapshot_v2_stale; <= 30d stays snapshot_v3_observed
    v3_snapshot = {
        "snapshotVersion": 3,
        "catalogDigest": "c" * 64,
        "generatedAt": "2026-12-10T00:00:00Z",
        "modelFamilies": [
            {
                "runnableModel": "claude-opus-5-5",
                "domainScores": {"coding": 93.0},
                "confidence": 0.9,
            },
            {
                "runnableModel": "gpt-6.2-astra",
                "domainScores": {"coding": 99.0},
                "confidence": 0.9,
            },
        ],
    }
    p_fresh = AlephrankAdapter.priors_from_snapshot(
        v3_snapshot, task_domain="coding", now_utc="2026-12-18T21:25:00Z"
    )
    assert p_fresh["claude-opus-5-5"]["prior_provenance"] == "snapshot_v3_observed"
    assert p_fresh["gpt-6.3-astra"]["prior_provenance"] == "fallback_uninformative"
    assert "gpt-6.2-astra" not in p_fresh

    v3_stale = copy.deepcopy(v3_snapshot)
    v3_stale["generatedAt"] = "2026-10-01T00:00:00Z"  # > 30d old
    p_stale = AlephrankAdapter.priors_from_snapshot(
        v3_stale, task_domain="coding", now_utc="2026-12-18T21:25:00Z"
    )
    assert p_stale["claude-opus-5-5"]["prior_provenance"] == "snapshot_v2_stale"

    # Overlay with v2 snapshot works cleanly end-to-end with route_request
    req = load_sample_request()
    overlaid = AlephrankAdapter.apply_alephrank_overlay(req, v2_snapshot)
    opus_prior = [c["prior"] for c in overlaid["candidates"] if c["model_id"] == "claude-opus-5-5"][0]
    assert opus_prior["prior_provenance"] == "fallback_uninformative"
    dec = route_request(overlaid)
    assert dec["decision_status"] == "selected"


# ---------------------------------------------------------------------------
# 3. Engine Funes Lesson Handoff & Markdown Preview Helpers
# ---------------------------------------------------------------------------


def test_funes_lesson_handoff_builder_and_preview_markdown():
    rec = make_shadow_record(case_id="fs-pose-01")
    handoff = build_funes_lesson_handoff(
        shadow_record=rec,
        symptom_signature="Front view passes; reverse view reports hand offset after garment swap.",
        root_cause="Bind-pose IK cache retained stale hand offset across camera passes.",
        repeatable_check="Run synthetic dual-lane comparator forward and reverse; assert delta <= 0.01mm.",
        heldout_transfer_prompt="Run reverse camera order on synthetic rig after garment swap.",
        confinement_class="sanitized_interop",
    )
    validate_def(handoff, "LessonHandoff")
    assert handoff["target_module"] == "Funes"
    assert handoff["sanitization_verified"] is True

    # Private confinement class fails closed
    with pytest.raises(ValueError, match="invalid_funes_confinement_class"):
        build_funes_lesson_handoff(
            shadow_record=rec,
            symptom_signature="s",
            root_cause="r",
            repeatable_check="c",
            heldout_transfer_prompt="p",
            confinement_class="private_non_repo",
        )

    # Tampered shadow record fails closed before building handoff
    tampered = copy.deepcopy(rec)
    tampered["pre_reveal_prediction"]["discriminating_check"] = "edited post reveal"
    with pytest.raises(ValueError, match="invalid_prediction_seal"):
        build_funes_lesson_handoff(
            shadow_record=tampered,
            symptom_signature="s",
            root_cause="r",
            repeatable_check="c",
            heldout_transfer_prompt="p",
        )


# ---------------------------------------------------------------------------
# 4. Subprocess CLI End-to-End & Determinism Tests
# ---------------------------------------------------------------------------


def test_cli_route_preview_json_markdown_overlays_and_byte_determinism():
    cmd_json = (
        "route",
        "--request",
        str(SAMPLE_REQUEST),
        "--balveda",
        str(SAMPLE_BALVEDA),
        "--alephrank",
        str(SAMPLE_ALEPHRANK),
        "--preview",
        "--json",
    )
    r1 = run_cli(*cmd_json)
    r2 = run_cli(*cmd_json)
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    # Byte-identical deterministic JSON across repeated runs
    assert r1.stdout == r2.stdout

    decision = json.loads(r1.stdout)
    validate_def(decision, "RoutingDecision")
    assert decision["decision_status"] == "selected"
    assert decision["selected_model_id"] == "claude-opus-5-5"
    assert decision["shadow_decision"] == "run_shadow"
    assert decision["shadow_model_id"] == "gemini-4-neon"
    assert decision["pre_review"]["action"] == "run_pre_review"
    assert decision["pre_review"]["model_id"] == "gemini-4-neon"
    assert decision["execution_budget"]["budget_snapshot_at_utc"] == "2026-12-18T21:24:30Z"
    assert decision["execution_budget"]["provider_net_headroom_points"] == 245.0

    excl_map = {
        (e["model_id"], e["role_evaluated"]): e["reasons"]
        for e in decision["excluded_candidates"]
    }
    assert "forbidden_model_gpt62" in excl_map[("gpt-6.2-astra", "specialist")]
    assert "same_lab_shadow_forbidden" in excl_map[("claude-sonnet-5-5", "shadow")]
    assert "shadow_reserve_floor_unmet" in excl_map[("gpt-6.3-astra", "shadow")]

    # Markdown preview mode
    r_md = run_cli(
        "route",
        "--request",
        str(SAMPLE_REQUEST),
        "--balveda",
        str(SAMPLE_BALVEDA),
        "--alephrank",
        str(SAMPLE_ALEPHRANK),
        "--preview",
        "--markdown",
    )
    assert r_md.returncode == 0, r_md.stderr
    assert "No-spend preview" in r_md.stdout
    assert "claude-opus-5-5" in r_md.stdout
    assert "gemini-4-neon" in r_md.stdout
    assert "forbidden_model_gpt62" in r_md.stdout
    assert decision["decision_digest_sha256"] in r_md.stdout
    assert r_md.stdout.strip() == format_route_preview_markdown(decision).strip()

    # allow_abbrev=False rejects abbreviated flags with exit 2
    r_abbrev = run_cli("route", "--req", str(SAMPLE_REQUEST))
    assert r_abbrev.returncode == 2


def test_cli_shadow_seal_and_verify_pass_tampered_and_post_reveal(tmp_path: Path):
    pred_path = tmp_path / "prediction.json"
    pred_path.write_text(json.dumps(make_prediction("fs-cli-01")), encoding="utf-8")

    r_seal = run_cli(
        "shadow",
        "seal",
        "--prediction",
        str(pred_path),
        "--sealed-utc",
        "2026-12-18T21:30:00Z",
    )
    assert r_seal.returncode == 0, r_seal.stderr
    sealed = json.loads(r_seal.stdout)
    assert len(sealed["prediction_sha256"]) == 64
    assert sealed["sealed_utc"] == "2026-12-18T21:30:00Z"

    rec = make_shadow_record(
        case_id="fs-cli-01",
        sealed_utc=sealed["sealed_utc"],
        revealed_utc="2026-12-18T21:35:00Z",
    )
    assert rec["prediction_sha256"] == sealed["prediction_sha256"]

    rec_path = tmp_path / "record_ok.json"
    rec_path.write_text(json.dumps(rec), encoding="utf-8")
    r_ok = run_cli("shadow", "verify", "--record", str(rec_path))
    assert r_ok.returncode == 0, r_ok.stderr
    receipt = json.loads(r_ok.stdout)
    assert receipt["verified"] is True
    assert receipt["prediction_sha256"] == sealed["prediction_sha256"]

    # Tampered pre_reveal_prediction fails with exit 2
    tampered = copy.deepcopy(rec)
    tampered["pre_reveal_prediction"]["proposed_change_summary"] = "rewritten after reveal"
    tampered_path = tmp_path / "record_tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    r_tamp = run_cli("shadow", "verify", "--record", str(tampered_path))
    assert r_tamp.returncode == 2
    assert "invalid_prediction_seal" in r_tamp.stderr

    # Post-reveal timestamp (sealed_utc >= specialist_revealed_utc) fails with exit 2
    post_rev = make_shadow_record(
        case_id="fs-cli-02",
        sealed_utc="2026-12-18T21:40:00Z",
        revealed_utc="2026-12-18T21:35:00Z",
    )
    post_path = tmp_path / "record_post_reveal.json"
    post_path.write_text(json.dumps(post_rev), encoding="utf-8")
    r_post = run_cli("shadow", "verify", "--record", str(post_path))
    assert r_post.returncode == 2
    assert "post_reveal_prediction_rejected" in r_post.stderr


def test_cli_posterior_lifecycle_init_ingest_transfer_status(tmp_path: Path):
    r_init = run_cli(
        "posterior",
        "init",
        "--specialist",
        "gpt-6.3-astra",
        "--specialist-effort",
        "high",
        "--shadow",
        "gemini-4-neon",
        "--shadow-effort",
        "xhigh",
        "--task-class",
        "pose_rig_validation",
        "--risk-tier",
        "standard",
        "--pilot-records",
        "3",
    )
    assert r_init.returncode == 0, r_init.stderr
    state_path = tmp_path / "state.json"
    state_path.write_text(r_init.stdout, encoding="utf-8")

    # Ingest 9 verified sealed shadow records via CLI
    for i in range(1, 10):
        rec = make_shadow_record(case_id=f"fs-cli-{i:02d}", agreement_score=0.98)
        rec_path = tmp_path / f"rec_{i:02d}.json"
        rec_path.write_text(json.dumps(rec), encoding="utf-8")
        r_ing = run_cli("posterior", "ingest", "--state", str(state_path), "--record", str(rec_path))
        assert r_ing.returncode == 0, r_ing.stderr
        state_path.write_text(r_ing.stdout, encoding="utf-8")

    # Duplicate case_id rejected with exit 2
    dup_rec_path = tmp_path / "rec_01.json"
    r_dup = run_cli("posterior", "ingest", "--state", str(state_path), "--record", str(dup_rec_path))
    assert r_dup.returncode == 2
    assert "duplicate_shadow_case_id" in r_dup.stderr

    # Non-heldout transfer case (reusing seen case_id) rejected with exit 2
    bad_transfer_path = tmp_path / "bad_transfer.json"
    bad_transfer_path.write_text(
        json.dumps({
            "transfer_case_id": "fs-cli-01",
            "source_case_id": "fs-cli-01",
            "lesson_id": "lesson-fs-cli-01",
            "heldout_unseen": True,
            "passed": True,
            "observed_utc": "2026-12-18T22:00:00Z",
        }),
        encoding="utf-8",
    )
    r_bad_tr = run_cli(
        "posterior", "transfer", "--state", str(state_path), "--result", str(bad_transfer_path)
    )
    assert r_bad_tr.returncode == 2
    assert "transfer_case_not_heldout" in r_bad_tr.stderr

    # Ingest 3 unseen held-out transfer passes via CLI -> graduates!
    for i in range(1, 4):
        tr_path = tmp_path / f"transfer_{i:02d}.json"
        tr_path.write_text(
            json.dumps({
                "transfer_case_id": f"heldout-rev-{i:02d}",
                "source_case_id": f"fs-cli-{i:02d}",
                "lesson_id": f"lesson-fs-cli-{i:02d}",
                "heldout_unseen": True,
                "passed": True,
                "observed_utc": f"2026-12-18T22:0{i}:00Z",
            }),
            encoding="utf-8",
        )
        r_tr = run_cli("posterior", "transfer", "--state", str(state_path), "--result", str(tr_path))
        assert r_tr.returncode == 0, r_tr.stderr
        state_path.write_text(r_tr.stdout, encoding="utf-8")

    r_status1 = run_cli("posterior", "status", "--state", str(state_path))
    r_status2 = run_cli("posterior", "status", "--state", str(state_path))
    assert r_status1.returncode == 0, r_status1.stderr
    assert r_status1.stdout == r_status2.stdout

    status = json.loads(r_status1.stdout)
    assert status["n_sealed_comparisons"] == 9
    assert status["n_transfer_results"] == 3
    assert status["graduation"]["status"] == "graduated"
    assert status["graduation"]["eligible_for_specialist_promotion"] is True
    assert status["graduation"]["relaxes_tier1_review"] is False
    assert status["graduation"]["blocking_reasons"] == []


def test_cli_review_eval_accept_limits_and_halt_safety_refusal(tmp_path: Path):
    accept_limits_input = {
        "work_key": "mk-dtb2x.2",
        "head_sha": "a" * 40,
        "criteria": [
            {"criterion_id": "c1", "critical": True, "outcome": "met"},
            {"criterion_id": "c2", "critical": False, "outcome": "met_with_limit"},
        ],
        "rounds": [
            {"p0_count": 0, "p1_count": 2, "p2_count": 0, "p3_count": 0},
            {"p0_count": 0, "p1_count": 0, "p2_count": 3, "p3_count": 0},
            {"p0_count": 0, "p1_count": 0, "p2_count": 1, "p3_count": 2},
        ],
    }
    in_accept = tmp_path / "rev_accept_limits.json"
    in_accept.write_text(json.dumps(accept_limits_input), encoding="utf-8")

    r1 = run_cli("review-eval", "--input", str(in_accept))
    r2 = run_cli("review-eval", "--input", str(in_accept))
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == r2.stdout
    ev = json.loads(r1.stdout)
    validate_def(ev, "ReviewReformEval")
    assert ev["recommendation"] == "accept_limits"
    assert ev["stop_rule_triggered"] is True
    assert ev["waives_human_merge_gate"] is False

    # Safety refusal -> unconditional halt_safety_refusal (Hard Invariant #4)
    safety_input = {
        "work_key": "mk-dtb2x.2",
        "head_sha": "b" * 40,
        "criteria": [{"criterion_id": "c1", "critical": True, "outcome": "met"}],
        "rounds": [
            {"p0_count": 0, "p1_count": 0, "p2_count": 0, "p3_count": 0, "safety_refusal": True}
        ],
    }
    in_safety = tmp_path / "rev_safety.json"
    in_safety.write_text(json.dumps(safety_input), encoding="utf-8")
    r_safe = run_cli("review-eval", "--input", str(in_safety))
    assert r_safe.returncode == 0, r_safe.stderr
    ev_safe = json.loads(r_safe.stdout)
    assert ev_safe["recommendation"] == "halt_safety_refusal"

    # Unknown input field fails closed with exit 2
    bad_input = copy.deepcopy(accept_limits_input)
    bad_input["unknown_extra"] = True
    in_bad = tmp_path / "rev_bad.json"
    in_bad.write_text(json.dumps(bad_input), encoding="utf-8")
    assert run_cli("review-eval", "--input", str(in_bad)).returncode == 2


def test_cli_baseline_lazy_delegation(monkeypatch: pytest.MonkeyPatch):
    captured: list[list[str]] = []
    fake_mod = types.ModuleType("elench.baseline")

    def fake_run_baseline_cli(remaining_args: list[str]) -> int:
        captured.append(list(remaining_args))
        return 0

    fake_mod.run_baseline_cli = fake_run_baseline_cli  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "elench.baseline", fake_mod)

    rc = cli_main(["baseline", "collect", "--window-days", "7", "--dry-run"])
    assert rc == 0
    assert captured == [["collect", "--window-days", "7", "--dry-run"]]


def test_engine_rev2_gates_confinement_holds_pin_and_markdown_hold():
    req = load_sample_request()
    # Active install_live hold allows private_prep, blocks install_live, rejects offline_replay_only
    hold_ref = {
        "schema_version": "alephcore.hold.v1",
        "hold_id": "hold-m2-01",
        "revision": 1,
        "status": "active",
        "offline_replay_only": False,
        "work_keys": ["mk-vpkkc"],
        "operations": ["install_live"],
    }
    req_in_scope = copy.deepcopy(req)
    req_in_scope["operation"] = "install_live"
    req_in_scope["active_holds"] = [hold_ref]
    dec_hold = route_request(req_in_scope)
    assert dec_hold["decision_status"] == "hold"
    assert dec_hold["hold_reason"] == "active_hold_blocking:hold-m2-01"
    md_hold = format_route_preview_markdown(dec_hold)
    assert "active_hold_blocking:hold-m2-01" in md_hold
    assert "NONE (`hold`" in md_hold

    # private_non_repo excludes native Neon unconditionally
    req_priv = copy.deepcopy(req)
    req_priv["confinement"]["data_classification"] = "private_non_repo"
    req_priv["shadow_confinement"] = copy.deepcopy(req_priv["confinement"])
    dec_priv = route_request(req_priv)
    assert dec_priv["decision_status"] == "selected"
    neon_excl = [e for e in dec_priv["excluded_candidates"] if e["model_id"] == "gemini-4-neon"]
    assert neon_excl and all("confinement_non_repo_private_forbidden" in e["reasons"] for e in neon_excl)

    # Explicit pin unavailable -> hold (never silent substitution)
    req_pin = copy.deepcopy(req)
    req_pin["explicit_required_model_id"] = "gemini-4-neon"
    req_pin["confinement"]["data_classification"] = "private_repo_unscanned"
    dec_pin = route_request(req_pin)
    assert dec_pin["decision_status"] == "hold"
    assert dec_pin["hold_reason"] == "required_seat_or_effort_unavailable"
    assert dec_pin["selected_model_id"] is None

    # Tier 1 reviewer without verified_producer_lab fails closed
    req_rev = copy.deepcopy(req)
    req_rev["role"] = "tier1_reviewer"
    req_rev["shadow_mode"] = "off"
    req_rev["pre_review_trial_arm"] = "off"
    dec_rev_missing = route_request(req_rev)
    assert dec_rev_missing["decision_status"] == "hold"
    assert dec_rev_missing["hold_reason"] == "missing_producer_provenance"

    # With verified_producer_lab="anthropic", Claude models excluded -> cross-lab wins
    req_rev["verified_producer_lab"] = "anthropic"
    dec_rev_ok = route_request(req_rev)
    assert dec_rev_ok["decision_status"] == "selected"
    assert dec_rev_ok["selected_lab"] != "anthropic"


def test_adapters_additional_fail_closed_edge_cases():
    # Balveda overflow epoch ms and unknown bundle field fail closed
    with pytest.raises(ValueError, match="balveda_view_invalid_epoch_ms"):
        BalvedaAdapter.parse_balveda_view({
            "version": 1,
            "at": (1 << 53) - 1,
            "limit": 100,
            "charged": 0,
            "held": 0,
            "unsettled": 0,
            "remaining": 100,
            "frozen": False,
        })

    req = load_sample_request()
    with pytest.raises(ValueError, match="balveda_bundle_unknown_fields"):
        BalvedaAdapter.apply_balveda_overlay(req, {"providers": {}, "rogue_field": 1})

    # Neon flat dual-window keys + BB 20% floor
    neon_flat = BalvedaAdapter.build_provider_headroom(
        "google_neon",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:50Z",
            "weekly_raw_free_points": 80.0,
            "five_hour_raw_free_points": 38.0,  # net = 18 -> >= 10 (T3), < 20 (BB)
        },
    )
    neon_cand = copy.deepcopy([c for c in req["candidates"] if c["model_id"] == "gemini-4-neon"][0])
    neon_cand["headroom"] = neon_flat
    req_bb = copy.deepcopy(req)
    req_bb["candidates"] = [neon_cand]
    req_bb["client"] = "bb"
    req_bb["shadow_mode"] = "off"
    req_bb["pre_review_trial_arm"] = "off"
    dec_bb = route_request(req_bb)
    assert dec_bb["decision_status"] == "hold"
    assert "headroom_below_floor" in dec_bb["excluded_candidates"][0]["reasons"]

    # Alephrank snapshot future timestamp & unsupported source fail closed
    with pytest.raises(ValueError, match="snapshot_generated_in_future"):
        AlephrankAdapter.priors_from_snapshot(
            {"snapshotVersion": 3, "generatedAt": "2026-12-19T00:00:00Z", "modelFamilies": []},
            now_utc="2026-12-18T21:25:00Z",
        )
    with pytest.raises(ValueError, match="unsupported_alephrank_source"):
        AlephrankAdapter.apply_alephrank_overlay(req, {"foo": "bar"})

    # Even if packet.recommended is gpt-6.2-astra, it is refused
    poisoned_packet = json.loads(SAMPLE_ALEPHRANK.read_text(encoding="utf-8"))
    poisoned_packet["recommended"] = {
        "route": {"id": "agmodb:model:gpt-6-2-astra", "runnableModel": "gpt-6.2-astra"},
        "score": 100.0,
        "uncertainty": {"confidence": 1.0},
    }
    priors = AlephrankAdapter.priors_from_decision_packet(poisoned_packet)
    assert "gpt-6.2-astra" not in priors
    assert "gpt-6.3-astra" in priors


def test_cli_error_exit_codes_and_standalone_route(tmp_path: Path):
    # Standalone route without overlays succeeds
    r_standalone = run_cli("route", "--request", str(SAMPLE_REQUEST), "--preview")
    assert r_standalone.returncode == 0, r_standalone.stderr
    dec = json.loads(r_standalone.stdout)
    assert dec["decision_status"] == "selected"

    # Mutually exclusive --json and --markdown fails with exit 2
    assert (
        run_cli("route", "--preview", "--request", str(SAMPLE_REQUEST), "--json", "--markdown").returncode == 2
    )

    # M1: route without --preview fails closed until live execution exists
    r_no_preview = run_cli("route", "--request", str(SAMPLE_REQUEST))
    assert r_no_preview.returncode == 2
    assert "live_route_execution_unsupported" in r_no_preview.stderr

    # Missing file fails with exit 2
    assert run_cli("route", "--preview", "--request", str(tmp_path / "does_not_exist.json")).returncode == 2

    # Invalid JSON fails with exit 2
    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert run_cli("route", "--preview", "--request", str(bad_json)).returncode == 2

    # I1: NaN and Infinity in raw request JSON fail closed with exit 2
    for bad_num in ("NaN", "Infinity"):
        nan_req_text = SAMPLE_REQUEST.read_text(encoding="utf-8").replace(
            '"raw_free_points": 270.0', f'"raw_free_points": {bad_num}', 1
        )
        nan_path = tmp_path / f"req_{bad_num}.json"
        nan_path.write_text(nan_req_text, encoding="utf-8")
        r_nan = run_cli("route", "--preview", "--request", str(nan_path))
        assert r_nan.returncode == 2
        assert "non_finite_number" in r_nan.stderr

    # M5: Deeply nested JSON triggering RecursionError exits 2 without traceback
    deep_path = tmp_path / "deep.json"
    deep_path.write_text('{"a":' * 12000 + "1" + "}" * 12000, encoding="utf-8")
    r_deep = run_cli("route", "--preview", "--request", str(deep_path))
    assert r_deep.returncode == 2
    assert "Traceback" not in r_deep.stderr
    assert "internal_error:RecursionError" in r_deep.stderr

    # posterior init rejects forbidden gpt-6.2* with exit 2
    r_gpt62 = run_cli(
        "posterior",
        "init",
        "--specialist",
        "gpt-6.2-astra",
        "--specialist-effort",
        "high",
        "--shadow",
        "gemini-4-neon",
        "--shadow-effort",
        "xhigh",
        "--task-class",
        "coding",
    )
    assert r_gpt62.returncode == 2
    assert "forbidden_model_gpt62" in r_gpt62.stderr

    # shadow seal without --sealed-utc emits a valid Z-terminated UTC timestamp
    pred_path = tmp_path / "pred_auto_utc.json"
    pred_path.write_text(json.dumps(make_prediction("fs-auto-01")), encoding="utf-8")
    r_auto = run_cli("shadow", "seal", "--prediction", str(pred_path))
    assert r_auto.returncode == 0, r_auto.stderr
    sealed = json.loads(r_auto.stdout)
    assert sealed["sealed_utc"].endswith("Z")
    assert len(sealed["prediction_sha256"]) == 64


def test_i2_balveda_window_overrides_never_beat_per_account_evidence_and_defaults_are_unknown():
    """I2: Window-level fields cannot weaken per-account exhaustion/overage; missing telemetry is unknown."""
    # Probe 2B: matched account exhausted cannot be flipped to ready by window-level bound_identity_ready="ready"
    hr_2b = BalvedaAdapter.build_provider_headroom(
        "claude",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "pooled_routing_active": False,
            "bound_identity_ready": "ready",
            "accounts": [
                {
                    "match": True,
                    "ready": "exhausted",
                    "in_flight": 0,
                    "extra_usage_policy": "rejected",
                    "weekly_used_fraction": 1.0,
                },
                {
                    "match": False,
                    "ready": "ready",
                    "in_flight": 0,
                    "extra_usage_policy": "rejected",
                    "weekly_used_fraction": 0.1,
                },
            ],
        },
    )
    assert hr_2b["bound_identity_ready"] == "exhausted"

    # Probe 2C: account extra_usage_policy="allowed" cannot be masked by window-level "rejected"
    hr_2c = BalvedaAdapter.build_provider_headroom(
        "claude",
        balveda_view=None,
        provider_window={
            "snapshot_at_utc": "2026-12-18T21:24:45Z",
            "pooled_routing_active": True,
            "extra_usage_policy": "rejected",
            "accounts": [
                {
                    "match": True,
                    "ready": "ready",
                    "in_flight": 0,
                    "extra_usage_policy": "allowed",
                    "weekly_used_fraction": 0.1,
                },
            ],
        },
    )
    assert hr_2c["extra_usage_policy"] == "allowed"
    req = load_sample_request()
    opus = copy.deepcopy([c for c in req["candidates"] if c["model_id"] == "claude-opus-5-5"][0])
    opus["headroom"] = hr_2c
    req["candidates"] = [opus]
    req["shadow_mode"] = "off"
    req["pre_review_trial_arm"] = "off"
    dec_2c = route_request(req)
    assert dec_2c["decision_status"] == "hold"
    assert "claude_extra_usage_not_rejected" in dec_2c["excluded_candidates"][0]["reasons"]

    # Probe 2D: missing bound_identity_ready / extra_usage_policy defaults to unknown for codex, neon, kimi
    for prov, win in (
        ("codex", {"snapshot_at_utc": "2026-12-18T21:24:45Z", "raw_free_points": 80.0}),
        (
            "google_neon",
            {
                "snapshot_at_utc": "2026-12-18T21:24:45Z",
                "weekly": {"raw_free_points": 80.0},
                "five_hour": {"raw_free_points": 80.0},
            },
        ),
        ("kimi", {"snapshot_at_utc": "2026-12-18T21:24:45Z", "raw_free_points": 80.0}),
    ):
        hr_d = BalvedaAdapter.build_provider_headroom(prov, balveda_view=None, provider_window=win)
        assert hr_d["bound_identity_ready"] == "unknown", prov
        assert hr_d["extra_usage_policy"] == "unknown", prov


def test_c1_balveda_overlay_keys_on_canonical_registry_provider():
    """C1: Spoofing provider='claude' on gemini-4-neon cannot attach Claude-pool headroom."""
    req = load_sample_request()
    bundle = json.loads(SAMPLE_BALVEDA.read_text(encoding="utf-8"))
    spoofed_neon = copy.deepcopy([c for c in req["candidates"] if c["model_id"] == "gemini-4-neon"][0])
    spoofed_neon["provider"] = "claude"
    spoofed_neon["lab"] = "anthropic"
    spoofed_neon["execution_surface"] = "balveda_pooled_claude"
    req["candidates"] = [spoofed_neon]
    req["shadow_mode"] = "off"
    req["pre_review_trial_arm"] = "off"

    overlaid = BalvedaAdapter.apply_balveda_overlay(req, bundle)
    hr = overlaid["candidates"][0]["headroom"]
    assert hr["accounting_mode"] == "dual_window_headroom_points"
    assert hr["pooled_routing_active"] is False

    dec = route_request(overlaid)
    assert dec["decision_status"] == "hold"
    assert "model_identity_mismatch" in dec["excluded_candidates"][0]["reasons"]
