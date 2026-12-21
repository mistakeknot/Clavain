#!/usr/bin/env python3
"""Fail-closed Elench launch binding verification and atomic launch receipt emitter.

Used by scripts/dispatch.sh (--elench-decision / --elench-digest) to cryptographically bind
an opt-in dispatch to a verified elench.routing_decision.v1, enforce policy-bound confinement
(zero forbidden models, pinned regular policy file, legacy and opt-in scan stops, and
strict shadow-only Funes blinding), and emit flock-locked 0600 JSONL receipts with advisory
time/token budget accounting and review-reform join keys.

Exit codes:
  0 - Verification succeeded / receipt appended
  2 - Contract, schema, digest, policy, model, budget, or blinding violation
  3 - scanner_stop confinement violation or missing/invalid required scan receipt
  4 - Launch receipt persistence failure (symlink target, non-regular file, torn tail, or I/O error)
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any, Mapping, Sequence

import jsonschema

from .engine import (
    _is_forbidden_model,
    _reject_duplicate_json_keys,
    _reject_nonfinite_json,
    canonical_json,
    canonical_model_spec,
    compute_decision_digest,
    format_utc,
    load_regular_json_file,
    native_t3_parity,
    parse_utc,
    read_regular_file_bytes,
    sha256_canonical,
    sha256_regular_policy_file,
    validate_def,
    validate_wire,
)
import hashlib
from .funes import verify_pre_reveal_injection

SHA256_HEX_RE = re.compile(r"\A[a-f0-9]{64}\Z")
COMMIT_SHA_RE = re.compile(r"\A[a-f0-9]{40}\Z")

ALLOWED_LANES = frozenset({"primary", "shadow", "tier1_review"})
REVIEW_DISPATCH_ROLES = frozenset({"cross-lab-review", "plan-review", "validation"})
EXECUTION_DISPATCH_ROLES = frozenset({
    "routine-execution",
    "deep-execution",
    "main-integrator",
    "scout",
    "release-preparation",
    "planning",
    "frontier-planning",
})
ALLOWED_CONFINEMENT_CLASSES = frozenset({
    "public_repo",
    "private_repo_scanned",
    "private_repo_unscanned",
    "private_non_repo",
})
PROVIDER_ALLOWED_DISPATCH_ENGINES: dict[str, frozenset[str]] = {
    "claude": frozenset({"claude", "claude-code"}),
    "codex": frozenset({"codex"}),
    "kimi": frozenset({"kimi"}),
}
PROVIDER_DEFAULT_DISPATCH_ENGINE: dict[str, str] = {
    "claude": "claude",
    "codex": "codex",
    "kimi": "kimi",
}
DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[2] / "config" / "fleet-policy.yaml"


class ScannerStopError(ValueError):
    """Confinement violation requiring immediate scanner_stop hold (exit 3)."""


class ReceiptWriteError(OSError):
    """Fail-closed launch receipt persistence error (exit 4)."""


def _require_pos_int(val: Any, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise ValueError(f"invalid_positive_int:{name}:{val!r}")
    return val


def _require_nonneg_finite(val: Any, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
        raise ValueError(f"invalid_nonneg_number:{name}:{val!r}")
    return float(val)


def _verify_neon_scan_receipt(
    receipt_path: str | Path,
    *,
    expected_prompt_sha256: str | None = None,
    expected_files_sha256: str | None = None,
) -> str:
    try:
        receipt = load_regular_json_file(receipt_path, label="neon_scan_receipt")
        if not isinstance(receipt, dict):
            raise ValueError("neon_scan_receipt_must_be_object")
        validate_def(receipt, "NeonInputScanReceipt")
        parse_utc(receipt["scanned_utc"])
    except (ValueError, TypeError, KeyError, jsonschema.ValidationError) as exc:
        raise ScannerStopError("scanner_stop:invalid_neon_scan_receipt") from exc

    if receipt.get("scanner") != "installed_neon_executor_input_scan" or not receipt["scanner_version"].strip():
        raise ScannerStopError("scanner_stop:unrecognized_scanner")
    if receipt.get("outcome") != "pass" or receipt.get("partial") is not False:
        raise ScannerStopError("scanner_stop:scan_not_clean_pass")
    if expected_prompt_sha256 is None:
        raise ScannerStopError("scanner_stop:missing_prompt_sha256_for_scan_receipt")
    if not SHA256_HEX_RE.fullmatch(expected_prompt_sha256):
        raise ScannerStopError("scanner_stop:invalid_expected_prompt_sha256")
    if receipt["prompt_sha256"] != expected_prompt_sha256:
        raise ScannerStopError("scanner_stop:prompt_sha256_mismatch")
    if expected_files_sha256 is not None:
        if not SHA256_HEX_RE.fullmatch(expected_files_sha256):
            raise ScannerStopError("scanner_stop:invalid_expected_files_sha256")
        if receipt["files_sha256"] != expected_files_sha256:
            raise ScannerStopError("scanner_stop:files_sha256_mismatch")
    return sha256_canonical(receipt)


def _hash_safe_prompt_file(prompt_file: str | Path) -> str:
    """Hash a regular non-symlink prompt file whose ancestor directories contain no symlinks."""
    p = Path(prompt_file)
    try:
        _assert_no_symlink_ancestors(p.parent)
        raw = read_regular_file_bytes(p, label="prompt_file")
    except (ReceiptWriteError, ValueError, OSError) as exc:
        raise ScannerStopError(f"scanner_stop:unsafe_prompt_file:{exc}") from exc
    return hashlib.sha256(raw).hexdigest()


def verify_launch_binding(
    *,
    decision_path: str | Path,
    expected_digest: str,
    policy_path: str | Path = DEFAULT_POLICY_PATH,
    lane: str = "primary",
    funes_injection_path: str | Path | None = None,
    confinement_class: str | None = None,
    neon_scan_receipt_path: str | Path | None = None,
    expected_prompt_sha256: str | None = None,
    prompt_file_path: str | Path | None = None,
    expected_files_sha256: str | None = None,
    explicit_model: str | None = None,
    explicit_effort: str | None = None,
    explicit_role: str | None = None,
    dispatch_engine: str | None = None,
    require_dispatch_engine: bool = False,
) -> dict[str, Any]:
    """Fail-closed verification binding a dispatch launch to an Elench routing decision."""
    if lane not in ALLOWED_LANES:
        raise ValueError(f"invalid_elench_lane:{lane!r}")
    if not isinstance(expected_digest, str) or not SHA256_HEX_RE.fullmatch(expected_digest):
        raise ValueError("invalid_expected_decision_digest")
    if confinement_class is not None and confinement_class not in ALLOWED_CONFINEMENT_CLASSES:
        raise ValueError(f"invalid_confinement_class:{confinement_class!r}")

    decision = load_regular_json_file(decision_path, label="elench_decision")
    if not isinstance(decision, dict):
        raise ValueError("elench_decision_must_be_object")
    validate_def(decision, "RoutingDecision")
    validate_wire(decision)

    recomputed_digest = compute_decision_digest(decision)
    if decision["decision_digest_sha256"] != recomputed_digest:
        raise ValueError("tampered_decision_digest")
    if recomputed_digest != expected_digest:
        raise ValueError(
            f"decision_digest_mismatch:expected={expected_digest}:actual={recomputed_digest}"
        )

    if decision["decision_status"] != "selected":
        raise ValueError(
            f"decision_not_selected:status={decision['decision_status']}:hold_reason={decision.get('hold_reason')}"
        )

    live_policy_sha = sha256_regular_policy_file(policy_path)
    if decision["policy_digest_verified"] is not True:
        raise ValueError("unverified_policy_digest_in_decision")
    if decision["policy_digest_sha256"] != live_policy_sha:
        raise ValueError(
            f"policy_digest_mismatch:decision={decision['policy_digest_sha256']}:policy_file={live_policy_sha}"
        )

    if lane in ("primary", "tier1_review"):
        if lane == "tier1_review" and decision["role"] != "tier1_reviewer":
            raise ValueError(f"tier1_review_lane_requires_tier1_reviewer_decision:got={decision['role']}")
        bound_model = decision["selected_model_id"]
        bound_effort = decision["selected_effort"]
        bound_lab = decision["selected_lab"]
        bound_surface = decision["selected_execution_surface"]
        exec_budget = decision.get("execution_budget")
        if not isinstance(exec_budget, Mapping):
            raise ValueError("missing_execution_budget")
        time_budget_s = _require_pos_int(exec_budget.get("time_budget_seconds"), "time_budget_seconds")
        token_budget = _require_pos_int(exec_budget.get("token_budget_max"), "token_budget_max")
    else:
        if decision["shadow_decision"] != "run_shadow":
            raise ValueError(f"shadow_lane_not_selected:shadow_decision={decision['shadow_decision']}")
        bound_model = decision["shadow_model_id"]
        bound_effort = decision["shadow_effort"]
        bound_lab = decision["shadow_lab"]
        bound_surface = None
        if not bound_model or not bound_effort or not bound_lab:
            raise ValueError("incomplete_shadow_selection")
        if bound_lab == decision["selected_lab"]:
            raise ValueError("same_lab_shadow_forbidden")
        shadow_budget = decision.get("shadow_budget")
        if not isinstance(shadow_budget, Mapping):
            raise ValueError("missing_shadow_budget")
        if shadow_budget.get("read_only_or_synthetic_only") is not True:
            raise ValueError("shadow_budget_must_be_read_only_or_synthetic")
        if shadow_budget.get("substitutes_for_tier1_review") is not False:
            raise ValueError("shadow_cannot_substitute_for_tier1_review")
        time_budget_s = _require_pos_int(shadow_budget.get("timeout_seconds"), "shadow_timeout_seconds")
        token_budget = _require_pos_int(shadow_budget.get("max_output_tokens"), "shadow_max_output_tokens")

    # Older decisions lack client and shadow surface evidence. Never infer parity from a model ID.
    confinement = decision.get("launch_confinement")
    required_scan = None
    if confinement is not None:
        context = confinement["shadow" if lane == "shadow" else "primary"]
        if lane == "shadow":
            bound_surface = context["execution_surface"]
        elif context["execution_surface"] != bound_surface:
            raise ValueError("bound_surface_mismatch")
        if confinement_class is not None and confinement_class != context["data_classification"]:
            raise ScannerStopError("scanner_stop:confinement_class_mismatch")
        confinement_class = context["data_classification"]
        required_scan = context.get("scan_receipt_sha256")

    if not isinstance(bound_model, str) or _is_forbidden_model(bound_model):
        raise ValueError(f"forbidden_bound_model:{bound_model!r}")
    spec = canonical_model_spec(bound_model)
    if spec is None:
        raise ValueError(f"unapproved_bound_model:{bound_model}")
    if spec["lab"] != bound_lab:
        raise ValueError(f"bound_model_lab_mismatch:model={bound_model}:lab={bound_lab}")
    bound_provider = str(spec["provider"])
    if bound_surface is not None and bound_surface not in spec["allowed_surfaces"]:
        raise ValueError(f"bound_surface_not_allowed:model={bound_model}:surface={bound_surface}")

    if explicit_role:
        if explicit_role in REVIEW_DISPATCH_ROLES:
            if decision["role"] != "tier1_reviewer":
                raise ValueError(
                    f"role_mismatch:dispatch_role={explicit_role}:decision_role={decision['role']}"
                )
        elif explicit_role in EXECUTION_DISPATCH_ROLES:
            if decision["role"] == "tier1_reviewer":
                raise ValueError(
                    f"role_mismatch:dispatch_role={explicit_role}:decision_role={decision['role']}"
                )
        else:
            raise ValueError(f"unknown_dispatch_role:{explicit_role}")

    if explicit_model:
        if _is_forbidden_model(explicit_model):
            raise ValueError(f"forbidden_model_override:{explicit_model}")
        if explicit_model != bound_model:
            raise ValueError(
                f"model_override_mismatch:explicit={explicit_model}:bound={bound_model}"
            )
    if explicit_effort and explicit_effort != bound_effort:
        raise ValueError(
            f"effort_override_mismatch:explicit={explicit_effort}:bound={bound_effort}"
        )

    resolved_prompt_sha = expected_prompt_sha256
    if prompt_file_path is not None and (
        neon_scan_receipt_path is not None
        or (bound_lab == "google" or bound_provider == "google_neon")
    ):
        file_sha = _hash_safe_prompt_file(prompt_file_path)
        if resolved_prompt_sha is not None and resolved_prompt_sha != file_sha:
            raise ScannerStopError("scanner_stop:prompt_sha256_mismatch")
        resolved_prompt_sha = file_sha

    neon_scan_receipt_sha256: str | None = None
    parity = confinement is not None and native_t3_parity(live_policy_sha, confinement["client"], bound_surface)
    if (bound_lab == "google" or bound_provider == "google_neon") and not parity:
        if confinement_class is None:
            raise ScannerStopError("scanner_stop:missing_neon_confinement_class")
        if confinement_class == "private_non_repo":
            raise ScannerStopError("scanner_stop:confinement_non_repo_private_forbidden")
        if confinement_class == "private_repo_unscanned":
            raise ScannerStopError("scanner_stop:unscanned_private_repo")
        if confinement_class == "private_repo_scanned":
            if confinement and confinement["client"] == "bb" and bound_surface != "scanned_neon_executor":
                raise ScannerStopError("scanner_stop:legacy_scanned_executor_required")
            if not neon_scan_receipt_path:
                raise ScannerStopError("scanner_stop:missing_neon_scan_receipt")
    if neon_scan_receipt_path is not None:
        neon_scan_receipt_sha256 = _verify_neon_scan_receipt(
            neon_scan_receipt_path,
            expected_prompt_sha256=resolved_prompt_sha,
            expected_files_sha256=expected_files_sha256,
        )
    if required_scan is not None and required_scan != neon_scan_receipt_sha256:
        raise ScannerStopError("scanner_stop:bound_scan_receipt_mismatch")

    funes_injection_digest: str | None = None
    if funes_injection_path is not None:
        if lane != "shadow":
            raise ValueError(f"blinding_violation:funes_injection_forbidden_on_lane:{lane}")
        injection = load_regular_json_file(funes_injection_path, label="funes_injection")
        if not isinstance(injection, dict):
            raise ValueError("funes_injection_must_be_object")
        inj_receipt = verify_pre_reveal_injection(injection)
        funes_injection_digest = inj_receipt["injection_digest_sha256"]

    allowed_engines = PROVIDER_ALLOWED_DISPATCH_ENGINES.get(bound_provider)
    resolved_engine: str | None
    if dispatch_engine and dispatch_engine != "auto":
        if allowed_engines is None or dispatch_engine not in allowed_engines:
            raise ValueError(
                f"provider_engine_mismatch:provider={bound_provider}:engine={dispatch_engine}"
            )
        resolved_engine = dispatch_engine
    else:
        resolved_engine = PROVIDER_DEFAULT_DISPATCH_ENGINE.get(bound_provider)
        if require_dispatch_engine and resolved_engine is None:
            raise ValueError(f"unsupported_dispatch_provider:{bound_provider}")

    return {
        "schema_version": "elench.launch_binding.v1",
        "verified": True,
        "decision_digest_sha256": recomputed_digest,
        "policy_digest_sha256": live_policy_sha,
        "request_id": decision["request_id"],
        "work_key": decision["work_key"],
        "task_class": decision["task_class"],
        "role": decision["role"],
        "lane": lane,
        "bound_model_id": bound_model,
        "bound_effort": bound_effort,
        "bound_lab": bound_lab,
        "bound_provider": bound_provider,
        "bound_execution_surface": bound_surface,
        "resolved_dispatch_engine": resolved_engine,
        "time_budget_seconds": time_budget_s,
        "token_budget_max": token_budget,
        "confinement_class": confinement_class,
        "neon_scan_receipt_sha256": neon_scan_receipt_sha256,
        "funes_injection_digest_sha256": funes_injection_digest,
        "relaxes_tier1_review": False,
    }


def _assert_no_symlink_ancestors(dir_path: Path) -> None:
    """Refuse symlinked parent or ancestor directories along the launch log path."""
    abs_dir = dir_path if dir_path.is_absolute() else (Path.cwd() / dir_path)
    candidates = [abs_dir, *abs_dir.parents]
    # On macOS top-level /var, /tmp, /etc are OS symlinks into /private; check everything below.
    darwin_roots = frozenset({Path("/"), Path("/var"), Path("/tmp"), Path("/etc")})
    for comp in candidates:
        if comp == Path("/"):
            continue
        if sys.platform == "darwin" and comp in darwin_roots:
            continue
        try:
            st = os.lstat(comp)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ReceiptWriteError(f"cannot_stat_launch_log_dir:{comp}:{exc}") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ReceiptWriteError(f"launch_log_dir_not_real_directory:{comp}")


def _ensure_private_dir(dir_path: Path) -> None:
    # Refuse symlinked parent or ancestor directories and create missing directories with 0700.
    _assert_no_symlink_ancestors(dir_path)
    if not dir_path.exists():
        try:
            dir_path.mkdir(parents=True, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ReceiptWriteError(f"cannot_create_launch_log_dir:{dir_path}:{exc}") from exc
        _assert_no_symlink_ancestors(dir_path)


def emit_launch_receipt(
    *,
    binding: Mapping[str, Any],
    log_path: str | Path,
    exit_code: int,
    elapsed_s: float,
    observed_model_id: str | None = None,
    observed_effort: str | None = None,
    observed_tokens: int | None = None,
    head_sha: str | None = None,
    repo_id: int | None = None,
    pr_number: int | None = None,
    review_round: int | None = None,
    recorded_utc: str | None = None,
) -> dict[str, Any]:
    """Build and atomically append a verified elench.launch_receipt.v1 JSONL record."""
    if not isinstance(binding, Mapping) or binding.get("schema_version") != "elench.launch_binding.v1":
        raise ValueError("invalid_launch_binding_object")
    if binding.get("relaxes_tier1_review") is not False:
        raise ValueError("relaxes_tier1_review_must_be_false")

    lane = binding.get("lane")
    if lane not in ALLOWED_LANES:
        raise ValueError(f"invalid_elench_lane:{lane!r}")
    decision_digest = binding.get("decision_digest_sha256")
    policy_digest = binding.get("policy_digest_sha256")
    if not isinstance(decision_digest, str) or not SHA256_HEX_RE.fullmatch(decision_digest):
        raise ValueError("invalid_binding_decision_digest")
    if not isinstance(policy_digest, str) or not SHA256_HEX_RE.fullmatch(policy_digest):
        raise ValueError("invalid_binding_policy_digest")

    funes_digest = binding.get("funes_injection_digest_sha256")
    if funes_digest is not None:
        if lane != "shadow":
            raise ValueError(f"blinding_violation:funes_receipt_digest_on_lane:{lane}")
        if not isinstance(funes_digest, str) or not SHA256_HEX_RE.fullmatch(funes_digest):
            raise ValueError("invalid_funes_injection_digest")

    neon_scan_sha = binding.get("neon_scan_receipt_sha256")
    if neon_scan_sha is not None and (
        not isinstance(neon_scan_sha, str) or not SHA256_HEX_RE.fullmatch(neon_scan_sha)
    ):
        raise ValueError("invalid_neon_scan_receipt_sha256")

    bound_model_id = binding.get("bound_model_id")
    bound_effort = binding.get("bound_effort")
    if not isinstance(bound_model_id, str) or not bound_model_id:
        raise ValueError("invalid_bound_model_id")
    if not isinstance(bound_effort, str) or not bound_effort:
        raise ValueError("invalid_bound_effort")

    time_budget_s = _require_pos_int(binding.get("time_budget_seconds"), "time_budget_seconds")
    token_budget = _require_pos_int(binding.get("token_budget_max"), "token_budget_max")
    elapsed_val = round(_require_nonneg_finite(elapsed_s, "elapsed_s"), 3)
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        raise ValueError(f"invalid_exit_code:{exit_code!r}")

    obs_tokens: int | None = None
    if observed_tokens is not None:
        if isinstance(observed_tokens, bool) or not isinstance(observed_tokens, int) or observed_tokens < 0:
            raise ValueError(f"invalid_observed_tokens:{observed_tokens!r}")
        obs_tokens = observed_tokens

    clean_head: str | None = None
    if head_sha:
        if not isinstance(head_sha, str) or not COMMIT_SHA_RE.fullmatch(head_sha):
            raise ValueError(f"invalid_head_sha:{head_sha!r}")
        clean_head = head_sha

    clean_repo_id = _require_pos_int(repo_id, "repo_id") if repo_id is not None else None
    clean_pr = _require_pos_int(pr_number, "pr_number") if pr_number is not None else None
    clean_round = _require_pos_int(review_round, "review_round") if review_round is not None else None

    obs_model = observed_model_id.strip() if isinstance(observed_model_id, str) and observed_model_id.strip() else "unknown"
    obs_effort = observed_effort.strip() if isinstance(observed_effort, str) and observed_effort.strip() else "unknown"

    if (obs_model != "unknown" and obs_model != bound_model_id) or (
        obs_effort != "unknown" and obs_effort != bound_effort
    ):
        binding_match: bool | None = False
    elif obs_model == bound_model_id and obs_effort == bound_effort:
        binding_match = True
    else:
        binding_match = None
    budget_exceeded = bool(elapsed_val > time_budget_s or (obs_tokens is not None and obs_tokens > token_budget))

    ts = recorded_utc if recorded_utc is not None else format_utc(datetime.now(timezone.utc))
    parse_utc(ts)

    record = {
        "schema_version": "elench.launch_receipt.v1",
        "recorded_utc": ts,
        "decision_digest_sha256": decision_digest,
        "policy_digest_sha256": policy_digest,
        "work_key": str(binding["work_key"]),
        "task_class": str(binding["task_class"]),
        "role": str(binding["role"]),
        "lane": lane,
        "head_sha": clean_head,
        "repo_id": clean_repo_id,
        "pr_number": clean_pr,
        "review_round": clean_round,
        "bound_model_id": bound_model_id,
        "bound_effort": bound_effort,
        "observed_model_id": obs_model,
        "observed_effort": obs_effort,
        "binding_match": binding_match,
        "elapsed_s": elapsed_val,
        "observed_tokens": obs_tokens,
        "time_budget_s": time_budget_s,
        "token_budget": token_budget,
        "budget_enforcement": "advisory",
        "budget_exceeded": budget_exceeded,
        "exit_code": exit_code,
        "funes_injection_digest_sha256": funes_digest,
        "neon_scan_receipt_sha256": neon_scan_sha,
        "relaxes_tier1_review": False,
    }
    encoded_line = (canonical_json(record) + "\n").encode("utf-8")

    target = Path(log_path)
    _ensure_private_dir(target.parent)
    lock_target = Path(f"{target}.lock")
    open_flags = os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    rw_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)

    lock_fd = -1
    data_fd = -1
    try:
        try:
            lock_fd = os.open(str(lock_target), open_flags, 0o600)
        except OSError as exc:
            raise ReceiptWriteError(f"cannot_open_launch_lock:{lock_target}:{exc}") from exc
        lock_st = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_st.st_mode):
            raise ReceiptWriteError(f"launch_lock_not_regular:{lock_target}")
        if stat.S_IMODE(lock_st.st_mode) & 0o077:
            os.fchmod(lock_fd, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        try:
            data_fd = os.open(str(target), rw_flags, 0o600)
        except OSError as exc:
            raise ReceiptWriteError(f"cannot_open_launch_log:{target}:{exc}") from exc
        st = os.fstat(data_fd)
        if not stat.S_ISREG(st.st_mode):
            raise ReceiptWriteError(f"launch_log_not_regular:{target}")
        if stat.S_IMODE(st.st_mode) & 0o077:
            os.fchmod(data_fd, 0o600)
        if st.st_size > 0:
            os.lseek(data_fd, -1, os.SEEK_END)
            if os.read(data_fd, 1) != b"\n":
                raise ReceiptWriteError(f"torn_tail_in_launch_log:{target}")
        os.lseek(data_fd, 0, os.SEEK_END)
        written = 0
        view = memoryview(encoded_line)
        while written < len(encoded_line):
            n = os.write(data_fd, view[written:])
            if n <= 0:
                raise ReceiptWriteError(f"short_write_launch_log:{target}")
            written += n
        os.fsync(data_fd)
    except ReceiptWriteError:
        raise
    except OSError as exc:
        raise ReceiptWriteError(f"launch_log_io_error:{target}:{exc}") from exc
    finally:
        if data_fd >= 0:
            os.close(data_fd)
        if lock_fd >= 0:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)

    return record


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="elench launch",
        description="Fail-closed Elench Wave 4 launch binding verification and atomic receipt emission.",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="launch_command", required=True)

    p_verify = sub.add_parser(
        "verify",
        help="Verify a routing decision, digest, pinned policy, confinement, and blinding invariants.",
        allow_abbrev=False,
    )
    p_verify.add_argument("--decision", required=True, help="Path to elench.routing_decision.v1 JSON.")
    p_verify.add_argument("--digest", required=True, help="Expected 64-hex decision_digest_sha256.")
    p_verify.add_argument(
        "--policy",
        default=str(DEFAULT_POLICY_PATH),
        help="Path to pinned fleet-policy.yaml (default: repo config/fleet-policy.yaml).",
    )
    p_verify.add_argument(
        "--lane",
        default="primary",
        choices=sorted(ALLOWED_LANES),
        help="Execution lane: primary, shadow, or tier1_review (default: primary).",
    )
    p_verify.add_argument("--shadow-funes", default=None, help="Optional funes.lesson_injection.v1 JSON (shadow lane only).")
    p_verify.add_argument("--confinement", default=None, help="Optional confinement class.")
    p_verify.add_argument("--neon-scan-receipt", default=None, help="Optional NeonInputScanReceipt JSON for private Neon.")
    p_verify.add_argument("--prompt-sha256", default=None, help="Optional expected prompt SHA-256 for scan receipt binding.")
    p_verify.add_argument("--prompt-file", default=None, help="Optional regular non-symlink prompt file hashed for scan receipt binding.")
    p_verify.add_argument("--files-sha256", default=None, help="Optional expected files SHA-256 for scan receipt binding.")
    p_verify.add_argument("--explicit-model", default=None, help="Optional caller --model override to verify against binding.")
    p_verify.add_argument("--explicit-effort", default=None, help="Optional caller --reasoning-effort override to verify.")
    p_verify.add_argument("--explicit-role", default=None, help="Optional caller --role to verify against decision role.")
    p_verify.add_argument("--dispatch-engine", default=None, help="Optional caller --to/--engine to verify.")
    p_verify.add_argument(
        "--require-dispatch-engine",
        action="store_true",
        help="Fail closed if bound provider has no native dispatch.sh CLI engine.",
    )

    p_rcpt = sub.add_parser(
        "receipt",
        help="Atomically append an elench.launch_receipt.v1 JSONL record.",
        allow_abbrev=False,
    )
    p_rcpt.add_argument("--binding-json", required=True, help="Verified elench.launch_binding.v1 JSON string.")
    p_rcpt.add_argument("--log", required=True, help="Destination JSONL launch receipt path.")
    p_rcpt.add_argument("--exit-code", required=True, type=int, help="Process exit code.")
    p_rcpt.add_argument("--elapsed-s", required=True, type=float, help="Elapsed wall-clock seconds.")
    p_rcpt.add_argument("--observed-model", default=None, help="Observed model identifier.")
    p_rcpt.add_argument("--observed-effort", default=None, help="Observed reasoning effort.")
    p_rcpt.add_argument("--observed-tokens", default=None, type=int, help="Observed total token count.")
    p_rcpt.add_argument("--head-sha", default=None, help="Optional 40-hex commit SHA.")
    p_rcpt.add_argument("--repo-id", default=None, type=int, help="Optional immutable GitHub repo_id.")
    p_rcpt.add_argument("--pr-number", default=None, type=int, help="Optional PR number.")
    p_rcpt.add_argument("--review-round", default=None, type=int, help="Optional review round number.")
    p_rcpt.add_argument("--recorded-utc", default=None, help="Optional Z-terminated UTC timestamp.")

    return parser


def run_launch_cli(argv: Sequence[str]) -> int:
    """CLI entry point for `elench launch {verify, receipt}`."""
    parser = _build_parser()
    try:
        ns = parser.parse_args(list(argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2

    try:
        if ns.launch_command == "verify":
            binding = verify_launch_binding(
                decision_path=ns.decision,
                expected_digest=ns.digest,
                policy_path=ns.policy,
                lane=ns.lane,
                funes_injection_path=ns.shadow_funes,
                confinement_class=ns.confinement,
                neon_scan_receipt_path=ns.neon_scan_receipt,
                expected_prompt_sha256=ns.prompt_sha256,
                prompt_file_path=ns.prompt_file,
                expected_files_sha256=ns.files_sha256,
                explicit_model=ns.explicit_model or None,
                explicit_effort=ns.explicit_effort or None,
                explicit_role=ns.explicit_role or None,
                dispatch_engine=ns.dispatch_engine or None,
                require_dispatch_engine=ns.require_dispatch_engine,
            )
            print(json.dumps(binding, indent=2, sort_keys=True, allow_nan=False))
            return 0
        if ns.launch_command == "receipt":
            try:
                binding_obj = json.loads(
                    ns.binding_json,
                    parse_constant=_reject_nonfinite_json,
                    object_pairs_hook=_reject_duplicate_json_keys,
                )
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid_binding_json:{exc}") from exc
            receipt = emit_launch_receipt(
                binding=binding_obj,
                log_path=ns.log,
                exit_code=ns.exit_code,
                elapsed_s=ns.elapsed_s,
                observed_model_id=ns.observed_model,
                observed_effort=ns.observed_effort,
                observed_tokens=ns.observed_tokens,
                head_sha=ns.head_sha or None,
                repo_id=ns.repo_id,
                pr_number=ns.pr_number,
                review_round=ns.review_round,
                recorded_utc=ns.recorded_utc,
            )
            print(json.dumps(receipt, sort_keys=True, allow_nan=False))
            return 0
        print(f"error: unknown_launch_command:{ns.launch_command}", file=sys.stderr)
        return 2
    except ScannerStopError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except ReceiptWriteError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except (ValueError, KeyError, TypeError, jsonschema.ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: internal_error:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(run_launch_cli(sys.argv[1:]))
