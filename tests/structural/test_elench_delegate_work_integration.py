#!/usr/bin/env python3
"""Structural integration tests for Elench Milestone 3 (Clavain:delegate-work dynamic routing).

Verifies:
  - config/elench-calibration-state.json is valid PosteriorState in fail-closed calibrating posture
  - scripts/elench-route.py runs zero-spend --preview with --calibration-state and --policy-file
  - --policy-file enforces exact SHA-256 match and rejects symlinks and FIFOs fail-closed
  - --calibration-state validates PosteriorState, rejects non-list pair_posteriors, and overrides matching pairs
  - skills/delegate-work/{SKILL.md,SKILL-compact.md,.skill-compact-manifest.json,references/elench-routing-preview.md}
    stay synchronized and preserve calibrating/non-substitution/deny-list invariants
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from elench.engine import evaluate_graduation, validate_def

REPO_ROOT = Path(__file__).resolve().parents[2]
ROUTE_SCRIPT = REPO_ROOT / "scripts" / "elench-route.py"
CALIBRATION_STATE = REPO_ROOT / "config" / "elench-calibration-state.json"
FLEET_POLICY = REPO_ROOT / "config" / "fleet-policy.yaml"
SAMPLE_REQUEST = REPO_ROOT / "tests" / "fixtures" / "elench" / "sample_routing_request.json"
SAMPLE_BALVEDA = REPO_ROOT / "tests" / "fixtures" / "elench" / "sample_balveda_view.json"
SAMPLE_ALEPHRANK = REPO_ROOT / "tests" / "fixtures" / "elench" / "sample_alephrank_packet.json"
DELEGATE_DIR = REPO_ROOT / "skills" / "delegate-work"


def _run_route(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-IB", str(ROUTE_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_shipped_calibration_state_is_fail_closed_calibrating():
    """Shipped G1 calibration state clears the pilot rubric gate yet holds specialist promotion."""
    state = json.loads(CALIBRATION_STATE.read_text(encoding="utf-8"))
    validate_def(state, "PosteriorState")
    grad = evaluate_graduation(state)

    assert state["pilot_records_verified"] >= 2
    assert state["n_sealed_comparisons"] >= 3
    assert len(state["transfer_results"]) >= 3
    assert grad["status"] == "calibrating"
    assert grad["eligible_for_specialist_promotion"] is False
    assert grad["relaxes_tier1_review"] is False
    assert state["graduation"] == grad

    proc = _run_route("posterior", "status", "--state", str(CALIBRATION_STATE))
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["graduation"]["status"] == "calibrating"
    assert out["graduation"]["eligible_for_specialist_promotion"] is False
    assert out["graduation"]["relaxes_tier1_review"] is False


def test_elench_route_preview_binds_policy_file_and_calibration_state(tmp_path: Path):
    """elench-route.py route --preview binds live fleet-policy.yaml SHA-256 and calibration state."""
    policy_sha = hashlib.sha256(FLEET_POLICY.read_bytes()).hexdigest()
    req = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    req["policy_digest_sha256"] = policy_sha
    req["task_class"] = "code_review_public_pilot"
    req_path = tmp_path / "req.json"
    req_path.write_text(json.dumps(req), encoding="utf-8")

    proc_json = _run_route(
        "route",
        "--preview",
        "--request",
        str(req_path),
        "--balveda",
        str(SAMPLE_BALVEDA),
        "--alephrank",
        str(SAMPLE_ALEPHRANK),
        "--calibration-state",
        str(CALIBRATION_STATE),
        "--policy-file",
        str(FLEET_POLICY),
        "--json",
    )
    assert proc_json.returncode == 0, proc_json.stderr
    decision = json.loads(proc_json.stdout)
    assert decision["schema_version"] == "elench.routing_decision.v1"
    assert decision["policy_digest_sha256"] == policy_sha
    assert decision["policy_digest_verified"] is True
    assert decision["decision_status"] == "selected"
    assert decision["selected_model_id"] != "gpt-6.2-astra"
    assert any(
        e["model_id"] == "gpt-6.2-astra" and "forbidden_model_gpt62" in e["reasons"]
        for e in decision["excluded_candidates"]
    )
    assert decision["shadow_decision"] == "run_shadow"
    assert decision["shadow_budget"]["substitutes_for_tier1_review"] is False
    assert decision["pre_review"]["counts_as_tier1_review"] is False
    assert decision["pre_review"]["replaces_counted_review"] is False
    assert decision["pre_review"]["can_close_gate"] is False

    proc_md = _run_route(
        "route",
        "--preview",
        "--request",
        str(req_path),
        "--calibration-state",
        str(CALIBRATION_STATE),
        "--policy-file",
        str(FLEET_POLICY),
        "--markdown",
    )
    assert proc_md.returncode == 0, proc_md.stderr
    assert "decision_digest_sha256" in proc_md.stdout or decision["selected_model_id"] in proc_md.stdout
    assert "(`verified`)" in proc_md.stdout

    # M3: Without --policy-file, preview marks policy_digest_verified as false/unverified
    proc_unverified = _run_route(
        "route",
        "--preview",
        "--request",
        str(req_path),
        "--json",
    )
    assert proc_unverified.returncode == 0, proc_unverified.stderr
    assert json.loads(proc_unverified.stdout)["policy_digest_verified"] is False
    proc_unverified_md = _run_route(
        "route",
        "--preview",
        "--request",
        str(req_path),
        "--markdown",
    )
    assert proc_unverified_md.returncode == 0, proc_unverified_md.stderr
    assert "(`unverified`)" in proc_unverified_md.stdout


def test_policy_file_fail_closed_on_mismatch_symlink_and_fifo(tmp_path: Path):
    """--policy-file must fail closed on digest mismatch, symlink, or FIFO."""
    # 1) Digest mismatch against live config/fleet-policy.yaml
    proc_mismatch = _run_route(
        "route",
        "--preview",
        "--request",
        str(SAMPLE_REQUEST),
        "--policy-file",
        str(FLEET_POLICY),
    )
    assert proc_mismatch.returncode == 2
    assert "policy_digest_mismatch" in proc_mismatch.stderr

    # 2) Symlink rejected via O_NOFOLLOW
    sym = tmp_path / "policy-link.yaml"
    sym.symlink_to(FLEET_POLICY)
    proc_sym = _run_route(
        "route",
        "--preview",
        "--request",
        str(SAMPLE_REQUEST),
        "--policy-file",
        str(sym),
    )
    assert proc_sym.returncode == 2
    assert "cannot_open_policy_file" in proc_sym.stderr

    # 3) FIFO rejected without blocking
    fifo = tmp_path / "policy.fifo"
    os.mkfifo(fifo)
    proc_fifo = _run_route(
        "route",
        "--preview",
        "--request",
        str(SAMPLE_REQUEST),
        "--policy-file",
        str(fifo),
    )
    assert proc_fifo.returncode == 2
    assert "policy_file_not_regular" in proc_fifo.stderr


def test_calibration_state_rejects_malformed_pair_posteriors_and_overrides_matching_pair(tmp_path: Path):
    """--calibration-state fails closed on non-list pair_posteriors and replaces stale matching pair."""
    bad_req = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    bad_req["pair_posteriors"] = "not-a-list"
    bad_path = tmp_path / "bad-req.json"
    bad_path.write_text(json.dumps(bad_req), encoding="utf-8")

    proc_bad = _run_route(
        "route",
        "--preview",
        "--request",
        str(bad_path),
        "--calibration-state",
        str(CALIBRATION_STATE),
    )
    assert proc_bad.returncode == 2
    assert "pair_posteriors_must_be_list" in proc_bad.stderr

    # Stale matching posterior with very high alpha/beta (low sigma -> low VoI) should be overridden
    # by the shipped calibrating state (higher sigma -> higher VoI).
    stale_state = copy.deepcopy(json.loads(CALIBRATION_STATE.read_text(encoding="utf-8")))
    stale_state["alpha_agree"] = 500.0
    stale_state["beta_agree"] = 5.0
    stale_req = json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))
    stale_req["task_class"] = stale_state["task_class"]
    stale_req["shadow_mode"] = "auto"
    stale_req["pair_posteriors"] = [stale_state]
    stale_path = tmp_path / "stale-req.json"
    stale_path.write_text(json.dumps(stale_req), encoding="utf-8")

    without_override = _run_route("route", "--preview", "--request", str(stale_path), "--json")
    assert without_override.returncode == 0, without_override.stderr
    d_without = json.loads(without_override.stdout)

    with_override = _run_route(
        "route",
        "--preview",
        "--request",
        str(stale_path),
        "--calibration-state",
        str(CALIBRATION_STATE),
        "--json",
    )
    assert with_override.returncode == 0, with_override.stderr
    d_with = json.loads(with_override.stdout)
    assert d_with["shadow_voi"] > d_without["shadow_voi"]


def test_delegate_work_skill_and_compact_manifest_integrity():
    """delegate-work SKILL.md, SKILL-compact.md, manifest SHA-256, and reference doc stay aligned."""
    skill_md = DELEGATE_DIR / "SKILL.md"
    compact_md = DELEGATE_DIR / "SKILL-compact.md"
    manifest_json = DELEGATE_DIR / ".skill-compact-manifest.json"
    ref_doc = DELEGATE_DIR / "references" / "elench-routing-preview.md"

    assert ROUTE_SCRIPT.is_file() and os.access(ROUTE_SCRIPT, os.X_OK)
    assert ref_doc.is_file()

    expected_sha = hashlib.sha256(skill_md.read_bytes()).hexdigest()
    manifest = json.loads(manifest_json.read_text(encoding="utf-8"))
    assert manifest["SKILL.md"] == expected_sha

    for doc in (skill_md, compact_md, ref_doc):
        text = doc.read_text(encoding="utf-8")
        assert "elench-route.py" in text
        assert "elench-calibration-state.json" in text
        assert "eligible_for_specialist_promotion: false" in text
        assert "relaxes_tier1_review: false" in text

    # M2: Schema requires shadow_mode with no default, and reference doc must match that contract
    schema = json.loads(
        (REPO_ROOT / "config" / "elench-routing-contract.schema.json").read_text(encoding="utf-8")
    )
    shadow_mode_prop = schema["$defs"]["RoutingRequest"]["properties"]["shadow_mode"]
    assert "default" not in shadow_mode_prop
    assert "shadow_mode" in schema["$defs"]["RoutingRequest"]["required"]
    ref_text = ref_doc.read_text(encoding="utf-8")
    assert "Default shadow calibration mode is" not in ref_text
    assert "`shadow_mode` is required" in ref_text
