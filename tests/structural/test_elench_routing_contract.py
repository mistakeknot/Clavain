#!/usr/bin/env python3
"""Deterministic offline contract tests for Elench dynamic Bayesian routing & shadow calibration.

Verifies every hard invariant and mathematical contract specified in
config/elench-routing-contract.schema.json.

Zero network calls, zero live host mutations, zero Codex spend, zero GPT-6.2 usage.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

import jsonschema
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "config" / "elench-routing-contract.schema.json"

SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)

# Exact approved service ID registry (no prefix-only resolution per mk-1x4u3 F2).
APPROVED_SERVICE_IDS = frozenset({
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-fable-5-2",
    "gpt-6.3-astra",
    "gpt-6.1-sol",
    "gemini-4-neon",
    "kimi-code/k3",
})

FORBIDDEN_GPT62_RE = re.compile(r"^gpt-6\.2($|[-._])", re.IGNORECASE)

EFFORT_RANK = {
    "minimal": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 5,
}

HOLD_ALLOWED_OPERATIONS = frozenset({
    "install_live",
    "deploy",
    "merge",
    "push",
    "publish",
    "edit_paths",
    "review_admit",
    "all_writes",
    "private_prep",
    "test",
    "research",
})

MUTATING_OPERATIONS = frozenset({
    "install_live",
    "deploy",
    "merge",
    "push",
    "publish",
    "edit_paths",
    "review_admit",
    "all_writes",
})

POLICY_EFFORT_FLOORS = {
    "foundational-invariants": "high",
    "difficult-verification": "high",
    "capability-failure": "high",
}

RISK_Z = {
    "routine": 0.25,
    "standard": 0.50,
    "high_stakes": 1.00,
}

RISK_TIME_BUDGET_SECONDS = {
    "routine": 300,
    "standard": 600,
    "high_stakes": 900,
}

DEFAULT_TOKEN_BUDGET_MAX = 8192

H_MIN = 0.25
H_GAMMA = 0.50
EFFICIENCY_WEIGHT = 0.05
DEFAULT_VOI_THRESHOLD = 0.06
DEFAULT_POLICY_DIGEST = hashlib.sha256(b"policy-v1.5-ratified-2026-12-18").hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_canonical(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def parse_utc(ts: str) -> datetime:
    if not isinstance(ts, str) or not ts.endswith("Z"):
        raise ValueError(f"Non-UTC timestamp: {ts!r}")
    return datetime.fromisoformat(ts[:-1] + "+00:00").astimezone(timezone.utc)


def beta_stats(alpha: float, beta: float) -> tuple[float, float]:
    total = alpha + beta
    mean = alpha / total
    var = (alpha * beta) / ((total * total) * (total + 1.0))
    return mean, math.sqrt(var)


def prior_to_beta(prior: dict[str, Any]) -> tuple[float, float]:
    prov = prior["prior_provenance"]
    if prov == "fallback_uninformative":
        return 2.0, 2.0
    mu0 = min(0.95, max(0.05, prior["score"] / 100.0))
    kappa_base = 2.0 + 6.0 * prior["confidence"]
    fresh_discount = 0.6 if prov == "snapshot_v2_stale" else 1.0
    kappa0 = kappa_base * fresh_discount
    return kappa0 * mu0, kappa0 * (1.0 - mu0)


def compute_required_effort(req: dict[str, Any]) -> str:
    req_effort = req.get("explicit_required_effort") or "minimal"
    exemptions = set(req.get("effort_floor_exemptions", []))
    for reason in req.get("decision_reasons", []):
        if reason in exemptions:
            continue
        floor = POLICY_EFFORT_FLOORS.get(reason)
        if floor and EFFORT_RANK[floor] > EFFORT_RANK[req_effort]:
            req_effort = floor
    return req_effort


def check_active_holds(req: dict[str, Any]) -> str | None:
    op = req["operation"]
    if op not in HOLD_ALLOWED_OPERATIONS:
        return "unknown_hold_operation_fail_closed"
    work_key = req["work_key"]
    live_mode = req["live_mode"]
    for hold in req.get("active_holds", []):
        if live_mode and hold["offline_replay_only"]:
            return "offline_fixture_in_live_mode"
        if hold["status"] != "active":
            continue
        if work_key not in hold["work_keys"]:
            continue
        for hop in hold["operations"]:
            if hop not in HOLD_ALLOWED_OPERATIONS:
                return "unknown_hold_operation_fail_closed"
            if hop == op or (hop == "all_writes" and op in MUTATING_OPERATIONS):
                return f"active_hold_blocking:{hold['hold_id']}"
    return None


def evaluate_confinement(
    candidate: dict[str, Any],
    confinement: dict[str, Any],
    client: str,
    role: str,
) -> list[str]:
    reasons: list[str] = []
    data_class = confinement["data_classification"]
    copy_conf = confinement["copy_confinement"]

    if copy_conf["credential_access_allowed"]:
        reasons.append("credential_access_forbidden")

    if candidate["provider"] != "google_neon":
        return reasons

    surface = candidate["execution_surface"]
    if data_class in ("public_repo", "sanitized_interop"):
        return reasons

    if data_class == "private_non_repo":
        reasons.append("confinement_non_repo_private_forbidden")
        return reasons

    if data_class == "private_repo_unscanned":
        reasons.append("scanner_stop")
        return reasons

    # data_class == "private_repo_scanned"
    if client == "bb" and surface != "scanned_neon_executor":
        reasons.append("legacy_scanned_executor_required")
    elif surface not in ("native_t3_antigravity_neon", "scanned_neon_executor"):
        reasons.append("confinement_invalid_neon_surface")

    receipt = confinement.get("input_scan_receipt")
    if receipt is None:
        reasons.append("scanner_stop")
    else:
        scan_ok = (
            receipt["scanner"] == "installed_neon_executor_input_scan"
            and bool(receipt["scanner_version"].strip())
            and receipt["outcome"] == "pass"
            and not receipt["partial"]
            and receipt["prompt_sha256"] == confinement["prompt_sha256"]
            and receipt["files_sha256"] == confinement["files_sha256"]
        )
        if not scan_ok:
            reasons.append("scanner_stop")

    if not copy_conf["isolated_scanned_copy"] or copy_conf["unrelated_files_allowed"]:
        reasons.append("copy_confinement_violation")
    if role in ("shadow", "tier1_reviewer") and copy_conf["mode"] != "read_only":
        reasons.append("shadow_or_review_must_be_read_only")
    if role == "specialist" and copy_conf["mode"] not in ("read_only", "proposed_patch_only"):
        reasons.append("author_confinement_must_be_proposed_patch_only")

    return reasons


def evaluate_headroom(
    candidate: dict[str, Any],
    role: str,
    now_dt: datetime,
    client: str,
) -> tuple[float | None, list[str]]:
    hr = candidate["headroom"]
    reasons: list[str] = []

    if hr["governor_level"] > 0:
        reasons.append("governor_active")
    if hr["paid_overage_required"]:
        reasons.append("paid_overage_forbidden")
    if hr["extra_credit_counted"]:
        reasons.append("extra_credit_counted_forbidden")
    if hr["frozen"]:
        reasons.append("capacity_frozen")

    snap_dt = parse_utc(hr["snapshot_at_utc"])
    age_s = (now_dt - snap_dt).total_seconds()
    if age_s < 0 or age_s > hr["max_stale_seconds"]:
        reasons.append("capacity_stale")

    if not hr["pooled_routing_active"] and hr["bound_identity_ready"] != "ready":
        reasons.append("bound_identity_exhausted")

    if candidate["provider"] == "claude" and hr["extra_usage_policy"] != "rejected":
        reasons.append("claude_extra_usage_not_rejected")

    if (
        candidate["provider"] == "codex"
        and hr["extra_usage_policy"] == "allowed"
        and not hr["bounded_subscription_exposure"]
    ):
        reasons.append("codex_unbounded_exposure")

    floor = hr["shadow_floor_points"] if role == "shadow" else hr["policy_floor_points"]
    if candidate["provider"] == "google_neon" and client == "bb":
        floor = max(floor, 20.0)

    scale = hr["scale_points"]
    net_primary = hr["raw_free_points"] - hr["deductions_points"]
    if net_primary < floor:
        reasons.append("shadow_reserve_floor_unmet" if role == "shadow" else "headroom_below_floor")

    surplus_primary = max(0.0, min(1.0, (net_primary - floor) / max(1e-9, scale - floor)))
    surplus = surplus_primary

    if hr["accounting_mode"] == "dual_window_headroom_points":
        sec_raw = hr.get("secondary_window_raw_free_points")
        sec_ded = hr.get("secondary_window_deductions_points")
        if sec_raw is None or sec_ded is None:
            reasons.append("missing_secondary_window_headroom")
        else:
            net_sec = sec_raw - sec_ded
            if net_sec < floor:
                code = "shadow_reserve_floor_unmet" if role == "shadow" else "headroom_below_floor"
                if code not in reasons:
                    reasons.append(code)
            surplus_sec = max(0.0, min(1.0, (net_sec - floor) / max(1e-9, scale - floor)))
            surplus = min(surplus_primary, surplus_sec)

    if reasons:
        return None, reasons
    return surplus, []


def filter_and_rank(
    req: dict[str, Any],
    role: str,
    confinement: dict[str, Any],
    excluded_lab: str | None,
    required_effort: str,
    enforce_explicit_pin: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    now_dt = parse_utc(req["now_utc"])
    z_risk = RISK_Z[req["risk_tier"]]
    ranked: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for cand in req["candidates"]:
        reasons: list[str] = []
        mid = cand["model_id"]
        effort = cand["effort"]

        if FORBIDDEN_GPT62_RE.match(mid):
            reasons.append("forbidden_model_gpt62")
        elif mid not in APPROVED_SERVICE_IDS:
            reasons.append("unapproved_model_id")

        if effort not in cand["supported_efforts"]:
            reasons.append("effort_unsupported_on_profile")
        elif EFFORT_RANK[effort] < EFFORT_RANK[required_effort]:
            reasons.append("effort_floor_unmet")

        if excluded_lab is not None and cand["lab"] == excluded_lab:
            reasons.append(
                "same_lab_shadow_forbidden"
                if role == "shadow"
                else "same_lab_reviewer_forbidden"
            )

        if enforce_explicit_pin:
            pin_model = req.get("explicit_required_model_id")
            pin_lab = req.get("explicit_required_lab")
            if pin_model is not None and mid != pin_model:
                reasons.append("excluded_by_explicit_pin")
            if pin_lab is not None and cand["lab"] != pin_lab:
                reasons.append("excluded_by_explicit_pin")

        reasons.extend(evaluate_confinement(cand, confinement, req["client"], role))
        surplus, hr_reasons = evaluate_headroom(cand, role, now_dt, req["client"])
        reasons.extend(hr_reasons)

        if reasons:
            excluded.append({
                "model_id": mid,
                "effort": effort,
                "role_evaluated": role,
                "reasons": list(dict.fromkeys(reasons)),
            })
            continue

        assert surplus is not None
        a0, b0 = prior_to_beta(cand["prior"])
        alpha = a0 + cand["local_successes"]
        beta = b0 + cand["local_failures"]
        p_hat, sigma = beta_stats(alpha, beta)
        h_mult = H_MIN + (1.0 - H_MIN) * (surplus ** H_GAMMA)
        eff_mod = 1.0 + EFFICIENCY_WEIGHT * cand["prior"]["efficiency_norm"]
        utility = max(0.0, p_hat - z_risk * sigma) * h_mult * eff_mod

        ranked.append({
            "rank": 0,
            "model_id": mid,
            "effort": effort,
            "lab": cand["lab"],
            "provider": cand["provider"],
            "execution_surface": cand["execution_surface"],
            "utility": round(utility, 8),
            "posterior_mean": round(p_hat, 8),
            "posterior_std": round(sigma, 8),
            "surplus_headroom_ratio": round(surplus, 8),
            "headroom_multiplier": round(h_mult, 8),
            "prior_provenance": cand["prior"]["prior_provenance"],
            "_eval_gap": cand["prior"]["in_next_discriminating_eval"],
            "_net_points": round(
                min(
                    cand["headroom"]["raw_free_points"] - cand["headroom"]["deductions_points"],
                    (
                        cand["headroom"]["secondary_window_raw_free_points"]
                        - cand["headroom"]["secondary_window_deductions_points"]
                    )
                    if cand["headroom"]["accounting_mode"] == "dual_window_headroom_points"
                    else float("inf"),
                ),
                4,
            ),
            "_scale_points": cand["headroom"]["scale_points"],
            "_snapshot_at_utc": cand["headroom"]["snapshot_at_utc"],
        })

    ranked.sort(
        key=lambda r: (
            -r["utility"],
            -r["surplus_headroom_ratio"],
            -r["posterior_mean"],
            r["model_id"],
            r["effort"],
        )
    )
    for idx, item in enumerate(ranked, start=1):
        item["rank"] = idx
    return ranked, excluded


def route_request(req: dict[str, Any]) -> dict[str, Any]:
    VALIDATOR.validate(req)
    req_effort = compute_required_effort(req)
    role = req["role"]

    hold_reason = check_active_holds(req)
    if hold_reason is not None:
        return _build_decision(
            req=req,
            decision_status="hold",
            hold_reason=hold_reason,
            required_effort=req_effort,
            ranked=[],
            excluded=[],
            shadow_decision="not_applicable",
            shadow_skip_reason=hold_reason,
        )

    excluded_lab: str | None = None
    if role == "tier1_reviewer":
        if not req.get("verified_producer_lab"):
            return _build_decision(
                req=req,
                decision_status="hold",
                hold_reason="missing_producer_provenance",
                required_effort=req_effort,
                ranked=[],
                excluded=[],
                shadow_decision="not_applicable",
                shadow_skip_reason="missing_producer_provenance",
            )
        excluded_lab = req["verified_producer_lab"]

    ranked, excluded = filter_and_rank(
        req=req,
        role=role,
        confinement=req["confinement"],
        excluded_lab=excluded_lab,
        required_effort=req_effort,
        enforce_explicit_pin=True,
    )

    if not ranked:
        reason = "no_eligible_candidate"
        if req.get("explicit_required_model_id") or req.get("explicit_required_effort"):
            reason = "required_seat_or_effort_unavailable"
        return _build_decision(
            req=req,
            decision_status="hold",
            hold_reason=reason,
            required_effort=req_effort,
            ranked=[],
            excluded=excluded,
            shadow_decision="not_applicable",
            shadow_skip_reason=reason,
        )

    winner = ranked[0]
    execution_budget = {
        "elapsed_seconds": float(req.get("elapsed_seconds", 0.0)),
        "time_budget_seconds": RISK_TIME_BUDGET_SECONDS[req["risk_tier"]],
        "token_budget_max": int(req.get("token_budget_max", DEFAULT_TOKEN_BUDGET_MAX)),
        "provider_net_headroom_points": winner["_net_points"],
        "provider_scale_points": winner["_scale_points"],
        "surplus_headroom_ratio": winner["surplus_headroom_ratio"],
        "budget_snapshot_at_utc": winner["_snapshot_at_utc"],
    }

    shadow_decision = "not_applicable"
    shadow_model = None
    shadow_effort = None
    shadow_lab = None
    shadow_voi = None
    shadow_skip_reason = None
    shadow_budget = None
    pre_review = None

    if role == "specialist":
        trial_arm = req.get("pre_review_trial_arm", "off")
        match_id = req.get("prospective_match_id")
        if trial_arm == "control":
            pre_review = {
                "trial_arm": "control",
                "prospective_match_id": match_id,
                "action": "skip_pre_review",
                "model_id": None,
                "effort": None,
                "lab": None,
                "skip_reason": "ab_control_arm",
                "counts_as_tier1_review": False,
                "replaces_counted_review": False,
                "can_close_gate": False,
            }
        elif trial_arm == "treatment":
            pre_conf = req.get("shadow_confinement") or req["confinement"]
            pre_ranked, pre_excluded = filter_and_rank(
                req=req,
                role="shadow",
                confinement=pre_conf,
                excluded_lab=winner["lab"],
                required_effort="minimal",
                enforce_explicit_pin=False,
            )
            if pre_ranked:
                pr_top = pre_ranked[0]
                pre_review = {
                    "trial_arm": "treatment",
                    "prospective_match_id": match_id,
                    "action": "run_pre_review",
                    "model_id": pr_top["model_id"],
                    "effort": pr_top["effort"],
                    "lab": pr_top["lab"],
                    "skip_reason": None,
                    "counts_as_tier1_review": False,
                    "replaces_counted_review": False,
                    "can_close_gate": False,
                }
            else:
                has_pre_reserve_fail = any(
                    "shadow_reserve_floor_unmet" in e["reasons"] for e in pre_excluded
                )
                pre_review = {
                    "trial_arm": "treatment",
                    "prospective_match_id": match_id,
                    "action": "skip_pre_review",
                    "model_id": None,
                    "effort": None,
                    "lab": None,
                    "skip_reason": (
                        "pre_review_reserve_floor_unmet"
                        if has_pre_reserve_fail
                        else "no_eligible_cross_lab_pre_reviewer"
                    ),
                    "counts_as_tier1_review": False,
                    "replaces_counted_review": False,
                    "can_close_gate": False,
                }

        if req["shadow_mode"] == "off":
            shadow_decision = "skip_shadow"
            shadow_skip_reason = "shadow_mode_off"
        else:
            shadow_conf = req.get("shadow_confinement") or req["confinement"]
            shadow_ranked, shadow_excluded = filter_and_rank(
                req=req,
                role="shadow",
                confinement=shadow_conf,
                excluded_lab=winner["lab"],
                required_effort="minimal",
                enforce_explicit_pin=False,
            )
            excluded.extend(shadow_excluded)
            if not shadow_ranked:
                shadow_decision = "skip_shadow"
                has_reserve_fail = any(
                    "shadow_reserve_floor_unmet" in e["reasons"]
                    for e in shadow_excluded
                )
                shadow_skip_reason = (
                    "shadow_reserve_floor_unmet"
                    if has_reserve_fail
                    else "no_confinement_eligible_cross_lab_shadow"
                )
            else:
                pair_map = {
                    (
                        p["specialist_model_id"],
                        p["specialist_effort"],
                        p["shadow_model_id"],
                        p["shadow_effort"],
                        p["task_class"],
                    ): p
                    for p in req.get("pair_posteriors", [])
                }
                scored_shadows: list[tuple[float, dict[str, Any]]] = []
                for sc in shadow_ranked:
                    key = (
                        winner["model_id"],
                        winner["effort"],
                        sc["model_id"],
                        sc["effort"],
                        req["task_class"],
                    )
                    pst = pair_map.get(key)
                    if pst:
                        _, sigma_calib = beta_stats(pst["alpha_agree"], pst["beta_agree"])
                    else:
                        _, sigma_calib = beta_stats(1.0, 1.0)
                    proximity = max(0.15, 1.0 - abs(winner["posterior_mean"] - sc["posterior_mean"]))
                    eval_boost = 1.25 if (winner["_eval_gap"] and sc["_eval_gap"]) else 1.0
                    voi = sigma_calib * proximity * sc["headroom_multiplier"] * eval_boost
                    scored_shadows.append((round(voi, 8), sc))

                scored_shadows.sort(
                    key=lambda pair: (
                        -pair[0],
                        -pair[1]["surplus_headroom_ratio"],
                        pair[1]["model_id"],
                        pair[1]["effort"],
                    )
                )
                best_voi, best_shadow = scored_shadows[0]
                threshold = req.get("shadow_voi_threshold", DEFAULT_VOI_THRESHOLD)
                if req["shadow_mode"] == "auto" and best_voi < threshold:
                    shadow_decision = "skip_shadow"
                    shadow_voi = best_voi
                    shadow_skip_reason = "voi_below_threshold"
                else:
                    shadow_decision = "run_shadow"
                    shadow_model = best_shadow["model_id"]
                    shadow_effort = best_shadow["effort"]
                    shadow_lab = best_shadow["lab"]
                    shadow_voi = best_voi
                    shadow_budget = {
                        "max_output_tokens": 4096,
                        "timeout_seconds": 180,
                        "read_only_or_synthetic_only": True,
                        "substitutes_for_tier1_review": False,
                    }

    clean_ranked = [{k: v for k, v in item.items() if not k.startswith("_")} for item in ranked]
    return _build_decision(
        req=req,
        decision_status="selected",
        hold_reason=None,
        required_effort=req_effort,
        execution_budget=execution_budget,
        ranked=clean_ranked,
        excluded=excluded,
        shadow_decision=shadow_decision,
        shadow_model_id=shadow_model,
        shadow_effort=shadow_effort,
        shadow_lab=shadow_lab,
        shadow_voi=shadow_voi,
        shadow_skip_reason=shadow_skip_reason,
        shadow_budget=shadow_budget,
        pre_review=pre_review,
    )


def _build_decision(
    *,
    req: dict[str, Any],
    decision_status: str,
    hold_reason: str | None,
    required_effort: str,
    execution_budget: dict[str, Any] | None = None,
    ranked: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
    shadow_decision: str,
    shadow_model_id: str | None = None,
    shadow_effort: str | None = None,
    shadow_lab: str | None = None,
    shadow_voi: float | None = None,
    shadow_skip_reason: str | None = None,
    shadow_budget: dict[str, Any] | None = None,
    pre_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    winner = ranked[0] if ranked else None
    binding_payload = {
        "request_id": req["request_id"],
        "work_key": req["work_key"],
        "task_class": req["task_class"],
        "role": req["role"],
        "decision_status": decision_status,
        "required_effort": required_effort,
        "selected_model_id": winner["model_id"] if winner else None,
        "selected_effort": winner["effort"] if winner else None,
        "selected_lab": winner["lab"] if winner else None,
        "selected_execution_surface": winner["execution_surface"] if winner else None,
        "budget_snapshot_at_utc": execution_budget["budget_snapshot_at_utc"] if execution_budget else None,
        "policy_digest_sha256": req["policy_digest_sha256"],
        "shadow_decision": shadow_decision,
        "shadow_model_id": shadow_model_id,
        "pre_review_model_id": pre_review["model_id"] if pre_review else None,
    }
    decision = {
        "schema_version": "elench.routing_decision.v1",
        "request_id": req["request_id"],
        "work_key": req["work_key"],
        "task_class": req["task_class"],
        "role": req["role"],
        "decision_status": decision_status,
        "hold_reason": hold_reason,
        "required_effort": required_effort,
        "selected_model_id": winner["model_id"] if winner else None,
        "selected_effort": winner["effort"] if winner else None,
        "selected_lab": winner["lab"] if winner else None,
        "selected_execution_surface": winner["execution_surface"] if winner else None,
        "execution_budget": execution_budget,
        "ranked_candidates": ranked,
        "excluded_candidates": excluded,
        "shadow_decision": shadow_decision,
        "shadow_model_id": shadow_model_id,
        "shadow_effort": shadow_effort,
        "shadow_lab": shadow_lab,
        "shadow_voi": shadow_voi,
        "shadow_skip_reason": shadow_skip_reason,
        "shadow_budget": shadow_budget,
        "pre_review": pre_review,
        "policy_digest_sha256": req["policy_digest_sha256"],
        "decision_digest_sha256": sha256_canonical(binding_payload),
    }
    VALIDATOR.validate(decision)
    return decision


def evaluate_review_reform(
    *,
    work_key: str,
    head_sha: str,
    criteria: list[dict[str, Any]],
    rounds: list[dict[str, Any]],
    dispatch_receipt_join_present: bool = True,
    escaped_defect_join_present: bool = True,
) -> dict[str, Any]:
    """Evaluate mk-dtb2x.2 three-outcome completion criteria + mk-sla01.21 livelock stop rule."""
    normalized_rounds: list[dict[str, Any]] = []
    for idx, r in enumerate(rounds, start=1):
        sev = 100 * r["p0_count"] + 25 * r["p1_count"] + 5 * r["p2_count"] + r["p3_count"]
        normalized_rounds.append({
            "round_index": idx,
            "p0_count": r["p0_count"],
            "p1_count": r["p1_count"],
            "p2_count": r["p2_count"],
            "p3_count": r["p3_count"],
            "weighted_severity": sev,
            "safety_refusal": bool(r.get("safety_refusal", False)),
        })

    latest = normalized_rounds[-1]
    any_safety_refusal = any(r["safety_refusal"] for r in normalized_rounds)
    has_critical_not_met = any(c["critical"] and c["outcome"] == "not_met" for c in criteria)
    has_any_not_met = any(c["outcome"] == "not_met" for c in criteria)
    has_limit = any(c["outcome"] == "met_with_limit" for c in criteria)

    sev_fell_two_rounds = (
        len(normalized_rounds) >= 3
        and normalized_rounds[-1]["weighted_severity"]
        < normalized_rounds[-2]["weighted_severity"]
        < normalized_rounds[-3]["weighted_severity"]
    )

    stop_rule_triggered = False
    if any_safety_refusal:
        recommendation = "halt_safety_refusal"
    elif latest["p0_count"] > 0 or latest["p1_count"] > 0 or has_critical_not_met:
        recommendation = "send_back_fix"
    elif not has_any_not_met and not has_limit and latest["p2_count"] == 0:
        recommendation = "accept"
    elif sev_fell_two_rounds:
        recommendation = "accept_limits"
        stop_rule_triggered = True
    elif not has_any_not_met and has_limit:
        recommendation = "accept_limits"
    else:
        recommendation = "send_back_fix"

    result = {
        "schema_version": "elench.review_reform_eval.v1",
        "work_key": work_key,
        "head_sha": head_sha,
        "criteria": criteria,
        "round_history": normalized_rounds,
        "recommendation": recommendation,
        "stop_rule_triggered": stop_rule_triggered,
        "waives_human_merge_gate": False,
        "r7_join_audit": {
            "distinct_heads_only_undercount_guarded": True,
            "dispatch_receipt_join_present": dispatch_receipt_join_present,
            "escaped_defect_join_present": escaped_defect_join_present,
        },
    }
    VALIDATOR.validate(result)
    return result


def verify_shadow_record(record: dict[str, Any]) -> None:
    """Fail-closed validation of sealed pre-reveal shadow prediction & invariants."""
    VALIDATOR.validate(record)
    if record["specialist_lab"] == record["shadow_lab"]:
        raise ValueError("same_lab_shadow_forbidden")
    if record["shipping_path_mutated"] is not False:
        raise ValueError("shadow_shipping_path_violation")
    if record["substitutes_for_tier1_review"] is not False:
        raise ValueError("shadow_cannot_substitute_tier1_review")
    if record["pre_reveal_prediction"]["case_id"] != record["case_id"]:
        raise ValueError("prediction_case_id_mismatch")

    expected_hash = sha256_canonical(record["pre_reveal_prediction"])
    if record["prediction_sha256"] != expected_hash:
        raise ValueError("invalid_prediction_seal")

    sealed_dt = parse_utc(record["sealed_utc"])
    revealed_dt = parse_utc(record["specialist_revealed_utc"])
    if sealed_dt >= revealed_dt:
        raise ValueError("post_reveal_prediction_rejected")


def init_posterior_state(
    *,
    specialist_model_id: str,
    specialist_effort: str,
    shadow_model_id: str,
    shadow_effort: str,
    task_class: str,
    risk_tier: str = "standard",
    pilot_records_verified: int = 0,
) -> dict[str, Any]:
    state = {
        "schema_version": "elench.posterior_state.v1",
        "specialist_model_id": specialist_model_id,
        "specialist_effort": specialist_effort,
        "shadow_model_id": shadow_model_id,
        "shadow_effort": shadow_effort,
        "task_class": task_class,
        "risk_tier": risk_tier,
        "pilot_records_verified": pilot_records_verified,
        "alpha_agree": 1.0,
        "beta_agree": 1.0,
        "alpha_transfer": 1.0,
        "beta_transfer": 1.0,
        "n_sealed_comparisons": 0,
        "seen_case_ids": [],
        "recent_critical_misses": [],
        "shadow_unique_catches_total": 0,
        "transfer_results": [],
        "elench_metrics_escape_regression": False,
        "graduation": {
            "status": "provisional",
            "eligible_for_specialist_promotion": False,
            "relaxes_tier1_review": False,
            "blocking_reasons": [],
            "agreement_lcb90": 0.0,
            "transfer_pass_rate": None,
        },
    }
    state["graduation"] = evaluate_graduation(state)
    VALIDATOR.validate(state)
    return state


def ingest_shadow_record(state: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    verify_shadow_record(record)
    if (
        record["specialist_model_id"] != state["specialist_model_id"]
        or record["specialist_effort"] != state["specialist_effort"]
        or record["shadow_model_id"] != state["shadow_model_id"]
        or record["shadow_effort"] != state["shadow_effort"]
        or record["task_class"] != state["task_class"]
    ):
        raise ValueError("posterior_tuple_mismatch")
    if record["case_id"] in state["seen_case_ids"]:
        raise ValueError("duplicate_shadow_case_id")

    nxt = copy.deepcopy(state)
    score = record["agreement_score"]
    nxt["alpha_agree"] = round(nxt["alpha_agree"] + score, 6)
    nxt["beta_agree"] = round(nxt["beta_agree"] + (1.0 - score), 6)
    nxt["n_sealed_comparisons"] += 1
    nxt["seen_case_ids"].append(record["case_id"])
    nxt["recent_critical_misses"] = (
        nxt["recent_critical_misses"] + [record["shadow_critical_miss"]]
    )[-5:]
    nxt["shadow_unique_catches_total"] += len(record["shadow_unique_catches"])
    nxt["graduation"] = evaluate_graduation(nxt)
    VALIDATOR.validate(nxt)
    return nxt


def ingest_transfer_result(state: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    if not result.get("heldout_unseen"):
        raise ValueError("transfer_case_not_heldout")
    if result["transfer_case_id"] == result["source_case_id"]:
        raise ValueError("transfer_case_not_heldout")
    if result["transfer_case_id"] in state["seen_case_ids"]:
        raise ValueError("transfer_case_not_heldout")
    if any(r["transfer_case_id"] == result["transfer_case_id"] for r in state["transfer_results"]):
        raise ValueError("duplicate_transfer_case_id")

    nxt = copy.deepcopy(state)
    nxt["transfer_results"].append(result)
    if result["passed"]:
        nxt["alpha_transfer"] = round(nxt["alpha_transfer"] + 1.0, 6)
    else:
        nxt["beta_transfer"] = round(nxt["beta_transfer"] + 1.0, 6)
    nxt["graduation"] = evaluate_graduation(nxt)
    VALIDATOR.validate(nxt)
    return nxt


def evaluate_graduation(state: dict[str, Any]) -> dict[str, Any]:
    mean_a, std_a = beta_stats(state["alpha_agree"], state["beta_agree"])
    lcb90 = max(0.0, round(mean_a - 1.2816 * std_a, 6))
    transfers = state["transfer_results"]
    transfer_rate = (
        round(sum(1 for t in transfers if t["passed"]) / len(transfers), 6)
        if transfers
        else None
    )

    min_comp = 10 if state["risk_tier"] == "high_stakes" else 5
    reasons: list[str] = []

    if state["pilot_records_verified"] < 2:
        reasons.append("pilot_rubric_gate_unmet")
    if state["n_sealed_comparisons"] < min_comp:
        reasons.append("insufficient_sealed_comparisons")
    if lcb90 < 0.75:
        reasons.append("agreement_lcb90_below_threshold")
    if any(state["recent_critical_misses"]):
        reasons.append("recent_critical_miss_present")
    if len(transfers) < 3:
        reasons.append("insufficient_heldout_transfer_tests")
    elif transfer_rate is None or transfer_rate < 0.80:
        reasons.append("transfer_pass_rate_below_threshold")
    elif not (transfers[-1]["passed"] and transfers[-2]["passed"]):
        reasons.append("last_two_transfers_not_passed")
    if state["elench_metrics_escape_regression"]:
        reasons.append("elench_metrics_escape_regression")

    if state["elench_metrics_escape_regression"]:
        status = "held_regression"
    elif not reasons:
        status = "graduated"
    elif state["pilot_records_verified"] < 2:
        status = "provisional"
    else:
        status = "calibrating"

    return {
        "status": status,
        "eligible_for_specialist_promotion": status == "graduated",
        "relaxes_tier1_review": False,
        "blocking_reasons": reasons,
        "agreement_lcb90": lcb90,
        "transfer_pass_rate": transfer_rate,
    }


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
        "policy_digest_sha256": DEFAULT_POLICY_DIGEST,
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
        "policy_digest_sha256": DEFAULT_POLICY_DIGEST,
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
