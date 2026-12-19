"""Offline deterministic CLI for Elench Rev 2 routing, shadow sealing, posteriors, and review reform.

Exit codes:
  0 - Success (including valid RoutingDecision with decision_status="hold")
  2 - Usage, I/O, JSON parse, schema validation, or contract/invariant failure
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any, Sequence

import jsonschema

from .adapters import AlephrankAdapter, BalvedaAdapter
from .engine import (
    evaluate_graduation,
    evaluate_review_reform,
    format_route_preview_markdown,
    ingest_shadow_record,
    ingest_transfer_result,
    init_posterior_state,
    route_request,
    seal_prediction,
    sha256_regular_policy_file,
    validate_def,
    verify_shadow_record,
)

REVIEW_EVAL_REQUIRED_KEYS = frozenset({"work_key", "head_sha", "criteria", "rounds"})
REVIEW_EVAL_OPTIONAL_KEYS = frozenset({
    "dispatch_receipt_join_present",
    "escaped_defect_join_present",
})
REVIEW_EVAL_ALLOWED_KEYS = REVIEW_EVAL_REQUIRED_KEYS | REVIEW_EVAL_OPTIONAL_KEYS


def _reject_nonfinite(token: str) -> Any:
    raise ValueError(f"non_finite_number:{token}")


def _load_json(path_str: str) -> Any:
    path = Path(path_str)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot_read_file:{path_str}:{exc}") from exc
    try:
        return json.loads(text, parse_constant=_reject_nonfinite)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid_json:{path_str}:{exc}") from exc


def _dump_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, allow_nan=False)


def _sha256_regular_file(path_str: str) -> str:
    """Compute SHA-256 of a regular non-symlink policy file fail-closed without blocking on FIFOs."""
    return sha256_regular_policy_file(path_str)


def _cmd_route(args: argparse.Namespace) -> int:
    if not args.preview:
        raise ValueError("live_route_execution_unsupported:pass_--preview")
    req = _load_json(args.request)
    if not isinstance(req, dict):
        raise ValueError("routing_request_must_be_object")
    policy_verified = False
    if args.policy_file is not None:
        digest = _sha256_regular_file(args.policy_file)
        existing = req.get("policy_digest_sha256")
        if existing is not None and existing != digest:
            raise ValueError(
                f"policy_digest_mismatch:request={existing}:policy_file={digest}"
            )
        req["policy_digest_sha256"] = digest
        policy_verified = True
    if args.calibration_state is not None:
        pst = _load_json(args.calibration_state)
        validate_def(pst, "PosteriorState")
        pair_key = (
            pst["specialist_model_id"],
            pst["specialist_effort"],
            pst["shadow_model_id"],
            pst["shadow_effort"],
            pst["task_class"],
        )
        raw_posteriors = req.get("pair_posteriors")
        if raw_posteriors is None:
            existing_posteriors: list[Any] = []
        elif isinstance(raw_posteriors, list):
            existing_posteriors = list(raw_posteriors)
        else:
            raise ValueError("pair_posteriors_must_be_list")
        filtered = [
            p
            for p in existing_posteriors
            if not (
                isinstance(p, dict)
                and (
                    p.get("specialist_model_id"),
                    p.get("specialist_effort"),
                    p.get("shadow_model_id"),
                    p.get("shadow_effort"),
                    p.get("task_class"),
                )
                == pair_key
            )
        ]
        filtered.append(pst)
        req["pair_posteriors"] = filtered
    if args.balveda is not None:
        balveda_bundle = _load_json(args.balveda)
        req = BalvedaAdapter.apply_balveda_overlay(req, balveda_bundle)
    if args.alephrank is not None:
        alephrank_src = _load_json(args.alephrank)
        req = AlephrankAdapter.apply_alephrank_overlay(req, alephrank_src)

    decision = route_request(req, policy_digest_verified=policy_verified)
    if args.markdown:
        print(format_route_preview_markdown(decision))
    else:
        print(_dump_json(decision))
    return 0


def _cmd_shadow_seal(args: argparse.Namespace) -> int:
    pred = _load_json(args.prediction)
    sealed = seal_prediction(pred, sealed_utc=args.sealed_utc)
    print(_dump_json(sealed))
    return 0


def _cmd_shadow_verify(args: argparse.Namespace) -> int:
    record = _load_json(args.record)
    receipt = verify_shadow_record(record)
    print(_dump_json(receipt))
    return 0


def _cmd_posterior_init(args: argparse.Namespace) -> int:
    state = init_posterior_state(
        specialist_model_id=args.specialist,
        specialist_effort=args.specialist_effort,
        shadow_model_id=args.shadow,
        shadow_effort=args.shadow_effort,
        task_class=args.task_class,
        risk_tier=args.risk_tier,
        pilot_records_verified=args.pilot_records,
    )
    print(_dump_json(state))
    return 0


def _cmd_posterior_ingest(args: argparse.Namespace) -> int:
    state = _load_json(args.state)
    record = _load_json(args.record)
    updated = ingest_shadow_record(state, record)
    print(_dump_json(updated))
    return 0


def _cmd_posterior_transfer(args: argparse.Namespace) -> int:
    state = _load_json(args.state)
    result = _load_json(args.result)
    updated = ingest_transfer_result(state, result)
    print(_dump_json(updated))
    return 0


def _cmd_posterior_status(args: argparse.Namespace) -> int:
    state = _load_json(args.state)
    validate_def(state, "PosteriorState")
    grad = evaluate_graduation(state)
    status = {
        "schema_version": state["schema_version"],
        "specialist_model_id": state["specialist_model_id"],
        "specialist_effort": state["specialist_effort"],
        "shadow_model_id": state["shadow_model_id"],
        "shadow_effort": state["shadow_effort"],
        "task_class": state["task_class"],
        "risk_tier": state["risk_tier"],
        "pilot_records_verified": state["pilot_records_verified"],
        "n_sealed_comparisons": state["n_sealed_comparisons"],
        "n_transfer_results": len(state["transfer_results"]),
        "alpha_agree": state["alpha_agree"],
        "beta_agree": state["beta_agree"],
        "alpha_transfer": state["alpha_transfer"],
        "beta_transfer": state["beta_transfer"],
        "shadow_unique_catches_total": state["shadow_unique_catches_total"],
        "elench_metrics_escape_regression": state["elench_metrics_escape_regression"],
        "graduation": grad,
    }
    print(_dump_json(status))
    return 0


def _cmd_review_eval(args: argparse.Namespace) -> int:
    payload = _load_json(args.input)
    if not isinstance(payload, dict):
        raise ValueError("review_eval_input_must_be_object")
    keys = set(payload.keys())
    unknown = keys - REVIEW_EVAL_ALLOWED_KEYS
    if unknown:
        raise ValueError(f"review_eval_unknown_fields:{','.join(sorted(unknown))}")
    missing = REVIEW_EVAL_REQUIRED_KEYS - keys
    if missing:
        raise ValueError(f"review_eval_missing_fields:{','.join(sorted(missing))}")

    result = evaluate_review_reform(
        work_key=payload["work_key"],
        head_sha=payload["head_sha"],
        criteria=payload["criteria"],
        rounds=payload["rounds"],
        dispatch_receipt_join_present=payload.get("dispatch_receipt_join_present", True),
        escaped_defect_join_present=payload.get("escaped_defect_join_present", True),
    )
    print(_dump_json(result))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the strict allow_abbrev=False Elench CLI parser."""
    parser = argparse.ArgumentParser(
        prog="elench",
        description="Elench Rev 2 dynamic Bayesian routing, shadow-calibration, and review-reform CLI.",
        allow_abbrev=False,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # elench route
    p_route = subparsers.add_parser(
        "route",
        help="Evaluate a routing request (offline, zero-spend) with optional Balveda/Alephrank overlays.",
        allow_abbrev=False,
    )
    p_route.add_argument("--request", required=True, help="Path to elench.routing_request.v1 JSON.")
    p_route.add_argument(
        "--preview",
        action="store_true",
        help="Required no-spend preview flag (live execution is unsupported until promoted).",
    )
    p_route.add_argument(
        "--balveda",
        default=None,
        help="Optional path to staged Balveda headroom bundle JSON ({balveda_view, providers}).",
    )
    p_route.add_argument(
        "--alephrank",
        default=None,
        help="Optional path to Alephrank agmodb.decision-packet.v1 or snapshot JSON.",
    )
    p_route.add_argument(
        "--calibration-state",
        default=None,
        help="Optional path to elench.posterior_state.v1 JSON (e.g., config/elench-calibration-state.json).",
    )
    p_route.add_argument(
        "--policy-file",
        default=None,
        help="Optional path to immutable fleet-policy.yaml; binds or verifies exact SHA-256 fail-closed.",
    )
    fmt_group = p_route.add_mutually_exclusive_group()
    fmt_group.add_argument("--json", action="store_true", help="Emit canonical JSON (default).")
    fmt_group.add_argument("--markdown", action="store_true", help="Emit Markdown preview summary.")
    p_route.set_defaults(func=_cmd_route)

    # elench shadow {seal, verify}
    p_shadow = subparsers.add_parser(
        "shadow",
        help="Seal pre-reveal shadow predictions or verify shadow comparison records.",
        allow_abbrev=False,
    )
    shadow_sub = p_shadow.add_subparsers(dest="shadow_command", required=True)

    p_seal = shadow_sub.add_parser(
        "seal",
        help="Cryptographically seal a PreRevealPrediction JSON payload.",
        allow_abbrev=False,
    )
    p_seal.add_argument("--prediction", required=True, help="Path to PreRevealPrediction JSON.")
    p_seal.add_argument(
        "--sealed-utc",
        default=None,
        help="Explicit Z-terminated UTC timestamp (defaults to current UTC time).",
    )
    p_seal.set_defaults(func=_cmd_shadow_seal)

    p_verify = shadow_sub.add_parser(
        "verify",
        help="Fail-closed verification of an elench.shadow_record.v1 JSON file.",
        allow_abbrev=False,
    )
    p_verify.add_argument("--record", required=True, help="Path to elench.shadow_record.v1 JSON.")
    p_verify.set_defaults(func=_cmd_shadow_verify)

    # elench posterior {init, ingest, transfer, status}
    p_post = subparsers.add_parser(
        "posterior",
        help="Initialize, update, and inspect Elench calibration posteriors and graduation gates.",
        allow_abbrev=False,
    )
    post_sub = p_post.add_subparsers(dest="posterior_command", required=True)

    p_init = post_sub.add_parser(
        "init",
        help="Initialize a fresh elench.posterior_state.v1 JSON.",
        allow_abbrev=False,
    )
    p_init.add_argument("--specialist", required=True, help="Specialist model ID.")
    p_init.add_argument("--specialist-effort", required=True, help="Specialist effort tier.")
    p_init.add_argument("--shadow", required=True, help="Cross-lab shadow model ID.")
    p_init.add_argument("--shadow-effort", required=True, help="Shadow effort tier.")
    p_init.add_argument("--task-class", required=True, help="Task class identifier.")
    p_init.add_argument(
        "--risk-tier",
        default="standard",
        choices=("routine", "standard", "high_stakes"),
        help="Risk tier (default: standard).",
    )
    p_init.add_argument(
        "--pilot-records",
        type=int,
        default=0,
        help="Verified pilot shadow record count (default: 0).",
    )
    p_init.set_defaults(func=_cmd_posterior_init)

    p_ingest = post_sub.add_parser(
        "ingest",
        help="Ingest a verified shadow record into PosteriorState.",
        allow_abbrev=False,
    )
    p_ingest.add_argument("--state", required=True, help="Path to elench.posterior_state.v1 JSON.")
    p_ingest.add_argument("--record", required=True, help="Path to elench.shadow_record.v1 JSON.")
    p_ingest.set_defaults(func=_cmd_posterior_ingest)

    p_transfer = post_sub.add_parser(
        "transfer",
        help="Ingest an unseen held-out TransferTestResult into PosteriorState.",
        allow_abbrev=False,
    )
    p_transfer.add_argument("--state", required=True, help="Path to elench.posterior_state.v1 JSON.")
    p_transfer.add_argument("--result", required=True, help="Path to TransferTestResult JSON.")
    p_transfer.set_defaults(func=_cmd_posterior_transfer)

    p_status = post_sub.add_parser(
        "status",
        help="Re-evaluate and report graduation gate status for a PosteriorState JSON.",
        allow_abbrev=False,
    )
    p_status.add_argument("--state", required=True, help="Path to elench.posterior_state.v1 JSON.")
    p_status.set_defaults(func=_cmd_posterior_status)

    # elench review-eval
    p_rev = subparsers.add_parser(
        "review-eval",
        help="Evaluate mk-dtb2x.2 three-outcome completion criteria & livelock stop rule.",
        allow_abbrev=False,
    )
    p_rev.add_argument("--input", required=True, help="Path to review-eval input JSON.")
    p_rev.set_defaults(func=_cmd_review_eval)

    # elench baseline (lazy delegation to Track A elench.baseline.run_baseline_cli)
    subparsers.add_parser(
        "baseline",
        help="Prospective baseline collector commands (delegated to elench.baseline).",
        add_help=False,
        allow_abbrev=False,
    )

    # elench funes (lazy delegation to interim Funes lesson registry & pre-reveal injector)
    subparsers.add_parser(
        "funes",
        help="Interim Funes lesson intake registry & pre-reveal checklist injector (mk-f313 compatible).",
        add_help=False,
        allow_abbrev=False,
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning POSIX exit code (0 success, 2 error)."""
    args_list = list(sys.argv[1:] if argv is None else argv)

    # Seamless lazy delegation to Track A baseline and interim Funes subcommands.
    if args_list and args_list[0] == "baseline":
        try:
            from .baseline import run_baseline_cli
        except ImportError as exc:
            print(f"error: baseline_module_unavailable: {exc}", file=sys.stderr)
            return 2
        return int(run_baseline_cli(args_list[1:]))

    if args_list and args_list[0] == "funes":
        try:
            from .funes import run_funes_cli
        except ImportError as exc:
            print(f"error: funes_module_unavailable: {exc}", file=sys.stderr)
            return 2
        return int(run_funes_cli(args_list[1:]))

    parser = build_parser()
    try:
        ns = parser.parse_args(args_list)
    except SystemExit as exc:
        code = exc.code
        return 0 if code == 0 else 2

    try:
        return int(ns.func(ns))
    except (ValueError, KeyError, TypeError, jsonschema.ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: internal_error:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 2
