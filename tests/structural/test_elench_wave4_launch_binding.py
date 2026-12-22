#!/usr/bin/env python3
"""Deterministic offline tests for Elench launch binding (dispatch.sh + task-delivery.py + CLI).

Covers:
  - CLI `elench route --preview --policy-file` cryptographic binding and mismatch rejection
  - CLI regular-file loader parity (symlinks, FIFOs, duplicate JSON keys) on `elench route`
  - `elench launch verify` and `elench launch receipt` across primary, shadow, and tier1_review lanes
  - Failure-mode matrix: hold status, unverified policy, missing/mismatched digest, tampered budgets,
    same-lab shadow, forged model lab, forbidden model overrides, explicit effort/role/engine mismatch,
    Neon scanner_stop (exit 3) including missing confinement, prompt/files hash mismatch, shadow-only
    Funes blinding, and symlink ancestor / 0644 tightening / torn-tail launch log guards (exit 4)
  - Real `bash scripts/dispatch.sh` dry-run, passthrough allowlist blocking config/profile/provider
    overrides, empty `--elench-decision=`, live receipt emission, and isolated token leak scan
  - `scripts/task-delivery.py` optional Elench envelope, budget, scorecard join keys, blinding guard,
    and option-smuggling refusal in `prepare_dispatch`
"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from elench.engine import (  # noqa: E402
    compute_decision_digest,
    route_request,
    route_request_with_policy_file,
    sha256_regular_policy_file,
)
from elench.funes import build_pre_reveal_injection  # noqa: E402
from elench.launch import (  # noqa: E402
    ReceiptWriteError,
    ScannerStopError,
    emit_launch_receipt,
    verify_launch_binding,
)

ROUTE_SCRIPT = REPO_ROOT / "scripts" / "elench-route.py"
DISPATCH_SCRIPT = REPO_ROOT / "scripts" / "dispatch.sh"
TASK_DELIVERY_SCRIPT = REPO_ROOT / "scripts" / "task-delivery.py"
POLICY_FILE = REPO_ROOT / "config" / "fleet-policy.yaml"
SHIPPED_FUNES_REGISTRY = REPO_ROOT / "config" / "elench-funes-lessons.json"
SAMPLE_REQUEST = REPO_ROOT / "tests" / "fixtures" / "elench" / "sample_routing_request.json"


def _load_task_delivery():
    spec = importlib.util.spec_from_file_location("task_delivery_launch_binding", TASK_DELIVERY_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_elench(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-IB", str(ROUTE_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _make_verified_decision(
    *,
    role: str = "specialist",
    verified_producer_lab: str | None = None,
    shadow_mode: str = "auto",
    select_model: str = "claude-opus-5-5",
    shadow_model: str = "gemini-4-neon",
    policy_path: Path = POLICY_FILE,
) -> dict[str, Any]:
    req = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    req["role"] = role
    req["verified_producer_lab"] = verified_producer_lab
    req["shadow_mode"] = shadow_mode
    req["pre_review_trial_arm"] = "off"
    req["explicit_required_model_id"] = select_model
    req.pop("policy_digest_sha256", None)

    for cand in req["candidates"]:
        if cand["model_id"] == select_model:
            cand["prior"]["score"] = 96.0
        elif cand["model_id"] == shadow_model:
            cand["prior"]["score"] = 84.0
        else:
            cand["prior"]["score"] = 70.0
    return route_request_with_policy_file(req, policy_path)


def _write_json(path: Path, obj: Any) -> Path:
    path.write_text(json.dumps(obj, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _make_scan_receipt(
    *,
    outcome: str = "pass",
    partial: bool = False,
    prompt_sha: str | None = None,
    files_sha: str | None = None,
    scanner: str = "installed_neon_executor_input_scan",
) -> dict[str, Any]:
    return {
        "scanner": scanner,
        "scanner_version": "1.2.0",
        "prompt_sha256": prompt_sha or hashlib.sha256(b"bounded task prompt").hexdigest(),
        "files_sha256": files_sha or hashlib.sha256(b"task-scoped files").hexdigest(),
        "outcome": outcome,
        "partial": partial,
        "scanned_utc": "2026-12-18T21:24:00Z",
    }


def _make_funes_injection(tmp_path: Path) -> Path:
    reg = json.loads(SHIPPED_FUNES_REGISTRY.read_text(encoding="utf-8"))
    inj = build_pre_reveal_injection(reg, tags=["bash"])
    return _write_json(tmp_path / "funes-injection.json", inj)


# ---------------------------------------------------------------------------
# 1. CLI --policy-file Binding & Safe Loader Parity
# ---------------------------------------------------------------------------


def test_cli_route_policy_file_binds_verified_digest_and_rejects_mismatch_and_unsafe_files(tmp_path: Path):
    policy_sha = sha256_regular_policy_file(POLICY_FILE)
    req = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    req["policy_digest_sha256"] = policy_sha
    req_match_path = _write_json(tmp_path / "req-match.json", req)

    proc_ok = _run_elench(
        "route",
        "--preview",
        "--request",
        str(req_match_path),
        "--policy-file",
        str(POLICY_FILE),
        "--json",
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    dec = json.loads(proc_ok.stdout)
    assert dec["policy_digest_verified"] is True
    assert dec["policy_digest_sha256"] == policy_sha
    assert dec["decision_digest_sha256"] == compute_decision_digest(dec)

    req_bad = copy.deepcopy(req)
    req_bad["policy_digest_sha256"] = "0" * 64
    req_bad_path = _write_json(tmp_path / "req-bad.json", req_bad)
    proc_bad = _run_elench(
        "route",
        "--preview",
        "--request",
        str(req_bad_path),
        "--policy-file",
        str(POLICY_FILE),
    )
    assert proc_bad.returncode == 2
    assert "policy_digest_mismatch" in proc_bad.stderr

    sym_req = tmp_path / "req-sym.json"
    sym_req.symlink_to(req_match_path)
    p_sym = _run_elench("route", "--preview", "--request", str(sym_req))
    assert p_sym.returncode == 2
    assert "cannot_open_input_file" in p_sym.stderr

    fifo_req = tmp_path / "req.fifo"
    os.mkfifo(fifo_req)
    p_fifo = _run_elench("route", "--preview", "--request", str(fifo_req))
    assert p_fifo.returncode == 2
    assert "input_file_not_regular" in p_fifo.stderr

    dup_req = tmp_path / "req-dup.json"
    dup_req.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    p_dup = _run_elench("route", "--preview", "--request", str(dup_req))
    assert p_dup.returncode == 2
    assert "duplicate_json_key:a" in p_dup.stderr


# ---------------------------------------------------------------------------
# 2. Launch Binding Verification & Full Security Matrix
# ---------------------------------------------------------------------------


def test_verify_launch_binding_primary_shadow_tier1_and_fail_closed_matrix(tmp_path: Path):
    dec = _make_verified_decision(select_model="claude-opus-5-5", shadow_model="gemini-4-neon")
    dec_path = _write_json(tmp_path / "decision.json", dec)
    digest = dec["decision_digest_sha256"]
    inj_path = _make_funes_injection(tmp_path)

    # Primary lane binds cleanly
    bound_primary = verify_launch_binding(
        decision_path=dec_path,
        expected_digest=digest,
        policy_path=POLICY_FILE,
        lane="primary",
        explicit_role="routine-execution",
        require_dispatch_engine=True,
    )
    assert bound_primary["verified"] is True
    assert bound_primary["bound_model_id"] == "claude-opus-5-5"
    assert bound_primary["resolved_dispatch_engine"] == "claude"
    assert bound_primary["relaxes_tier1_review"] is False
    assert bound_primary["funes_injection_digest_sha256"] is None

    # Shadow lane binds cross-lab Neon + verified Funes pre-reveal injection
    bound_shadow = verify_launch_binding(
        decision_path=dec_path,
        expected_digest=digest,
        policy_path=POLICY_FILE,
        lane="shadow",
        funes_injection_path=inj_path,
        confinement_class="public_repo",
    )
    assert bound_shadow["bound_model_id"] == "gemini-4-neon"
    assert bound_shadow["funes_injection_digest_sha256"] is not None
    assert bound_shadow["time_budget_seconds"] == 180
    assert bound_shadow["token_budget_max"] == 4096

    # require_dispatch_engine=True rejects providers without a native dispatch.sh CLI engine
    with pytest.raises(ValueError, match="unsupported_dispatch_provider:google_neon"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="public_repo",
            require_dispatch_engine=True,
        )

    # Tampered Funes injection fails closed even on shadow lane
    tampered_inj = json.loads(inj_path.read_text(encoding="utf-8"))
    tampered_inj["injection_digest_sha256"] = "0" * 64
    tampered_inj_path = _write_json(tmp_path / "tampered-inj.json", tampered_inj)
    with pytest.raises(ValueError, match="tampered_funes_injection"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            funes_injection_path=tampered_inj_path,
            confinement_class="public_repo",
        )

    # Hold decision fails closed
    req_hold = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    req_hold["role"] = "tier1_reviewer"
    req_hold["verified_producer_lab"] = None
    req_hold.pop("policy_digest_sha256", None)
    dec_hold = route_request_with_policy_file(req_hold, POLICY_FILE)
    assert dec_hold["decision_status"] == "hold"
    dec_hold_path = _write_json(tmp_path / "decision-hold.json", dec_hold)
    with pytest.raises(ValueError, match="decision_not_selected"):
        verify_launch_binding(
            decision_path=dec_hold_path,
            expected_digest=dec_hold["decision_digest_sha256"],
            policy_path=POLICY_FILE,
        )

    # Unverified policy_digest_verified=False fails closed even when policy SHA matches
    req_unver = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    req_unver["policy_digest_sha256"] = sha256_regular_policy_file(POLICY_FILE)
    req_unver["shadow_mode"] = "off"
    req_unver["pre_review_trial_arm"] = "off"
    dec_unver = route_request(req_unver, policy_digest_verified=False)
    dec_unver_path = _write_json(tmp_path / "decision-unver.json", dec_unver)
    with pytest.raises(ValueError, match="unverified_policy_digest_in_decision"):
        verify_launch_binding(
            decision_path=dec_unver_path,
            expected_digest=dec_unver["decision_digest_sha256"],
            policy_path=POLICY_FILE,
        )

    # Shadow lane refused when decision skipped shadow
    dec_no_shadow = _make_verified_decision(select_model="claude-opus-5-5", shadow_mode="off")
    dec_no_shadow_path = _write_json(tmp_path / "decision-noshadow.json", dec_no_shadow)
    with pytest.raises(ValueError, match="shadow_lane_not_selected"):
        verify_launch_binding(
            decision_path=dec_no_shadow_path,
            expected_digest=dec_no_shadow["decision_digest_sha256"],
            policy_path=POLICY_FILE,
            lane="shadow",
        )

    # Forged same-lab shadow with recomputed digest fails closed
    same_lab = copy.deepcopy(dec)
    same_lab["shadow_lab"] = same_lab["selected_lab"]
    same_lab["decision_digest_sha256"] = compute_decision_digest(same_lab)
    same_lab_path = _write_json(tmp_path / "decision-samelab.json", same_lab)
    with pytest.raises(ValueError, match="same_lab_shadow_forbidden"):
        verify_launch_binding(
            decision_path=same_lab_path,
            expected_digest=same_lab["decision_digest_sha256"],
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="public_repo",
        )

    # Forged selected_lab mismatch against canonical model registry fails closed
    wrong_lab = copy.deepcopy(dec)
    wrong_lab["selected_lab"] = "openai"
    wrong_lab["decision_digest_sha256"] = compute_decision_digest(wrong_lab)
    wrong_lab_path = _write_json(tmp_path / "decision-wronglab.json", wrong_lab)
    with pytest.raises(ValueError, match="bound_model_lab_mismatch"):
        verify_launch_binding(
            decision_path=wrong_lab_path,
            expected_digest=wrong_lab["decision_digest_sha256"],
            policy_path=POLICY_FILE,
            lane="primary",
        )

    # Tier 1 review lane requires role == "tier1_reviewer" and explicit_role matches
    with pytest.raises(ValueError, match="tier1_review_lane_requires_tier1_reviewer_decision"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="tier1_review",
        )
    with pytest.raises(ValueError, match="role_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            explicit_role="cross-lab-review",
        )
    with pytest.raises(ValueError, match="role_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            explicit_role="plan-review",
        )
    with pytest.raises(ValueError, match="unknown_dispatch_role"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            explicit_role="unlisted-custom-role",
        )
    dec_t1 = _make_verified_decision(
        role="tier1_reviewer",
        verified_producer_lab="anthropic",
        shadow_mode="off",
        select_model="gpt-6.3-astra",
    )
    dec_t1_path = _write_json(tmp_path / "decision-t1.json", dec_t1)
    bound_t1 = verify_launch_binding(
        decision_path=dec_t1_path,
        expected_digest=dec_t1["decision_digest_sha256"],
        policy_path=POLICY_FILE,
        lane="tier1_review",
        explicit_role="cross-lab-review",
        require_dispatch_engine=True,
    )
    assert bound_t1["bound_model_id"] == "gpt-6.3-astra"
    assert bound_t1["resolved_dispatch_engine"] == "codex"

    # Planning and frontier-planning are mapped execution roles (allowed on specialist, refused on tier1_reviewer)
    for exec_role in ("planning", "frontier-planning"):
        bound_exec = verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            explicit_role=exec_role,
        )
        assert bound_exec["verified"] is True
        with pytest.raises(ValueError, match="role_mismatch"):
            verify_launch_binding(
                decision_path=dec_t1_path,
                expected_digest=dec_t1["decision_digest_sha256"],
                policy_path=POLICY_FILE,
                lane="primary",
                explicit_role=exec_role,
            )

    with pytest.raises(ValueError, match="role_mismatch"):
        verify_launch_binding(
            decision_path=dec_t1_path,
            expected_digest=dec_t1["decision_digest_sha256"],
            policy_path=POLICY_FILE,
            lane="primary",
            explicit_role="routine-execution",
        )

    # Blinding violation: Funes pre-reveal injection forbidden on primary or tier1_review
    with pytest.raises(ValueError, match="blinding_violation"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            funes_injection_path=inj_path,
        )
    with pytest.raises(ValueError, match="blinding_violation"):
        verify_launch_binding(
            decision_path=dec_t1_path,
            expected_digest=dec_t1["decision_digest_sha256"],
            policy_path=POLICY_FILE,
            lane="tier1_review",
            funes_injection_path=inj_path,
        )

    # Digest mismatch, budget tampering, policy mismatch, forbidden/mismatched model, effort, engine
    with pytest.raises(ValueError, match="decision_digest_mismatch"):
        verify_launch_binding(decision_path=dec_path, expected_digest="a" * 64, policy_path=POLICY_FILE)

    tampered_budget = copy.deepcopy(dec)
    tampered_budget["execution_budget"]["time_budget_seconds"] = 900
    tampered_path = _write_json(tmp_path / "tampered-budget.json", tampered_budget)
    with pytest.raises(ValueError, match="tampered_decision_digest"):
        verify_launch_binding(decision_path=tampered_path, expected_digest=digest, policy_path=POLICY_FILE)

    other_policy = tmp_path / "other-policy.yaml"
    other_policy.write_text("version: altered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="policy_digest_mismatch"):
        verify_launch_binding(decision_path=dec_path, expected_digest=digest, policy_path=other_policy)

    with pytest.raises(ValueError, match="forbidden_model_override"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            explicit_model="gpt-6.2-astra",
        )
    with pytest.raises(ValueError, match="model_override_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            explicit_model="gpt-6.3-astra",
        )
    with pytest.raises(ValueError, match="effort_override_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            explicit_effort="low",
        )
    with pytest.raises(ValueError, match="provider_engine_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            dispatch_engine="codex",
        )


PARITY_SHA = "99dec50712e078379689825d82f0d86f70884c4fe285e09dac57d0f38be506a8"


def _private_request(data_class="private_non_repo"):
    req = json.loads(SAMPLE_REQUEST.read_text())
    req["policy_digest_sha256"] = PARITY_SHA
    req["explicit_required_model_id"] = "gemini-4-neon"
    req["shadow_mode"] = "off"
    req["confinement"]["data_classification"] = data_class
    scan = _make_scan_receipt()
    for context in (req["confinement"], req["shadow_confinement"]):
        context.update(prompt_sha256=scan["prompt_sha256"], files_sha256=scan["files_sha256"])
    return req


@pytest.mark.parametrize("data_class", ["private_non_repo", "private_repo_unscanned", "private_repo_scanned"])
def test_v18_native_private_parity_and_isolation(data_class):
    req = _private_request(data_class)
    for model, surface in (("gemini-4-neon", "native_t3_antigravity_neon"),
                           ("gpt-6.3-astra", "native_t3_codex"),
                           ("claude-opus-5-5", "native_t3_claude")):
        req["explicit_required_model_id"] = model
        cand = next(c for c in req["candidates"] if c["model_id"] == model)
        cand["execution_surface"] = surface
        assert route_request(req)["selected_model_id"] == model
        for override in (dict(credential_access_allowed=True), dict(unrelated_files_allowed=True),
                         dict(isolated_scanned_copy=False), dict(mode="direct_workspace")):
            unsafe = copy.deepcopy(req)
            unsafe["confinement"]["copy_confinement"].update(override)
            assert route_request(unsafe)["decision_status"] == "hold"
        review = copy.deepcopy(req)
        review.update(role="tier1_reviewer", verified_producer_lab=cand["lab"])
        review["confinement"]["copy_confinement"]["mode"] = "read_only"
        assert route_request(review)["decision_status"] == "hold"


def test_stale_v17_cannot_activate_native_t3_parity():
    req = _private_request()
    assert route_request(req)["selected_model_id"] == "gemini-4-neon"
    req["policy_digest_sha256"] = "e80848efe387606274aff652b33058a1dfefe300ac54126346422b7e3b7a0d44"
    decision = route_request(req)
    assert decision["decision_status"] == "hold"
    assert decision["selected_model_id"] is None
    assert "launch_confinement" not in decision


@pytest.mark.parametrize("client", ["bb", "clavain_cli", "skaffen", "t3"])
def test_v18_legacy_executor_still_needs_scan(client):
    req = _private_request("private_repo_scanned")
    req["client"] = client
    neon = next(c for c in req["candidates"] if c["model_id"] == "gemini-4-neon")
    if client != "t3":
        assert route_request(req)["decision_status"] == "hold"
    neon["execution_surface"] = "scanned_neon_executor"
    assert route_request(req)["decision_status"] == "hold"
    req["confinement"]["input_scan_receipt"] = _make_scan_receipt()
    assert route_request(req)["selected_model_id"] == "gemini-4-neon"
    req["confinement"]["data_classification"] = "private_non_repo"
    assert route_request(req)["decision_status"] == "hold"


@pytest.mark.parametrize("client", ["t3", "bb"])
@pytest.mark.parametrize("context", ["confinement", "shadow_confinement"])
@pytest.mark.parametrize("failure", [dict(outcome="fail"), dict(outcome="error"),
                                     dict(partial=True), dict(prompt_sha="0" * 64)])
def test_scan_refusal_holds_entire_request_without_substitution(client, context, failure):
    req = _private_request()
    req.update(client=client, explicit_required_model_id=None, shadow_mode="auto")
    req[context]["input_scan_receipt"] = _make_scan_receipt(**failure)
    decision = route_request(req)
    assert decision["hold_reason"] == "scanner_stop"
    assert decision["selected_model_id"] is decision["shadow_model_id"] is decision["pre_review"] is None
    assert not decision["ranked_candidates"]


@pytest.fixture
def parity_policy(tmp_path, monkeypatch):
    # Stand in for the external ratified file without vendoring it or replacing the shipped pin.
    policy = tmp_path / "fixture.yaml"
    policy.write_text('schema_version: "1.8"\n')
    req = _private_request()
    req.pop("policy_digest_sha256")
    assert route_request_with_policy_file(req, policy)["decision_status"] == "hold"
    monkeypatch.setattr("elench.engine.PARITY_POLICY_SHA256", sha256_regular_policy_file(policy))
    return policy


def test_bb_launch_requires_scanned_executor_and_bound_receipt(tmp_path, parity_policy):
    req = _private_request("private_repo_scanned")
    req.pop("policy_digest_sha256")
    req["client"] = "bb"
    neon = next(c for c in req["candidates"] if c["model_id"] == "gemini-4-neon")
    neon["execution_surface"] = "scanned_neon_executor"
    context = req["confinement"]
    context["input_scan_receipt"] = _make_scan_receipt()
    decision = route_request_with_policy_file(req, parity_policy)

    def verify(**extra):
        return verify_launch_binding(
            decision_path=_write_json(tmp_path / "decision.json", decision),
            expected_digest=decision["decision_digest_sha256"], policy_path=parity_policy,
            expected_prompt_sha256=context["prompt_sha256"], **extra)

    with pytest.raises(ScannerStopError, match="missing_neon_scan_receipt"):
        verify()
    with pytest.raises(ScannerStopError, match="confinement_class_mismatch"):
        verify(confinement_class="public_repo")
    receipt = _write_json(tmp_path / "pass.json", context["input_scan_receipt"])
    assert verify(neon_scan_receipt_path=receipt)["bound_execution_surface"] == "scanned_neon_executor"
    decision["selected_execution_surface"] = "native_t3_antigravity_neon"
    decision["launch_confinement"]["primary"]["execution_surface"] = "native_t3_antigravity_neon"
    decision["decision_digest_sha256"] = compute_decision_digest(decision)
    with pytest.raises(ScannerStopError, match="legacy_scanned_executor_required"):
        verify(neon_scan_receipt_path=receipt)


@pytest.mark.parametrize("lane", ["primary", "shadow", "tier1_review"])
def test_parity_launch_is_bound_to_client_surface_and_optional_scan(tmp_path, parity_policy, lane):
    policy = parity_policy
    req = _private_request()
    req.pop("policy_digest_sha256")
    context = req["confinement"]
    if lane == "shadow":
        req.update(explicit_required_model_id="claude-opus-5-5", shadow_mode="auto")
        context = req["shadow_confinement"]
        context["data_classification"] = "private_non_repo"
    elif lane == "tier1_review":
        req.update(role="tier1_reviewer", verified_producer_lab="openai")
        context["copy_confinement"]["mode"] = "read_only"

    def verify(decision, **extra):
        return verify_launch_binding(
            decision_path=_write_json(tmp_path / "decision.json", decision),
            expected_digest=decision["decision_digest_sha256"], policy_path=policy,
            lane=lane, confinement_class="private_non_repo", **extra)

    decision = route_request_with_policy_file(req, policy)
    binding = verify(decision)
    assert binding["bound_execution_surface"] == "native_t3_antigravity_neon"
    assert binding["neon_scan_receipt_sha256"] is None
    bad = _write_json(tmp_path / "bad.json", _make_scan_receipt(outcome="fail"))
    with pytest.raises(ScannerStopError, match="scan_not_clean_pass"):
        verify(decision, neon_scan_receipt_path=bad)
    decision["launch_confinement"]["client"] = "bb"
    with pytest.raises(ValueError, match="tampered_decision_digest"):
        verify(decision)

    context["input_scan_receipt"] = _make_scan_receipt()
    decision = route_request_with_policy_file(req, policy)
    with pytest.raises(ScannerStopError, match="scanner_stop"):
        verify(decision)
    receipt = _write_json(tmp_path / "pass.json", context["input_scan_receipt"])
    binding = verify(decision, neon_scan_receipt_path=receipt, expected_prompt_sha256=context["prompt_sha256"])
    assert binding["neon_scan_receipt_sha256"]
    assert "scanner_version" not in json.dumps(decision)


def test_neon_scanner_stop_exit_3_and_valid_scan_receipt(tmp_path: Path):
    dec = _make_verified_decision(select_model="claude-opus-5-5", shadow_model="gemini-4-neon")
    dec_path = _write_json(tmp_path / "decision.json", dec)
    digest = dec["decision_digest_sha256"]

    # Omitting confinement_class on a Neon launch fails closed with scanner_stop
    with pytest.raises(ScannerStopError, match="missing_neon_confinement_class"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
        )

    # private_non_repo and private_repo_unscanned trigger scanner_stop (exit 3)
    for bad_conf in ("private_non_repo", "private_repo_unscanned"):
        with pytest.raises(ScannerStopError, match="scanner_stop"):
            verify_launch_binding(
                decision_path=dec_path,
                expected_digest=digest,
                policy_path=POLICY_FILE,
                lane="shadow",
                confinement_class=bad_conf,
            )
        proc = _run_elench(
            "launch",
            "verify",
            "--decision",
            str(dec_path),
            "--digest",
            digest,
            "--policy",
            str(POLICY_FILE),
            "--lane",
            "shadow",
            "--confinement",
            bad_conf,
        )
        assert proc.returncode == 3, proc.stderr
        assert "scanner_stop" in proc.stderr

    # private_repo_scanned without scan receipt triggers scanner_stop
    with pytest.raises(ScannerStopError, match="missing_neon_scan_receipt"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
        )

    # Partial or failed scan receipt triggers scanner_stop
    bad_rcpt = _write_json(tmp_path / "scan-partial.json", _make_scan_receipt(partial=True))
    with pytest.raises(ScannerStopError, match="scanner_stop"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
            neon_scan_receipt_path=bad_rcpt,
        )
    fail_rcpt = _write_json(tmp_path / "scan-fail.json", _make_scan_receipt(outcome="fail"))
    with pytest.raises(ScannerStopError, match="scan_not_clean_pass"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
            neon_scan_receipt_path=fail_rcpt,
        )

    # Unrecognized scanner name and missing prompt_sha256 both trigger scanner_stop
    bad_scanner_rcpt = _write_json(
        tmp_path / "scan-wrong-scanner.json",
        _make_scan_receipt(scanner="other_untrusted_scanner"),
    )
    with pytest.raises(ScannerStopError, match="scanner_stop"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
            neon_scan_receipt_path=bad_scanner_rcpt,
            expected_prompt_sha256=hashlib.sha256(b"bounded task prompt").hexdigest(),
        )

    # Clean matching scan receipt requires expected_prompt_sha256 and succeeds when matched
    prompt_sha = hashlib.sha256(b"bounded task prompt").hexdigest()
    files_sha = hashlib.sha256(b"task-scoped files").hexdigest()
    good_rcpt = _write_json(
        tmp_path / "scan-pass.json",
        _make_scan_receipt(prompt_sha=prompt_sha, files_sha=files_sha),
    )
    with pytest.raises(ScannerStopError, match="missing_prompt_sha256_for_scan_receipt"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
            neon_scan_receipt_path=good_rcpt,
        )
    bound = verify_launch_binding(
        decision_path=dec_path,
        expected_digest=digest,
        policy_path=POLICY_FILE,
        lane="shadow",
        confinement_class="private_repo_scanned",
        neon_scan_receipt_path=good_rcpt,
        expected_prompt_sha256=prompt_sha,
        expected_files_sha256=files_sha,
    )
    assert bound["neon_scan_receipt_sha256"] is not None

    # Non-Neon launch that passes a scan receipt still verifies it fail-closed
    with pytest.raises(ScannerStopError, match="prompt_sha256_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            neon_scan_receipt_path=good_rcpt,
            expected_prompt_sha256="1" * 64,
        )

    # Conflicting prompt_file_path and expected_prompt_sha256 triggers scanner_stop (R4-3):
    # pf_conflict matches good_rcpt so only the file-vs-supplied-hash check can reject it.
    pf_conflict = tmp_path / "conflict-prompt.md"
    pf_conflict.write_bytes(b"bounded task prompt")
    with pytest.raises(ScannerStopError, match="prompt_sha256_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="primary",
            neon_scan_receipt_path=good_rcpt,
            prompt_file_path=pf_conflict,
            expected_prompt_sha256="0" * 64,
        )

    # Prompt or files SHA mismatch after scan triggers scanner_stop
    with pytest.raises(ScannerStopError, match="prompt_sha256_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
            neon_scan_receipt_path=good_rcpt,
            expected_prompt_sha256="f" * 64,
        )
    with pytest.raises(ScannerStopError, match="files_sha256_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="shadow",
            confinement_class="private_repo_scanned",
            neon_scan_receipt_path=good_rcpt,
            expected_prompt_sha256=prompt_sha,
            expected_files_sha256="e" * 64,
        )


def test_emit_launch_receipt_atomic_honest_matching_mode_and_symlink_guards(tmp_path: Path):
    dec = _make_verified_decision(select_model="claude-opus-5-5", shadow_model="gemini-4-neon")
    dec_path = _write_json(tmp_path / "decision.json", dec)
    binding = verify_launch_binding(
        decision_path=dec_path,
        expected_digest=dec["decision_digest_sha256"],
        policy_path=POLICY_FILE,
        lane="primary",
    )

    log_file = tmp_path / "state" / "elench-launches.jsonl"
    rec1 = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=12.5,
        observed_model_id="claude-opus-5-5",
        observed_effort="high",
        observed_tokens=1500,
        head_sha="a" * 40,
        repo_id=1151593132,
        pr_number=318,
        review_round=1,
        recorded_utc="2026-12-20T01:20:00Z",
    )
    assert rec1["binding_match"] is True
    assert rec1["budget_enforcement"] == "advisory"
    assert rec1["budget_exceeded"] is False
    assert rec1["relaxes_tier1_review"] is False
    assert stat.S_IMODE(log_file.stat().st_mode) == 0o600

    # Unobserved model records binding_match=None (distinct from mismatch=False)
    rec_unobs = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=9999.0,
        observed_model_id="unknown",
        observed_effort="unknown",
        observed_tokens=99999,
        recorded_utc="2026-12-20T01:21:00Z",
    )
    assert rec_unobs["binding_match"] is None
    assert rec_unobs["budget_exceeded"] is True

    # Observed matching model with mismatched effort records binding_match=False
    rec_effort_mismatch = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=5.0,
        observed_model_id="claude-opus-5-5",
        observed_effort="low",
        recorded_utc="2026-12-20T01:22:00Z",
    )
    assert rec_effort_mismatch["binding_match"] is False

    # Observed mismatched model with matching effort records binding_match=False;
    # unknown model with mismatched effort records False; matching model with unknown effort records None
    rec_model_mismatch = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=5.0,
        observed_model_id="gpt-6.3-astra",
        observed_effort="high",
        recorded_utc="2026-12-20T01:22:10Z",
    )
    assert rec_model_mismatch["binding_match"] is False
    rec_unknown_model_bad_effort = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=5.0,
        observed_model_id="unknown",
        observed_effort="low",
        recorded_utc="2026-12-20T01:22:20Z",
    )
    assert rec_unknown_model_bad_effort["binding_match"] is False
    rec_partial_obs = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=5.0,
        observed_model_id="claude-opus-5-5",
        observed_effort="unknown",
        recorded_utc="2026-12-20T01:22:30Z",
    )
    assert rec_partial_obs["binding_match"] is None
    assert len(log_file.read_text(encoding="utf-8").splitlines()) == 6

    # Existing 0644 log and 0644 lock are tightened to 0600 on append, and exclusive flock is held
    loose_log = tmp_path / "state" / "loose.jsonl"
    loose_lock = Path(f"{loose_log}.lock")
    loose_log.write_text("", encoding="utf-8")
    loose_lock.write_text("", encoding="utf-8")
    os.chmod(loose_log, 0o644)
    os.chmod(loose_lock, 0o644)
    flock_ops: list[int] = []
    real_flock = fcntl.flock

    def _recording_flock(fd: int, op: int) -> None:
        flock_ops.append(op)
        real_flock(fd, op)

    orig_flock = fcntl.flock
    fcntl.flock = _recording_flock
    try:
        emit_launch_receipt(binding=binding, log_path=loose_log, exit_code=0, elapsed_s=1.0)
    finally:
        fcntl.flock = orig_flock
    assert stat.S_IMODE(loose_log.stat().st_mode) == 0o600
    assert stat.S_IMODE(loose_lock.stat().st_mode) == 0o600
    assert fcntl.LOCK_EX in flock_ops and fcntl.LOCK_UN in flock_ops

    # Symlinked lock file fails closed with ReceiptWriteError
    real_lock_target = tmp_path / "outside.lock"
    real_lock_target.write_text("", encoding="utf-8")
    sym_lock_log = tmp_path / "state" / "symlock.jsonl"
    Path(f"{sym_lock_log}.lock").symlink_to(real_lock_target)
    with pytest.raises(ReceiptWriteError, match="cannot_open_launch_lock"):
        emit_launch_receipt(binding=binding, log_path=sym_lock_log, exit_code=0, elapsed_s=1.0)

    # Receipt blinding guard rejects funes_injection_digest on non-shadow lane
    bad_binding = copy.deepcopy(binding)
    bad_binding["funes_injection_digest_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="blinding_violation"):
        emit_launch_receipt(binding=bad_binding, log_path=log_file, exit_code=0, elapsed_s=1.0)

    # Symlink file target, symlink parent dir, and symlink ancestor dir fail closed (exit 4)
    real_outside = tmp_path / "outside.jsonl"
    real_outside.write_text("", encoding="utf-8")
    sym_log = tmp_path / "state" / "sym.jsonl"
    sym_log.symlink_to(real_outside)
    with pytest.raises(ReceiptWriteError, match="cannot_open_launch_log"):
        emit_launch_receipt(binding=binding, log_path=sym_log, exit_code=0, elapsed_s=1.0)
    proc_sym = _run_elench(
        "launch",
        "receipt",
        "--binding-json",
        json.dumps(binding),
        "--log",
        str(sym_log),
        "--exit-code",
        "0",
        "--elapsed-s",
        "1.0",
    )
    assert proc_sym.returncode == 4

    real_dir = tmp_path / "real-dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym-dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ReceiptWriteError, match="launch_log_dir_not_real_directory"):
        emit_launch_receipt(binding=binding, log_path=sym_dir / "launches.jsonl", exit_code=0, elapsed_s=1.0)
    with pytest.raises(ReceiptWriteError, match="launch_log_dir_not_real_directory"):
        emit_launch_receipt(
            binding=binding,
            log_path=sym_dir / "nested" / "launches.jsonl",
            exit_code=0,
            elapsed_s=1.0,
        )

    # Torn tail (missing trailing newline) fails closed
    torn = tmp_path / "state" / "torn.jsonl"
    torn.write_bytes(b'{"partial":true}')
    with pytest.raises(ReceiptWriteError, match="torn_tail_in_launch_log"):
        emit_launch_receipt(binding=binding, log_path=torn, exit_code=0, elapsed_s=1.0)


# ---------------------------------------------------------------------------
# 3. End-to-End scripts/dispatch.sh Integration & Security Tests
# ---------------------------------------------------------------------------


def test_dispatch_sh_elench_dry_run_passthrough_guards_live_receipt_and_leak_scan(tmp_path: Path):
    dec = _make_verified_decision(select_model="claude-opus-5-5", shadow_model="gemini-4-neon")
    dec_path = _write_json(tmp_path / "decision.json", dec)
    digest = dec["decision_digest_sha256"]

    dec_codex = _make_verified_decision(select_model="gpt-6.3-astra", shadow_mode="off")
    dec_codex_path = _write_json(tmp_path / "decision-codex.json", dec_codex)
    digest_codex = dec_codex["decision_digest_sha256"]

    inj_path = _make_funes_injection(tmp_path)
    workdir = tmp_path / "work"
    workdir.mkdir()

    # 1. Dry-run binds model, effort, and engine cleanly for both claude and codex
    dry = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-C",
            str(workdir),
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "Audit module invariants",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert "Elench bound:" in dry.stderr
    assert "model=claude-opus-5-5" in dry.stderr
    assert "effort=high" in dry.stderr
    assert "relaxes_tier1_review=false" in dry.stderr
    assert "claude" in dry.stdout

    dry_codex = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-s",
            "read-only",
            "-C",
            str(workdir),
            "--elench-decision",
            str(dec_codex_path),
            "--elench-digest",
            digest_codex,
            "--elench-policy",
            str(POLICY_FILE),
            "--json",
            "Audit codex invariants",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_codex.returncode == 0, dry_codex.stderr
    assert "model_reasoning_effort=high" in dry_codex.stdout

    # 2. Codex config/profile/provider/feature/attached/equals passthrough overrides are blocked fail-closed
    for bad_extra in (
        ["-c", "model_reasoning_effort=low"],
        ["-c", "model_provider=ollama"],
        ["-cmodel_reasoning_effort=low"],
        ["--config", "model_reasoning_effort=low"],
        ["--config=model_reasoning_effort=low"],
        ["-p", "alt-profile"],
        ["-palt-profile"],
        ["--profile", "alt-profile"],
        ["--profile=alt-profile"],
        ["--model=gpt-6.3-astra"],
        ["--oss"],
        ["--local-provider", "ollama"],
        ["--enable", "experimental"],
        ["--disable", "guard"],
        ["-m" + "other-model"],
        ["--color", "always", "--oss"],
        ["--color", "always", "-c", "model_reasoning_effort=low"],
    ):
        res_extra = subprocess.run(
            [
                "bash",
                str(DISPATCH_SCRIPT),
                "--dry-run",
                "-s",
                "read-only",
                "-C",
                str(workdir),
                "--elench-decision",
                str(dec_codex_path),
                "--elench-digest",
                digest_codex,
                "--elench-policy",
                str(POLICY_FILE),
                *bad_extra,
                "Audit codex invariants",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_extra.returncode == 2, f"expected exit 2 for {bad_extra}, got {res_extra.returncode}"
        assert "elench_passthrough_forbidden" in res_extra.stderr

    # Option-like prompt starting with '-' is refused under a bound decision (R2-5)
    res_opt_prompt = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-s",
            "read-only",
            "-C",
            str(workdir),
            "--elench-decision",
            str(dec_codex_path),
            "--elench-digest",
            digest_codex,
            "--elench-policy",
            str(POLICY_FILE),
            "--",
            "-cmodel_reasoning_effort=low",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_opt_prompt.returncode == 2
    assert "elench_option_like_prompt_forbidden" in res_opt_prompt.stderr

    # Misplaced Elench / neon-scan-receipt flags after prompt, after '--', as any option value, or '=' form fail closed
    for misplaced_args in (
        ["--dry-run", "do the task", "--elench-decision", str(dec_path), "--elench-digest", digest],
        ["--dry-run", "do the task", "--neon-scan-receipt", str(tmp_path / "r.json")],
        ["--dry-run", "--name", "--elench-decision", "hi"],
        ["--dry-run", "--name", "--neon-scan-receipt", "hi"],
        ["--dry-run", "-s", "--elench-decision=" + str(dec_path), "--fallback-reason", "--elench-digest=" + digest, "hi"],
        ["--dry-run", "--validator-relationship", "--elench-decision=" + str(dec_path), "--capacity-substitute", "--elench-digest=" + digest, "hi"],
        ["--dry-run", "--producer-identity", "--elench-lane=tier1_review", "hi"],
        ["--dry-run", "--policy=--elench-decision=" + str(dec_path), "hi"],
        ["--dry-run", "--", "--elench-decision", str(dec_path), "--elench-digest", digest],
    ):
        res_mis = subprocess.run(
            ["bash", str(DISPATCH_SCRIPT), *misplaced_args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_mis.returncode == 2, f"{misplaced_args}: rc={res_mis.returncode} stderr={res_mis.stderr}"
        assert "elench_misplaced_flag" in res_mis.stderr

    # --via zaka and --via bb are refused fail-closed under an Elench binding (R3-3)
    for bad_via in ("zaka", "bb"):
        res_via = subprocess.run(
            [
                "bash",
                str(DISPATCH_SCRIPT),
                "--dry-run",
                "--via",
                bad_via,
                "--elench-decision",
                str(dec_path),
                "--elench-digest",
                digest,
                "Audit module invariants",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_via.returncode == 2, f"via={bad_via}: rc={res_via.returncode} stderr={res_via.stderr}"
        assert "elench_via_unsupported" in res_via.stderr

    # Direct Neon shadow dispatch without a native dispatch.sh CLI engine exits 2 (--require-dispatch-engine)
    res_neon_engine = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-lane",
            "shadow",
            "--elench-confinement",
            "public_repo",
            "Audit module invariants",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_neon_engine.returncode == 2
    assert "unsupported_dispatch_provider:google_neon" in res_neon_engine.stderr

    # 3. Fail-closed CLI rejections: missing/empty decision, companion without decision,
    #    explicit effort/engine/role/model mismatch, blinding violation, scanner_stop + prompt binding
    for args, expected_rc, expected_err in (
        (["--dry-run", "--elench-decision", str(dec_path), "hi"], 2, "--elench-digest"),
        (["--dry-run", "--elench-decision=", "hi"], 2, "non-empty"),
        (["--dry-run", "--elench-digest", digest, "hi"], 2, "require --elench-decision"),
        (
            ["--dry-run", "--elench-decision", str(dec_path), "--elench-digest", digest, "--model", "gpt-6.2-astra", "hi"],
            2,
            "forbidden_model_override",
        ),
        (
            ["--dry-run", "--elench-decision", str(dec_path), "--elench-digest", digest, "--reasoning-effort", "low", "hi"],
            2,
            "effort_override_mismatch",
        ),
        (
            ["--dry-run", "--elench-decision", str(dec_path), "--elench-digest", digest, "--to", "codex", "hi"],
            2,
            "provider_engine_mismatch",
        ),
        (
            ["--dry-run", "--role", "cross-lab-review", "-o", str(tmp_path / "r.md"), "--elench-decision", str(dec_path), "--elench-digest", digest, "--elench-lane", "shadow", "hi"],
            2,
            "blinding_violation",
        ),
        (
            ["--dry-run", "--role", "cross-lab-review", "-o", str(tmp_path / "r.md"), "--elench-decision", str(dec_path), "--elench-digest", digest, "hi"],
            2,
            "role_mismatch",
        ),
        (
            ["--dry-run", "--elench-decision", str(dec_path), "--elench-digest", digest, "--elench-shadow-funes", str(inj_path), "hi"],
            2,
            "blinding_violation",
        ),
        (
            ["--dry-run", "--elench-decision", str(dec_path), "--elench-digest", digest, "--elench-lane", "shadow", "--elench-confinement", "private_repo_unscanned", "hi"],
            3,
            "scanner_stop",
        ),
    ):
        res = subprocess.run(
            ["bash", str(DISPATCH_SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == expected_rc, f"{args}: rc={res.returncode} stderr={res.stderr}"
        assert expected_err in res.stderr, f"{args}: stderr={res.stderr}"

    # Scan receipt forwarded by dispatch.sh is bound to positional prompt, regular --prompt-file,
    # --elench-files-sha256, rejects symlink --prompt-file, and rejects --template unscanned additions (R2-2)
    mismatched_scan = _write_json(tmp_path / "scan-wrong-prompt.json", _make_scan_receipt())
    res_scan = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-lane",
            "shadow",
            "--elench-confinement",
            "private_repo_scanned",
            "--neon-scan-receipt",
            str(mismatched_scan),
            "different prompt bytes than scanned",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_scan.returncode == 3
    assert "prompt_sha256_mismatch" in res_scan.stderr

    pfile = tmp_path / "scanned-prompt.md"
    pfile.write_text("GOAL: verify prompt file hashing\n", encoding="utf-8")
    pfile_sha = hashlib.sha256(pfile.read_bytes()).hexdigest()
    files_sha_good = hashlib.sha256(b"task-scoped files").hexdigest()
    pfile_scan = _write_json(
        tmp_path / "scan-pfile.json",
        _make_scan_receipt(prompt_sha=pfile_sha, files_sha=files_sha_good),
    )

    # Misplaced --neon-scan-receipt=<file> (= form) as another flag's value fails closed with exit 2 (R4-3)
    res_neon_eq_swallowed = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-C",
            str(workdir),
            "--name",
            f"--neon-scan-receipt={pfile_scan}",
            "Audit module invariants",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_neon_eq_swallowed.returncode == 2
    assert "elench_misplaced_flag" in res_neon_eq_swallowed.stderr

    # --producer-identity=VALUE (= form) is parsed directly by dispatch.sh (parity with task-delivery.py, R4-N1)
    res_prod_eq = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-C",
            str(workdir),
            "--producer-identity=openai",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "Audit module invariants",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_prod_eq.returncode == 0, res_prod_eq.stderr

    # Duplicate Elench flags (space or = form) fail closed with exit 2 in dispatch.sh (parity with task-delivery.py, R4-N1)
    for dup_args in (
        ["--elench-decision", str(dec_path), f"--elench-decision={dec_path}", "--elench-digest", digest],
        ["--elench-decision", str(dec_path), "--elench-digest", digest, "--elench-digest", digest],
        ["--elench-decision", str(dec_path), "--elench-digest", digest, f"--neon-scan-receipt={pfile_scan}", "--neon-scan-receipt", str(pfile_scan)],
    ):
        res_dup = subprocess.run(
            ["bash", str(DISPATCH_SCRIPT), "--dry-run", "-C", str(workdir), *dup_args, "Audit"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_dup.returncode == 2, f"{dup_args}: rc={res_dup.returncode} stderr={res_dup.stderr}"
        assert "elench_duplicate_flag" in res_dup.stderr

    # Newline-terminated regular --prompt-file with matching receipt succeeds through final prompt check (R3-5)
    res_pfile_ok = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-C",
            str(workdir),
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "--prompt-file",
            str(pfile),
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_pfile_ok.returncode == 0, res_pfile_ok.stderr
    assert "Elench bound:" in res_pfile_ok.stderr

    # Regular --prompt-file mismatching receipt exits 3
    res_pfile_bad = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--prompt-file",
            str(pfile),
            "--neon-scan-receipt",
            str(mismatched_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_pfile_bad.returncode == 3
    assert "prompt_sha256_mismatch" in res_pfile_bad.stderr

    # Mismatched --elench-files-sha256 forwarded to launch.py exits 3
    res_files_bad = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--prompt-file",
            str(pfile),
            "--elench-files-sha256",
            "0" * 64,
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_files_bad.returncode == 3
    assert "files_sha256_mismatch" in res_files_bad.stderr

    # Symlink --prompt-file AND prompt file under a symlinked parent dir both exit 3 even when bytes match receipt
    sym_pfile = tmp_path / "sym-prompt.md"
    sym_pfile.symlink_to(pfile)
    res_sym_pfile = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--prompt-file",
            str(sym_pfile),
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_sym_pfile.returncode == 3
    assert "unsafe_prompt_file" in res_sym_pfile.stderr

    real_pdir = tmp_path / "real-pdir"
    real_pdir.mkdir()
    nested_pfile = real_pdir / "prompt.md"
    nested_pfile.write_bytes(pfile.read_bytes())
    sym_pdir = tmp_path / "sym-pdir"
    sym_pdir.symlink_to(real_pdir)
    res_sym_pdir = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--prompt-file",
            str(sym_pdir / "prompt.md"),
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_sym_pdir.returncode == 3
    assert "unsafe_prompt_file" in res_sym_pdir.stderr

    # --template adding unscanned text fails final-assembled-prompt verification with exit 3
    tpl_file = tmp_path / "unscanned.tpl"
    tpl_file.write_text("UNSCANNED HEADER\n{{GOAL}}\n", encoding="utf-8")
    res_tpl_bad = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--prompt-file",
            str(pfile),
            "--template",
            str(tpl_file),
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_tpl_bad.returncode == 3
    assert "prompt_sha256_mismatch" in res_tpl_bad.stderr

    # --context-gateway required cannot be combined with --neon-scan-receipt (exit 3 scanner_stop)
    res_gw_req = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-C",
            str(workdir),
            "--context-gateway",
            "required",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--prompt-file",
            str(pfile),
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_gw_req.returncode == 3
    assert "scanner_stop" in res_gw_req.stderr

    # Governed --role-resolved launch injects the role contract into PROMPT, which
    # intentionally fails closed with scanner_stop exit 3 because the final bytes diverge
    # from the caller's scanned prompt (R3-5).
    routing_policy_path = POLICY_FILE.parent / "routing.yaml"
    routing_policy_sha = hashlib.sha256(routing_policy_path.read_bytes()).hexdigest()
    res_role_contract_bad = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "-C",
            str(workdir),
            "--role-resolved",
            "--role",
            "routine-execution",
            "--to",
            "claude",
            "--model",
            "claude-opus-5-5",
            "--reasoning-effort",
            "high",
            "--resolved-route-json",
            json.dumps({
                "policy_source": str(routing_policy_path),
                "policy_hash": routing_policy_sha,
            }),
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "--prompt-file",
            str(pfile),
            "--neon-scan-receipt",
            str(pfile_scan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_role_contract_bad.returncode == 3, res_role_contract_bad.stderr
    assert "prompt_sha256_mismatch" in res_role_contract_bad.stderr

    # 4. Live fake-CLI execution writes verified 0600 JSONL receipt with unobserved binding_match=None
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    fake_claude = fake_bin / "claude"
    fake_claude.write_text("#!/bin/sh\necho 'ok'\n", encoding="utf-8")
    fake_claude.chmod(0o755)

    out_file = tmp_path / "out.md"
    launch_log = tmp_path / "elench-state" / "elench-launches.jsonl"
    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["CLAVAIN_ELENCH_LAUNCH_LOG"] = str(launch_log)
    env["CLAVAIN_CONTEXT_GATEWAY_MODE"] = "off"
    env.pop("ANTHROPIC_AUTH_TOKEN", None)

    run_ok = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "-C",
            str(workdir),
            "-o",
            str(out_file),
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "Audit module invariants",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_ok.returncode == 0, run_ok.stderr
    assert launch_log.is_file()
    entries = [json.loads(line) for line in launch_log.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["decision_digest_sha256"] == digest
    assert entries[0]["bound_model_id"] == "claude-opus-5-5"
    assert entries[0]["binding_match"] is None
    assert entries[0]["relaxes_tier1_review"] is False
    assert entries[0]["exit_code"] == 0

    # 5. Token leak scan catches and redacts a bearer value present in CLAVAIN_ELENCH_LAUNCH_LOG
    canary_val = "-".join(("synthetic", "elench", "canary", "value", "0001"))
    leak_log = tmp_path / "leak-state" / "elench-launches.jsonl"
    leak_log.parent.mkdir(mode=0o700)
    leak_log.write_text(json.dumps({"note": canary_val}) + "\n", encoding="utf-8")
    os.chmod(leak_log, 0o600)
    env_leak = dict(env)
    env_leak["ANTHROPIC_AUTH_TOKEN"] = canary_val
    env_leak["CLAVAIN_ELENCH_LAUNCH_LOG"] = str(leak_log)
    run_leak = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out-leak.md"),
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "Audit module invariants",
        ],
        env=env_leak,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_leak.returncode != 0
    assert canary_val not in leak_log.read_text(encoding="utf-8")

    # 5b. Newly created launch log (absent during pre-receipt scan) carrying a bearer value
    #     is caught and redacted by the post-receipt launch-log scan
    dec_tok = copy.deepcopy(dec)
    dec_tok["work_key"] = f"work-{canary_val}"
    dec_tok["decision_digest_sha256"] = compute_decision_digest(dec_tok)
    dec_tok_path = _write_json(tmp_path / "decision-tok.json", dec_tok)
    fresh_leak_log = tmp_path / "fresh-leak-state" / "elench-launches.jsonl"
    assert not fresh_leak_log.exists()
    env_fresh_leak = dict(env)
    env_fresh_leak["ANTHROPIC_AUTH_TOKEN"] = canary_val
    env_fresh_leak["CLAVAIN_ELENCH_LAUNCH_LOG"] = str(fresh_leak_log)
    run_fresh_leak = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out-fresh-leak.md"),
            "--elench-decision",
            str(dec_tok_path),
            "--elench-digest",
            dec_tok["decision_digest_sha256"],
            "--elench-policy",
            str(POLICY_FILE),
            "Audit module invariants",
        ],
        env=env_fresh_leak,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_fresh_leak.returncode != 0
    assert fresh_leak_log.is_file()
    assert canary_val not in fresh_leak_log.read_text(encoding="utf-8")

    # 6. Symlinked CLAVAIN_ELENCH_LAUNCH_LOG pointing outside fails closed (exit 1 or 4)
    outside = tmp_path / "outside-target.jsonl"
    outside.write_text("", encoding="utf-8")
    sym_dir = tmp_path / "sym-state"
    sym_dir.mkdir()
    sym_log = sym_dir / "elench-launches.jsonl"
    sym_log.symlink_to(outside)

    env_sym = dict(env)
    env_sym["CLAVAIN_ELENCH_LAUNCH_LOG"] = str(sym_log)
    run_sym = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out2.md"),
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-policy",
            str(POLICY_FILE),
            "Audit module invariants",
        ],
        env=env_sym,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_sym.returncode in (1, 4)
    assert outside.read_text(encoding="utf-8") == ""


def test_dispatch_sh_role_reexec_preserves_elench_scan_and_blinding(tmp_path: Path):
    """End-to-end --role re-exec preserves Elench binding, scan receipt, and blinding even with crafted values (R4-1)."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    routing_policy_path = POLICY_FILE.parent / "routing.yaml"
    routing_policy_sha = hashlib.sha256(routing_policy_path.read_bytes()).hexdigest()

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    claude_calls_log = tmp_path / "claude-calls.log"
    claude_stdin_log = tmp_path / "claude-stdin.log"
    parent_env_log = tmp_path / "parent-env.log"
    claude_env_log = tmp_path / "claude-env.log"

    # Transparent env wrapper recording CLAVAIN_ELENCH_PARENT_* handed to --role-resolved children
    fake_env = fake_bin / "env"
    fake_env.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "log = os.environ.get('STUB_PARENT_ENV_LOG')\n"
        "if log:\n"
        "    hits = [a for a in sys.argv[1:] if a.startswith('CLAVAIN_ELENCH_PARENT_')]\n"
        "    if hits:\n"
        "        with open(log, 'a', encoding='utf-8') as f:\n"
        "            f.write(' '.join(hits) + '\\n')\n"
        "os.execv('/usr/bin/env', ['/usr/bin/env', *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    fake_env.chmod(0o755)

    # Stub ic answering capabilities, version, and route dispatch
    fake_ic = fake_bin / "ic"
    fake_ic.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "if 'capabilities' in args:\n"
        "    print(json.dumps({'capabilities': ['dispatch_models', 'producer_lab_exclusion']}))\n"
        "    sys.exit(0)\n"
        "if 'version' in args:\n"
        "    print('ic-stub 1.0.0')\n"
        "    sys.exit(0)\n"
        "if 'record' in args:\n"
        "    print(json.dumps({'id': 1}))\n"
        "    sys.exit(0)\n"
        "if 'dispatch' in args:\n"
        "    model = os.environ['STUB_IC_MODEL']\n"
        "    role = 'routine-execution'\n"
        "    for a in args:\n"
        "        if a.startswith('--role='):\n"
        "            role = a.split('=', 1)[1]\n"
        "    print(json.dumps({\n"
        "        'requested_role': role,\n"
        "        'policy_source': os.environ['STUB_ROUTING_POLICY'],\n"
        "        'policy_hash': os.environ['STUB_ROUTING_HASH'],\n"
        "        'profile_ref': f'stub-{model}',\n"
        "        'profile': {\n"
        "            'backend': 'claude',\n"
        "            'model': model,\n"
        "            'reasoning_effort': 'high',\n"
        "        },\n"
        "        'fallback_chain': [],\n"
        "        'validator_relationship': 'cross-lab',\n"
        "    }))\n"
        "    sys.exit(0)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    fake_ic.chmod(0o755)

    # Stub claude recording invocation count and stdin bytes
    fake_claude = fake_bin / "claude"
    fake_claude.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "with open(os.environ['STUB_CLAUDE_CALLS'], 'a', encoding='utf-8') as f:\n"
        "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "with open(os.environ['STUB_CLAUDE_ENV'], 'a', encoding='utf-8') as f:\n"
        "    leaked = [k for k in os.environ if k.startswith('CLAVAIN_ELENCH_PARENT_')]\n"
        "    f.write(','.join(sorted(leaked)) + '\\n')\n"
        "data = sys.stdin.read()\n"
        "with open(os.environ['STUB_CLAUDE_STDIN'], 'a', encoding='utf-8') as f:\n"
        "    f.write(data + '\\n---EOF---\\n')\n"
        "print('stub ok')\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    dec_opus = _make_verified_decision(select_model="claude-opus-5-5", shadow_mode="off")
    dec_opus_path = _write_json(tmp_path / "decision-opus.json", dec_opus)
    digest_opus = dec_opus["decision_digest_sha256"]

    base_env = dict(os.environ)
    for key in list(base_env):
        if key.startswith(("ANTHROPIC_", "OPENAI_", "CODEX_", "CLAUDE_", "CLAVAIN_", "KIMI_")):
            base_env.pop(key, None)
    base_env["PATH"] = f"{fake_bin}:{base_env['PATH']}"
    base_env["CLAVAIN_POOL_HEADROOM"] = "0"
    base_env["CLAVAIN_CONTEXT_GATEWAY_MODE"] = "off"
    base_env["STUB_ROUTING_POLICY"] = str(routing_policy_path)
    base_env["STUB_ROUTING_HASH"] = routing_policy_sha
    base_env["STUB_CLAUDE_CALLS"] = str(claude_calls_log)
    base_env["STUB_CLAUDE_STDIN"] = str(claude_stdin_log)
    base_env["STUB_PARENT_ENV_LOG"] = str(parent_env_log)
    base_env["STUB_CLAUDE_ENV"] = str(claude_env_log)

    # Variant 1a (R4-1 binding mismatch): --name --producer-identity --elench-decision=D --phase --producer-identity --elench-digest=H
    # With ic resolving claude-sonnet-5-5 vs decision bound to claude-opus-5-5, child MUST fail closed with exit 2 and zero claude calls.
    env_mismatch = dict(base_env)
    env_mismatch["STUB_IC_MODEL"] = "claude-sonnet-5-5"
    res_mismatch = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--role",
            "routine-execution",
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out-mismatch.md"),
            "--name",
            "--producer-identity",
            f"--elench-decision={dec_opus_path}",
            "--phase",
            "--producer-identity",
            f"--elench-digest={digest_opus}",
            "--elench-policy",
            str(POLICY_FILE),
            "Bounded task",
        ],
        env=env_mismatch,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_mismatch.returncode == 2, f"rc={res_mismatch.returncode} stderr={res_mismatch.stderr}"
    assert "model_override_mismatch" in res_mismatch.stderr
    assert not claude_calls_log.exists()

    # Variant 1b (R4-1 binding match): Same crafted flags with matching ic route (claude-opus-5-5) binds and writes 1 launch receipt.
    launch_log = tmp_path / "role-state" / "elench-launches.jsonl"
    env_match = dict(base_env)
    env_match["STUB_IC_MODEL"] = "claude-opus-5-5"
    env_match["CLAVAIN_ELENCH_LAUNCH_LOG"] = str(launch_log)
    res_match = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--role",
            "routine-execution",
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out-match.md"),
            "--name",
            "--producer-identity",
            f"--elench-decision={dec_opus_path}",
            "--phase",
            "--producer-identity",
            f"--elench-digest={digest_opus}",
            "--elench-policy",
            str(POLICY_FILE),
            "Bounded task",
        ],
        env=env_match,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_match.returncode == 0, f"rc={res_match.returncode} stderr={res_match.stderr}"
    assert launch_log.is_file()
    entries = [json.loads(line) for line in launch_log.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["decision_digest_sha256"] == digest_opus
    assert entries[0]["bound_model_id"] == "claude-opus-5-5"
    # Verify parent handed CLAVAIN_ELENCH_PARENT_DIGEST to --role-resolved child AND child unset it before launching claude
    assert parent_env_log.is_file()
    assert f"CLAVAIN_ELENCH_PARENT_DIGEST={digest_opus}" in parent_env_log.read_text(encoding="utf-8")
    assert claude_env_log.read_text(encoding="utf-8").strip() == ""

    # Variant 2 (R4-1 scan stop): --name --producer-identity --neon-scan-receipt=R --json must NOT drop scan receipt;
    # governed role contract mutates prompt so child MUST fail closed with exit 3 and zero new claude calls.
    calls_before_scan = len(claude_calls_log.read_text(encoding="utf-8").splitlines())
    pfile = tmp_path / "role-scanned.md"
    pfile.write_text("Bounded scanned task\n", encoding="utf-8")
    pfile_scan = _write_json(
        tmp_path / "role-scan.json",
        _make_scan_receipt(prompt_sha=hashlib.sha256(pfile.read_bytes()).hexdigest()),
    )
    res_scan_drop = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--role",
            "routine-execution",
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out-scan.md"),
            "--name",
            "--producer-identity",
            f"--neon-scan-receipt={pfile_scan}",
            "--json",
            f"--elench-decision={dec_opus_path}",
            f"--elench-digest={digest_opus}",
            "--elench-policy",
            str(POLICY_FILE),
            "--prompt-file",
            str(pfile),
        ],
        env=env_match,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_scan_drop.returncode == 3, f"rc={res_scan_drop.returncode} stderr={res_scan_drop.stderr}"
    assert "prompt_sha256_mismatch" in res_scan_drop.stderr
    assert len(claude_calls_log.read_text(encoding="utf-8").splitlines()) == calls_before_scan

    # Variant 3 (R4-1 blinding without Elench): --name --producer-identity --json --phase --prompt-file pre-reveal/plan.md
    # must keep --prompt-file as --phase's value in the child so the pre-reveal file is NEVER opened or passed to engine stdin.
    pre_dir = tmp_path / "pre-reveal"
    pre_dir.mkdir()
    pre_file = pre_dir / "plan.md"
    pre_marker = "PREREVEAL_SENTINEL_9911"
    pre_file.write_text(pre_marker + "\n", encoding="utf-8")
    res_blind = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--role",
            "cross-lab-review",
            "--producer-identity",
            "openai",
            "-C",
            str(workdir),
            "-o",
            str(tmp_path / "out-blind.md"),
            "--name",
            "--producer-identity",
            "--json",
            "--phase",
            "--prompt-file",
            str(pre_file),
        ],
        env=env_match,
        capture_output=True,
        text=True,
        check=False,
    )
    # Regardless of rc, pre_file's contents must NEVER reach the engine
    if claude_stdin_log.exists():
        assert pre_marker not in claude_stdin_log.read_text(encoding="utf-8")

    # Layer B independent check: --role-resolved child fails closed if parent digest or scan receipt was dropped.
    env_parent_drop = dict(base_env)
    env_parent_drop["CLAVAIN_ELENCH_PARENT_DIGEST"] = digest_opus
    env_parent_drop["CLAVAIN_ELENCH_PARENT_LANE"] = "primary"
    res_parent_drop = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--role-resolved",
            "--role",
            "routine-execution",
            "--to",
            "claude",
            "--model",
            "claude-opus-5-5",
            "--reasoning-effort",
            "high",
            "-C",
            str(workdir),
            "Audit",
        ],
        env=env_parent_drop,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_parent_drop.returncode == 2
    assert "elench_parent_binding_dropped" in res_parent_drop.stderr

    env_parent_scan_drop = dict(env_parent_drop)
    env_parent_scan_drop["CLAVAIN_ELENCH_PARENT_SCAN_RECEIPT"] = str(pfile_scan)
    res_parent_scan_drop = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--role-resolved",
            "--role",
            "routine-execution",
            "--to",
            "claude",
            "--model",
            "claude-opus-5-5",
            "--reasoning-effort",
            "high",
            "-C",
            str(workdir),
            "--elench-decision",
            str(dec_opus_path),
            "--elench-digest",
            digest_opus,
            "--elench-policy",
            str(POLICY_FILE),
            "Audit",
        ],
        env=env_parent_scan_drop,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_parent_scan_drop.returncode == 3
    assert "elench_parent_scan_receipt_dropped" in res_parent_scan_drop.stderr


# ---------------------------------------------------------------------------
# 4. scripts/task-delivery.py Additive Envelope, Blinding & Smuggling Tests
# ---------------------------------------------------------------------------


def test_task_delivery_elench_envelope_join_keys_blinding_and_smuggling_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for key in list(os.environ):
        if key.startswith(("CODEX_", "OPENAI_", "ANTHROPIC_", "CLAUDE_", "CLAVAIN_", "KIMI_", "INTERSPECT_", "INTERFERE_")):
            monkeypatch.delenv(key, raising=False)
    td = _load_task_delivery()
    enr = dict(
        schema_version=1,
        cohort_id="c-launch",
        cohort_kind="internal-tooling",
        enrollment_id="e-launch",
        bead_id="b-launch",
        objective="Launch binding verification",
        enrolled_at="2026-12-20T01:00:00Z",
        manifest_sha256="a" * 64,
        role="main-integrator",
        model="claude-opus-5-5",
        parent_session_id="parent-l1",
        implementation_dispatched=False,
        evidence_kind="prospective_manual_enrollment",
        execution_status="enrolled",
        independent_acceptance="pending",
    )
    enr_dec = dict(
        id=1,
        rule_matched="measured-delivery-enrollment",
        context_json=json.dumps(enr),
        selected_model="claude-opus-5-5",
        agent="main-integrator",
        session_id="parent-l1",
        bead_id="b-launch",
        decided_at=1797728400,
    )

    # Valid shadow dispatch-request with budget, scorecard join keys, and funes_injection_digest
    shadow_req = dict(
        cohort_id="c-launch",
        enrollment_id="e-launch",
        dispatch_id="d-shadow-1",
        role="routine-execution",
        elench_decision_digest="b" * 64,
        elench_lane="shadow",
        funes_injection_digest="c" * 64,
        budget={"time_budget_s": 180, "token_budget": 4096, "quota_floor_pct": 25.0},
        repo_id=1151593132,
        pr_number=318,
        head_sha="d" * 40,
        work_key="work-key-1",
        review_round=1,
    )
    assert td.validate_record("dispatch-request", shadow_req, [enr_dec]) == shadow_req

    # Invalid elench_lane rejected on records
    bad_lane_rec = copy.deepcopy(shadow_req)
    bad_lane_rec["elench_lane"] = "bogus"
    with pytest.raises(ValueError, match="elench_lane"):
        td.validate_record("dispatch-request", bad_lane_rec, [enr_dec])

    # Blinding violation: funes_injection_digest on tier1_review, primary, None, or acceptance rejected
    for bad_lane in ("tier1_review", "primary", None):
        bad = copy.deepcopy(shadow_req)
        bad["elench_lane"] = bad_lane
        with pytest.raises(ValueError, match="blinding violation"):
            td.validate_record("dispatch-request", bad, [enr_dec])

    rev_binding = dict(
        enrollment_id="e-launch",
        cohort_id="c-launch",
        manifest_sha256="a" * 64,
        provider="codex",
        session_id="rev-s1",
        thread_id="rev-s1",
        attempt_id="att-1",
        role="cross-lab-review",
        model="gpt-6.3-astra",
        configuration_sha256="1" * 64,
        executable="/bin/codex",
        executable_sha256="2" * 64,
        evidence_path="/evidence/rev.jsonl",
    )
    rev_dec = dict(
        id=2,
        rule_matched="measured-delivery-binding",
        context_json=json.dumps(rev_binding),
        selected_model="gpt-6.3-astra",
        agent="cross-lab-review",
        session_id="rev-s1",
        bead_id="b-launch",
        decided_at=1797728500,
    )
    acc_with_funes = dict(
        enrollment_id="e-launch",
        cohort_id="c-launch",
        status="accepted",
        reviewer_identity="rev-s1",
        producer_identity="parent-l1",
        reviewer_model="gpt-6.3-astra",
        producer_model="claude-opus-5-5",
        reviewer_binding_decision_id=2,
        evidence_refs=["review.json"],
        elench_lane="shadow",
        funes_injection_digest="c" * 64,
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("acceptance", acc_with_funes, [enr_dec, rev_dec], verify_native=False)

    # Blinding violation on tier1_review lane even for routine-execution role, and on plan-review
    bad_manifest_t1 = dict(
        cohort_id="c-launch",
        enrollment_id="e-launch",
        dispatch_id="d-t1-1",
        role="routine-execution",
        elench_decision_digest="b" * 64,
        elench_lane="tier1_review",
        input_manifest=["/work/diff.patch", "/shadow/case-01.prediction.json"],
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("dispatch-request", bad_manifest_t1, [enr_dec])

    bad_plan_shadow = dict(
        cohort_id="c-launch",
        enrollment_id="e-launch",
        dispatch_id="d-plan-1",
        role="plan-review",
        elench_lane="shadow",
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("dispatch-request", bad_plan_shadow, [enr_dec])

    # Non-finite or negative budget rejected fail-closed
    bad_budget = copy.deepcopy(shadow_req)
    bad_budget["budget"]["time_budget_s"] = -5
    with pytest.raises(ValueError, match="budget.time_budget_s"):
        td.validate_record("dispatch-request", bad_budget, [enr_dec])

    # prepare_dispatch: reject all smuggled routing overrides (including attached and '=' forms)
    for smuggled in (
        ["--name", "--", "--role-resolved"],
        ["--name", "--", "--role", "routine-execution"],
        ["--name", "--", "--model", "other-model"],
        ["--name", "--prompt-file", "--role-resolved"],
        ["--model=other-model"],
        ["--role=routine-execution"],
        ["-mother-model"],
        ["-cmodel_reasoning_effort=low"],
        ["-pcustom"],
    ):
        with pytest.raises(ValueError, match="routing overrides are prohibited"):
            td.prepare_dispatch([enr_dec], "e-launch", "cross-lab-review", smuggled)

    # prepare_dispatch: refuse misplaced Elench flags after prompt, after '--', or as any option's value
    dec_file = tmp_path / "dec.json"
    dec_file.write_text("{}", encoding="utf-8")
    for misplaced in (
        ["do the task", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64],
        ["--name", "--elench-decision", "hi"],
        ["--name", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64, "hi"],
        ["--", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64],
        ["--policy", "--elench-decision", "hi"],
        ["--policy=--elench-decision=" + str(dec_file), "hi"],
        ["--custom-flag=--elench-decision=" + str(dec_file), "hi"],
        ["do the task", "--custom-flag=--elench-decision"],
        ["--", "--custom-flag=--neon-scan-receipt=/tmp/r.json"],
        ["-C", str(tmp_path), "--validator-relationship", "--elench-decision=" + str(dec_file), "--capacity-substitute", "--elench-digest=" + "e" * 64, "hi"],
        ["--producer-identity", "--elench-lane=tier1_review", "hi"],
        ["-i--elench-decision", "hi"],
    ):
        with pytest.raises(ValueError, match="misplaced elench flag"):
            td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", misplaced)

    # prepare_dispatch refuses role-owned or path flag names consumed as values of other flags (R4-1)
    for smuggled_val in (
        ["--name", "--producer-identity", "--elench-decision=" + str(dec_file), "--elench-digest=" + "e" * 64, "hi"],
        ["--name=--producer-identity", "hi"],
        ["--phase", "--prompt-file", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--name", "--validator-relationship", "hi"],
        ["--name", "--capacity-substitute", "hi"],
    ):
        with pytest.raises(ValueError, match="misplaced flag"):
            td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", smuggled_val)

    # prepare_dispatch refuses --via combined with --elench-decision (parity with dispatch.sh R3-3)
    with pytest.raises(ValueError, match="elench_via_unsupported"):
        td.prepare_dispatch(
            [enr_dec],
            "e-launch",
            "routine-execution",
            ["--via", "zaka", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64, "hi"],
        )

    # Valid review launch with --producer-identity VALUE preceding Elench flags succeeds cleanly (R3-4)
    cmd_rev_ok, _, rcpt_rev_ok = td.prepare_dispatch(
        [enr_dec],
        "e-launch",
        "cross-lab-review",
        [
            "--producer-identity",
            "openai",
            "--elench-decision=" + str(dec_file),
            "--elench-digest=" + "e" * 64,
            "Clean review prompt",
        ],
    )
    assert rcpt_rev_ok["elench_decision_digest"] == "e" * 64
    assert "--producer-identity" in cmd_rev_ok

    # prepare_dispatch: valid opt-in --elench-* flags record digest/lane in receipt
    cmd, _, rcpt = td.prepare_dispatch(
        [enr_dec],
        "e-launch",
        "routine-execution",
        [
            "--elench-decision",
            str(dec_file),
            "--elench-digest",
            "e" * 64,
            "--elench-lane",
            "shadow",
            "--elench-shadow-funes",
            str(tmp_path / "inj.json"),
            "-C",
            str(tmp_path),
        ],
    )
    assert "--elench-decision" in cmd
    assert rcpt["elench_decision_digest"] == "e" * 64
    assert rcpt["elench_lane"] == "shadow"

    # Inline prompt prose mentioning 'pre-reveal' is NOT falsely blocked on review roles (R2-4)
    cmd_prose, _, _ = td.prepare_dispatch(
        [enr_dec],
        "e-launch",
        "cross-lab-review",
        ["Please audit the pre-reveal checklist documentation"],
    )
    assert "Please audit the pre-reveal checklist documentation" in cmd_prose

    # prepare_dispatch: duplicate flags, companion without decision, invalid lane, blinding via path flags
    with pytest.raises(ValueError, match="duplicate --elench-digest"):
        td.prepare_dispatch(
            [enr_dec],
            "e-launch",
            "routine-execution",
            [
                "--elench-decision",
                str(dec_file),
                "--elench-digest",
                "e" * 64,
                "--elench-digest",
                "f" * 64,
            ],
        )
    with pytest.raises(ValueError, match="companion flags require --elench-decision"):
        td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", ["--elench-policy", str(POLICY_FILE)])
    with pytest.raises(ValueError, match="elench_lane"):
        td.prepare_dispatch(
            [enr_dec],
            "e-launch",
            "routine-execution",
            ["--elench-decision", str(dec_file), "--elench-digest", "e" * 64, "--elench-lane", "bogus"],
        )
    with pytest.raises(ValueError, match="blinding violation"):
        td.prepare_dispatch(
            [enr_dec],
            "e-launch",
            "cross-lab-review",
            [
                "--elench-decision",
                str(dec_file),
                "--elench-digest",
                "e" * 64,
                "--elench-lane",
                "shadow",
            ],
        )
    for bad_input_args in (
        ["--prompt-file", str(tmp_path / "case-01.sealed.json")],
        ["--review-input", str(tmp_path / "case-01.prediction.json")],
        ["--review-packet", str(tmp_path / "pre-reveal-notes.md")],
        ["--template", str(tmp_path / "pre_reveal_tpl.md")],
        ["--plan", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--add-dir", str(tmp_path / "pre_reveal_dir") + "/"],
        ["--submit-held", str(tmp_path / "case-01.prediction.json")],
        ["--hold-prompt", str(tmp_path / "case-01.sealed.json")],
        ["--output-schema", str(tmp_path / "pre-reveal" / "schema.json")],
        ["--output-schema=" + str(tmp_path / "case-01.prediction.json")],
        ["-i" + str(tmp_path / "pre-reveal" / "plan.md")],
        ["-C" + str(tmp_path / "pre-reveal")],
        ["--producer-identity", "openai", "--prompt-file", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--producer-identity", "openai", "--plan", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--producer-identity", "openai", "--add-dir", str(tmp_path / "pre_reveal_dir") + "/"],
        ["--producer-identity", "openai", "--context-file", str(tmp_path / "case-01.prediction.json")],
        ["--name", "--", "--review-input", str(tmp_path / "case-01.sealed.json")],
    ):
        with pytest.raises(ValueError, match="blinding violation"):
            td.prepare_dispatch([enr_dec], "e-launch", "cross-lab-review", bad_input_args)
    for opt_val_flag in ("--review-input", "--review-packet", "--template"):
        with pytest.raises(ValueError, match="non-option value"):
            td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", [opt_val_flag, "--dry-run"])
    with pytest.raises(ValueError, match="64-hex"):
        td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", ["--elench-decision", str(dec_file)])


def test_task_delivery_value_flag_parity_with_dispatch_sh():
    """Every value-taking flag parsed by scripts/dispatch.sh is classified in task-delivery.py."""
    td = _load_task_delivery()
    src = DISPATCH_SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"while \[\[ \$# -gt 0 \]\]; do\n(.*?)\ndone", src, re.S)
    assert match is not None
    arms = re.findall(r"^\s{4}(-[^\n\)]+)\)\n(.*?);;", match.group(1), re.M | re.S)
    dispatch_val_flags: set[str] = set()
    for pat, body in arms:
        if pat in ("--", "-*"):
            continue
        is_val = ("require_arg" in body) or ("shift 2" in body)
        if not is_val:
            continue
        for tok in pat.split("|"):
            tok = tok.strip()
            if not tok.endswith("=*"):
                dispatch_val_flags.add(tok)
    classified = (
        td.PROHIBITED_ROUTING_FLAGS
        | td.ELENCH_VALUE_FLAGS
        | td.PATH_VALUE_FLAGS
        | td.OTHER_DISPATCH_VALUE_FLAGS
    )
    missing = sorted(dispatch_val_flags - classified)
    assert not missing, f"Unclassified dispatch.sh value flags in task-delivery.py: {missing}"
