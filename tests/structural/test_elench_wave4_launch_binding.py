#!/usr/bin/env python3
"""Deterministic offline tests for Wave 4 Elench launch binding (dispatch.sh + task-delivery.py + CLI).

Covers:
  - CLI `elench route --preview --policy-file` cryptographic binding and mismatch rejection
  - CLI regular-file loader parity (symlinks, FIFOs, duplicate JSON keys) on `elench route`
  - `elench launch verify` and `elench launch receipt` across primary, shadow, and tier1_review lanes
  - Failure-mode matrix: missing/mismatched digest, tampered budgets, unverified/mismatched policy,
    gpt-6.2* refusal, provider/engine mismatch, scanner_stop (exit 3) on private Neon without valid
    scan receipt, blinding violation on Funes outside shadow lane, and symlink/torn-tail launch logs (exit 4)
  - Real `bash scripts/dispatch.sh` dry-run, fail-closed exits, fake-CLI execution writing
    `elench-launches.jsonl` + isolated token leak scan, and symlink log rejection
  - `scripts/task-delivery.py` optional Elench envelope, budget, scorecard join keys, blinding guard,
    and `prepare_dispatch` enforcement
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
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
    spec = importlib.util.spec_from_file_location("task_delivery_wave4", TASK_DELIVERY_SCRIPT)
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

    # Mismatched policy_digest_sha256 fails closed with exit 2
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

    # CLI _load_json refuses symlinks, FIFOs, and duplicate JSON keys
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
# 2. Launch Binding Verification & Failure-Mode Matrix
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

    # Tier 1 review lane requires role == "tier1_reviewer"
    with pytest.raises(ValueError, match="tier1_review_lane_requires_tier1_reviewer_decision"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            lane="tier1_review",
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
        require_dispatch_engine=True,
    )
    assert bound_t1["bound_model_id"] == "gpt-6.3-astra"
    assert bound_t1["resolved_dispatch_engine"] == "codex"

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

    # Digest mismatch, budget tampering, unverified policy, policy mismatch, gpt-6.2 override, engine mismatch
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
    with pytest.raises(ValueError, match="provider_engine_mismatch"):
        verify_launch_binding(
            decision_path=dec_path,
            expected_digest=digest,
            policy_path=POLICY_FILE,
            dispatch_engine="codex",
        )


def test_neon_scanner_stop_exit_3_and_valid_scan_receipt(tmp_path: Path):
    dec = _make_verified_decision(select_model="claude-opus-5-5", shadow_model="gemini-4-neon")
    dec_path = _write_json(tmp_path / "decision.json", dec)
    digest = dec["decision_digest_sha256"]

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

    # Clean matching scan receipt succeeds and records receipt SHA-256
    prompt_sha = hashlib.sha256(b"bounded task prompt").hexdigest()
    files_sha = hashlib.sha256(b"task-scoped files").hexdigest()
    good_rcpt = _write_json(
        tmp_path / "scan-pass.json",
        _make_scan_receipt(prompt_sha=prompt_sha, files_sha=files_sha),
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

    # Prompt SHA mismatch after scan triggers scanner_stop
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


def test_emit_launch_receipt_atomic_honest_matching_and_symlink_torn_tail_guards(tmp_path: Path):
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
    assert rec1["budget_exceeded"] is False
    assert rec1["relaxes_tier1_review"] is False
    assert rec1["repo_id"] == 1151593132
    assert rec1["pr_number"] == 318
    assert stat.S_IMODE(log_file.stat().st_mode) == 0o600

    # Unknown observed model stays honestly binding_match=False; exceeding budget sets budget_exceeded=True
    rec2 = emit_launch_receipt(
        binding=binding,
        log_path=log_file,
        exit_code=0,
        elapsed_s=9999.0,
        observed_model_id="unknown",
        observed_effort="unknown",
        observed_tokens=99999,
        recorded_utc="2026-12-20T01:21:00Z",
    )
    assert rec2["binding_match"] is False
    assert rec2["budget_exceeded"] is True
    lines = log_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2

    # Symlink target fails closed with ReceiptWriteError / CLI exit 4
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

    # Torn tail (missing trailing newline) fails closed
    torn = tmp_path / "state" / "torn.jsonl"
    torn.write_bytes(b'{"partial":true}')
    with pytest.raises(ReceiptWriteError, match="torn_tail_in_launch_log"):
        emit_launch_receipt(binding=binding, log_path=torn, exit_code=0, elapsed_s=1.0)


# ---------------------------------------------------------------------------
# 3. End-to-End scripts/dispatch.sh Integration Tests
# ---------------------------------------------------------------------------


def test_dispatch_sh_elench_dry_run_fail_closed_and_live_receipt_emission(tmp_path: Path):
    dec = _make_verified_decision(select_model="claude-opus-5-5", shadow_model="gemini-4-neon")
    dec_path = _write_json(tmp_path / "decision.json", dec)
    digest = dec["decision_digest_sha256"]
    inj_path = _make_funes_injection(tmp_path)
    workdir = tmp_path / "work"
    workdir.mkdir()

    # 1. Dry-run binds exact model, effort, and engine cleanly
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
    assert "relaxes_tier1_review=false" in dry.stderr
    assert "claude" in dry.stdout

    # 2. Fail-closed CLI rejections before launch: missing digest, gpt-6.2*, blinding violation, scanner_stop
    missing_dig = subprocess.run(
        ["bash", str(DISPATCH_SCRIPT), "--dry-run", "--elench-decision", str(dec_path), "hi"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing_dig.returncode == 2

    bad_model = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--model",
            "gpt-6.2-astra",
            "hi",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_model.returncode == 2
    assert "forbidden_model_override" in bad_model.stderr

    blinding_err = subprocess.run(
        [
            "bash",
            str(DISPATCH_SCRIPT),
            "--dry-run",
            "--elench-decision",
            str(dec_path),
            "--elench-digest",
            digest,
            "--elench-shadow-funes",
            str(inj_path),
            "hi",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert blinding_err.returncode == 2
    assert "blinding_violation" in blinding_err.stderr

    scanner_stop = subprocess.run(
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
            "private_repo_unscanned",
            "hi",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert scanner_stop.returncode == 3
    assert "scanner_stop" in scanner_stop.stderr

    # 3. Live fake-CLI execution writes verified JSONL receipt and passes isolated leak scan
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
    assert entries[0]["relaxes_tier1_review"] is False
    assert entries[0]["exit_code"] == 0

    # 4. Symlinked CLAVAIN_ELENCH_LAUNCH_LOG pointing outside fails closed (exit 1 or 4)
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


# ---------------------------------------------------------------------------
# 4. scripts/task-delivery.py Additive Envelope, Blinding & Join-Key Tests
# ---------------------------------------------------------------------------


def test_task_delivery_elench_envelope_join_keys_and_blinding_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith(("CODEX_", "OPENAI_", "ANTHROPIC_", "CLAUDE_", "CLAVAIN_", "KIMI_", "INTERSPECT_", "INTERFERE_")):
            monkeypatch.delenv(key, raising=False)
    td = _load_task_delivery()
    enr = dict(
        schema_version=1,
        cohort_id="c-wave4",
        cohort_kind="internal-tooling",
        enrollment_id="e-wave4",
        bead_id="mk-vpkkc",
        objective="Wave 4 launch binding verification",
        enrolled_at="2026-12-20T01:00:00Z",
        manifest_sha256="a" * 64,
        role="main-integrator",
        model="claude-opus-5-5",
        parent_session_id="parent-w4",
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
        session_id="parent-w4",
        bead_id="mk-vpkkc",
        decided_at=1797728400,
    )

    # Valid shadow dispatch-request with budget, scorecard join keys, and funes_injection_digest
    shadow_req = dict(
        cohort_id="c-wave4",
        enrollment_id="e-wave4",
        dispatch_id="d-shadow-1",
        role="routine-execution",
        elench_decision_digest="b" * 64,
        elench_lane="shadow",
        funes_injection_digest="c" * 64,
        budget={"time_budget_s": 180, "token_budget": 4096, "quota_floor_pct": 25.0},
        repo_id=1151593132,
        pr_number=318,
        head_sha="d" * 40,
        work_key="mk-vpkkc",
        review_round=1,
    )
    assert td.validate_record("dispatch-request", shadow_req, [enr_dec]) == shadow_req

    # Blinding violation: funes_injection_digest on tier1_review or primary rejected fail-closed
    for bad_lane in ("tier1_review", "primary", None):
        bad = copy.deepcopy(shadow_req)
        bad["elench_lane"] = bad_lane
        with pytest.raises(ValueError, match="blinding violation"):
            td.validate_record("dispatch-request", bad, [enr_dec])

    # Blinding violation: pre-reveal prediction artifact in tier1_review input_manifest rejected
    bad_manifest = dict(
        cohort_id="c-wave4",
        enrollment_id="e-wave4",
        dispatch_id="d-t1-1",
        role="cross-lab-review",
        elench_decision_digest="b" * 64,
        elench_lane="tier1_review",
        input_manifest=["/work/diff.patch", "/shadow/case-01.prediction.json"],
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("dispatch-request", bad_manifest, [enr_dec])

    # Non-finite or negative budget rejected fail-closed
    bad_budget = copy.deepcopy(shadow_req)
    bad_budget["budget"]["time_budget_s"] = -5
    with pytest.raises(ValueError, match="budget.time_budget_s"):
        td.validate_record("dispatch-request", bad_budget, [enr_dec])

    # prepare_dispatch accepts valid opt-in --elench-* flags and records digest/lane in receipt
    dec_file = tmp_path / "dec.json"
    dec_file.write_text("{}", encoding="utf-8")
    cmd, _, rcpt = td.prepare_dispatch(
        [enr_dec],
        "e-wave4",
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

    # prepare_dispatch refuses Funes shadow checklist on cross-lab-review and pre-reveal prompt files
    with pytest.raises(ValueError, match="blinding violation"):
        td.prepare_dispatch(
            [enr_dec],
            "e-wave4",
            "cross-lab-review",
            [
                "--elench-decision",
                str(dec_file),
                "--elench-digest",
                "e" * 64,
                "--elench-lane",
                "shadow",
                "--elench-shadow-funes",
                str(tmp_path / "inj.json"),
            ],
        )
    with pytest.raises(ValueError, match="blinding violation"):
        td.prepare_dispatch(
            [enr_dec],
            "e-wave4",
            "cross-lab-review",
            ["--prompt-file", str(tmp_path / "case-01.sealed.json")],
        )
    with pytest.raises(ValueError, match="64-hex"):
        td.prepare_dispatch([enr_dec], "e-wave4", "routine-execution", ["--elench-decision", str(dec_file)])
