"""Pure-Python Elench Rev 2 dynamic Bayesian routing, shadow-calibration, and review-reform engine.

Implements and validates the complete Rev 2 wire contract specified in
config/elench-routing-contract.schema.json.

Zero network calls, zero live host mutations, zero credentials, zero forbidden GPT-6.2 usage.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType
from typing import Any, Mapping

import jsonschema

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "config" / "elench-routing-contract.schema.json"
SCHEMA: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)

_DEF_VALIDATORS: dict[str, jsonschema.Draft202012Validator] = {}


def _load_model_catalog():
    catalog_path = Path(__file__).resolve().parents[1] / "model_catalog.py"
    spec = importlib.util.spec_from_file_location("model_catalog", catalog_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("model_catalog.py unavailable")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MODEL_CATALOG = _load_model_catalog()


def validate_wire(obj: Any) -> None:
    """Validate an object against the top-level Elench Rev 2 schema bundle."""
    VALIDATOR.validate(obj)


def validate_def(obj: Any, def_name: str) -> None:
    """Validate an object strictly against a specific $defs entry in schema.json."""
    validator = _DEF_VALIDATORS.get(def_name)
    if validator is None:
        if def_name not in SCHEMA.get("$defs", {}):
            raise ValueError(f"unknown_schema_def:{def_name}")
        subschema = {"$ref": f"#/$defs/{def_name}", "$defs": SCHEMA["$defs"]}
        validator = jsonschema.Draft202012Validator(subschema)
        _DEF_VALIDATORS[def_name] = validator
    validator.validate(obj)


# Elench-owned surface-policy rules: maps backend/provider to allowed execution surfaces.
# Model membership, lab, provider/backend, and forbidden status come from scripts/model_catalog.py.
PROVIDER_ALLOWED_SURFACES: Mapping[str, frozenset[str]] = MappingProxyType({
    "claude": frozenset({"native_t3_claude", "balveda_pooled_claude"}),
    "codex": frozenset({"native_t3_codex", "balveda_pooled_codex"}),
    "google_neon": frozenset({"native_t3_antigravity_neon", "scanned_neon_executor"}),
    "kimi": frozenset({"cli_kimi"}),
})


def _build_model_registry() -> Mapping[str, Mapping[str, Any]]:
    registry: dict[str, Mapping[str, Any]] = {}
    for mid, info in _MODEL_CATALOG.active_models().items():
        provider = info.get("backend", "")
        lab = info.get("lab", "")
        surfaces = PROVIDER_ALLOWED_SURFACES.get(provider)
        if not lab or surfaces is None:
            continue
        registry[mid] = MappingProxyType({
            "lab": lab,
            "provider": provider,
            "allowed_surfaces": surfaces,
        })
    return MappingProxyType(registry)


# Canonical immutable approved model registry binding model_id -> (lab, provider, allowed_surfaces).
# No prefix-only resolution (mk-1x4u3 F2), and callers can never override lab/provider/surface or mutate registry entries.
MODEL_REGISTRY: Mapping[str, Mapping[str, Any]] = _build_model_registry()

APPROVED_SERVICE_IDS = frozenset(MODEL_REGISTRY.keys())

FORBIDDEN_MODEL_IDS: frozenset[str] = _MODEL_CATALOG.forbidden_models()
FORBIDDEN_GPT62_RE = re.compile(r"^gpt-6\.2($|[-._])", re.IGNORECASE)


def _is_forbidden_model(model_id: str) -> bool:
    return model_id in FORBIDDEN_MODEL_IDS or bool(FORBIDDEN_GPT62_RE.match(model_id))
UTC_TIMESTAMP_RE = re.compile(
    r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z\Z"
)

EFFORT_RANK: dict[str, int] = {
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

POLICY_EFFORT_FLOORS: dict[str, str] = {
    "foundational-invariants": "high",
    "difficult-verification": "high",
    "capability-failure": "high",
}

RISK_Z: dict[str, float] = {
    "routine": 0.25,
    "standard": 0.50,
    "high_stakes": 1.00,
}

RISK_TIME_BUDGET_SECONDS: dict[str, int] = {
    "routine": 300,
    "standard": 600,
    "high_stakes": 900,
}

DEFAULT_TOKEN_BUDGET_MAX = 8192

H_MIN = 0.25
H_GAMMA = 0.50
EFFICIENCY_WEIGHT = 0.05
DEFAULT_VOI_THRESHOLD = 0.06
PLACEHOLDER_POLICY_DIGEST = hashlib.sha256(b"policy-v1.5-ratified-2026-12-18").hexdigest()
# Only the exact ratified v1.7 policy grants parity. Keep pinned consumers on their old rules.
PARITY_POLICY_SHA256 = "e80848efe387606274aff652b33058a1dfefe300ac54126346422b7e3b7a0d44"
NATIVE_T3_SURFACES = frozenset({"native_t3_antigravity_neon", "native_t3_codex", "native_t3_claude"})


def _is_finite_number(val: Any) -> bool:
    """Return True iff val is an int/float (not bool) and mathematically finite."""
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def canonical_model_spec(model_id: str) -> Mapping[str, Any] | None:
    """Return the immutable canonical registry entry for an approved model_id, or None."""
    return MODEL_REGISTRY.get(model_id)


DEFAULT_MAX_REGULAR_FILE_BYTES = 16 * 1024 * 1024


def _reject_nonfinite_json(token: str) -> Any:
    raise ValueError(f"non_finite_number:{token}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate_json_key:{key}")
        out[key] = val
    return out


def read_regular_file_bytes(
    path_str: str | Path,
    *,
    label: str = "policy_file",
    max_bytes: int = DEFAULT_MAX_REGULAR_FILE_BYTES,
) -> bytes:
    """Read bounded raw bytes from a regular non-symlink file fail-closed without blocking on FIFOs."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError(f"invalid_max_bytes:{max_bytes!r}")
    raw_path = str(path_str)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(raw_path, flags)
    except OSError as exc:
        raise ValueError(f"cannot_open_{label}:{raw_path}:{exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label}_not_regular:{raw_path}")
        if st.st_size > max_bytes:
            raise ValueError(f"{label}_too_large:{raw_path}:size={st.st_size}:max={max_bytes}")
        chunks: list[bytes] = []
        total = 0
        with os.fdopen(fd, "rb", closefd=False) as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"{label}_too_large:{raw_path}:max={max_bytes}")
                chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def load_regular_json_file(
    path_str: str | Path,
    *,
    label: str = "json_file",
    max_bytes: int = DEFAULT_MAX_REGULAR_FILE_BYTES,
) -> Any:
    """Read and parse a regular non-symlink UTF-8 JSON file, rejecting duplicate keys and non-finite numbers."""
    raw_bytes = read_regular_file_bytes(path_str, label=label, max_bytes=max_bytes)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"cannot_decode_{label}:{path_str}:{exc}") from exc
    try:
        return json.loads(
            text,
            parse_constant=_reject_nonfinite_json,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid_json:{path_str}:{exc}") from exc


def sha256_regular_policy_file(path_str: str | Path) -> str:
    """Compute SHA-256 of a caller-supplied regular non-symlink policy file fail-closed."""
    return hashlib.sha256(read_regular_file_bytes(path_str, label="policy_file")).hexdigest()


def route_request_with_policy_file(
    req: dict[str, Any],
    policy_file: str | Path,
) -> dict[str, Any]:
    """Cryptographically bind/verify policy_digest_sha256 against the caller-supplied policy file before routing."""
    if not isinstance(req, dict):
        raise ValueError("routing_request_must_be_object")
    digest = sha256_regular_policy_file(policy_file)
    bound = copy.deepcopy(req)
    existing = bound.get("policy_digest_sha256")
    if existing is not None and existing != digest:
        raise ValueError(
            f"policy_digest_mismatch:request={existing}:policy_file={digest}"
        )
    bound["policy_digest_sha256"] = digest
    return route_request(bound, policy_digest_verified=True)


def canonical_json(obj: Any) -> str:
    """Serialize to deterministic canonical JSON (sorted keys, compact separators, no NaN)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_canonical(obj: Any) -> str:
    """Return lowercase SHA-256 hex digest of canonical JSON representation."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def parse_utc(ts: str) -> datetime:
    """Parse a strict Z-terminated ISO-8601 UTC timestamp."""
    if not isinstance(ts, str) or not UTC_TIMESTAMP_RE.match(ts):
        raise ValueError(f"invalid_utc_timestamp:{ts!r}")
    return datetime.fromisoformat(ts[:-1] + "+00:00").astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as a canonical Z-terminated UTC string."""
    if dt.tzinfo is None:
        raise ValueError("naive_datetime_forbidden")
    utc_dt = dt.astimezone(timezone.utc)
    if utc_dt.microsecond:
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%f").rstrip("0") + "Z"
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def beta_stats(alpha: float, beta: float) -> tuple[float, float]:
    """Return (mean, std) of Beta(alpha, beta)."""
    if not (_is_finite_number(alpha) and _is_finite_number(beta)):
        raise ValueError("non_finite_beta_parameters")
    if alpha <= 0.0 or beta <= 0.0:
        raise ValueError("beta_parameters_must_be_positive")
    total = alpha + beta
    mean = alpha / total
    var = (alpha * beta) / ((total * total) * (total + 1.0))
    return mean, math.sqrt(var)


def prior_to_beta(prior: dict[str, Any]) -> tuple[float, float]:
    """Convert an AlephrankPrior dict into conjugate Beta(alpha0, beta0) parameters."""
    prov = prior["prior_provenance"]
    if not (
        _is_finite_number(prior["score"])
        and _is_finite_number(prior["confidence"])
        and _is_finite_number(prior["efficiency_norm"])
    ):
        raise ValueError("non_finite_prior_metric")
    if prov == "fallback_uninformative":
        return 2.0, 2.0
    mu0 = min(0.95, max(0.05, prior["score"] / 100.0))
    kappa_base = 2.0 + 6.0 * prior["confidence"]
    fresh_discount = 0.6 if prov == "snapshot_v2_stale" else 1.0
    kappa0 = kappa_base * fresh_discount
    return kappa0 * mu0, kappa0 * (1.0 - mu0)


def compute_required_effort(req: dict[str, Any]) -> str:
    """Compute effective effort floor from explicit request floor + non-exempt policy floors."""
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
    """Gate 1: Fail-closed Alephcore hold and offline_replay_only evaluation."""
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


def native_t3_parity(policy_digest: str, client: str | None, surface: str | None) -> bool:
    return policy_digest == PARITY_POLICY_SHA256 and client == "t3" and surface in NATIVE_T3_SURFACES


def _scan_passed(confinement: dict[str, Any]) -> bool:
    receipt = confinement.get("input_scan_receipt")
    if receipt is None:
        return False
    try:
        parse_utc(receipt["scanned_utc"])
    except ValueError:
        return False
    return (
        receipt["scanner"] == "installed_neon_executor_input_scan"
        and bool(receipt["scanner_version"].strip())
        and receipt["outcome"] == "pass"
        and not receipt["partial"]
        and receipt["prompt_sha256"] == confinement["prompt_sha256"]
        and receipt["files_sha256"] == confinement["files_sha256"]
    )


def evaluate_confinement(
    candidate: dict[str, Any],
    confinement: dict[str, Any],
    client: str,
    role: str,
    policy_digest: str = "",
) -> list[str]:
    """Gate 3: Apply private-copy restrictions and legacy Neon scan requirements."""
    reasons: list[str] = []
    data_class = confinement["data_classification"]
    copy_conf = confinement["copy_confinement"]

    if copy_conf["credential_access_allowed"]:
        reasons.append("credential_access_forbidden")

    reg = canonical_model_spec(candidate["model_id"])
    eff_provider = reg["provider"] if reg is not None else candidate["provider"]
    surface = candidate["execution_surface"]
    parity = native_t3_parity(policy_digest, client, surface)
    if not parity and eff_provider != "google_neon":
        return reasons
    if data_class in ("public_repo", "sanitized_interop"):
        return reasons

    if not parity:
        if data_class == "private_non_repo":
            return reasons + ["confinement_non_repo_private_forbidden"]
        if data_class == "private_repo_unscanned":
            return reasons + ["scanner_stop"]
        if client == "bb" and surface != "scanned_neon_executor":
            reasons.append("legacy_scanned_executor_required")
        elif surface not in PROVIDER_ALLOWED_SURFACES["google_neon"]:
            reasons.append("confinement_invalid_neon_surface")
        if not _scan_passed(confinement):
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
    """Gate 6: Live Balveda headroom, staleness, frozen, bound-identity, and overage check."""
    hr = candidate["headroom"]
    reasons: list[str] = []
    reg = canonical_model_spec(candidate["model_id"])
    eff_provider = reg["provider"] if reg is not None else candidate["provider"]

    numeric_fields = (
        hr.get("scale_points"),
        hr.get("raw_free_points"),
        hr.get("deductions_points"),
        hr.get("policy_floor_points"),
        hr.get("shadow_floor_points"),
    )
    if not all(_is_finite_number(v) for v in numeric_fields) or hr["scale_points"] <= 0:
        return None, ["headroom_invalid"]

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
    if not math.isfinite(age_s) or age_s < 0 or age_s > hr["max_stale_seconds"]:
        reasons.append("capacity_stale")

    if not hr["pooled_routing_active"] and hr["bound_identity_ready"] != "ready":
        reasons.append("bound_identity_exhausted")

    if eff_provider == "claude" and hr["extra_usage_policy"] != "rejected":
        reasons.append("claude_extra_usage_not_rejected")

    if (
        eff_provider == "codex"
        and hr["extra_usage_policy"] != "rejected"
        and not hr["bounded_subscription_exposure"]
    ):
        reasons.append("codex_unbounded_exposure")

    floor = hr["shadow_floor_points"] if role == "shadow" else hr["policy_floor_points"]
    if eff_provider == "google_neon" and client == "bb":
        floor = max(floor, 20.0)

    scale = hr["scale_points"]
    net_primary = hr["raw_free_points"] - hr["deductions_points"]
    if not math.isfinite(net_primary):
        return None, list(dict.fromkeys(reasons + ["headroom_invalid"]))
    if net_primary < floor:
        reasons.append("shadow_reserve_floor_unmet" if role == "shadow" else "headroom_below_floor")

    surplus_primary = max(0.0, min(1.0, (net_primary - floor) / max(1e-9, scale - floor)))
    surplus = surplus_primary

    if hr["accounting_mode"] == "dual_window_headroom_points":
        sec_raw = hr.get("secondary_window_raw_free_points")
        sec_ded = hr.get("secondary_window_deductions_points")
        if sec_raw is None or sec_ded is None:
            reasons.append("missing_secondary_window_headroom")
        elif not (_is_finite_number(sec_raw) and _is_finite_number(sec_ded)):
            return None, list(dict.fromkeys(reasons + ["headroom_invalid"]))
        else:
            net_sec = sec_raw - sec_ded
            if not math.isfinite(net_sec):
                return None, list(dict.fromkeys(reasons + ["headroom_invalid"]))
            if net_sec < floor:
                code = "shadow_reserve_floor_unmet" if role == "shadow" else "headroom_below_floor"
                if code not in reasons:
                    reasons.append(code)
            surplus_sec = max(0.0, min(1.0, (net_sec - floor) / max(1e-9, scale - floor)))
            surplus = min(surplus_primary, surplus_sec)

    if not math.isfinite(surplus):
        return None, list(dict.fromkeys(reasons + ["headroom_invalid"]))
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
    """Run Gates 2-7 fail-closed, then compute symmetric Bayesian utility ranking."""
    now_dt = parse_utc(req["now_utc"])
    z_risk = RISK_Z[req["risk_tier"]]
    ranked: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for cand in req["candidates"]:
        reasons: list[str] = []
        mid = cand["model_id"]
        effort = cand["effort"]
        reg = canonical_model_spec(mid)
        eff_lab = reg["lab"] if reg is not None else cand["lab"]
        eff_provider = reg["provider"] if reg is not None else cand["provider"]

        # Gate 2: Exact approved model ID, forbidden model deny-list, and canonical identity binding
        if _is_forbidden_model(mid):
            reasons.append("forbidden_model_gpt62")
        elif reg is None:
            reasons.append("unapproved_model_id")
        elif (
            cand["lab"] != reg["lab"]
            or cand["provider"] != reg["provider"]
            or cand["execution_surface"] not in reg["allowed_surfaces"]
        ):
            reasons.append("model_identity_mismatch")

        # Gate 4: Effort floor & selected-profile capability
        if effort not in cand["supported_efforts"]:
            reasons.append("effort_unsupported_on_profile")
        elif EFFORT_RANK[effort] < EFFORT_RANK[required_effort]:
            reasons.append("effort_floor_unmet")

        # Gate 5: Cross-lab independence (evaluated against canonical registry lab)
        if excluded_lab is not None and eff_lab == excluded_lab:
            reasons.append(
                "same_lab_shadow_forbidden"
                if role == "shadow"
                else "same_lab_reviewer_forbidden"
            )

        # Gate 7: Explicit authorization / pin preservation
        if enforce_explicit_pin:
            pin_model = req.get("explicit_required_model_id")
            pin_lab = req.get("explicit_required_lab")
            if pin_model is not None and mid != pin_model:
                reasons.append("excluded_by_explicit_pin")
            if pin_lab is not None and eff_lab != pin_lab:
                reasons.append("excluded_by_explicit_pin")

        # Gate 3: Confinement (evaluated against canonical registry provider)
        reasons.extend(evaluate_confinement(cand, confinement, req["client"], role, req["policy_digest_sha256"]))
        # Gate 6: Live headroom & reserve floor (rejects non-finite metrics fail-closed)
        surplus, hr_reasons = evaluate_headroom(cand, role, now_dt, req["client"])
        reasons.extend(hr_reasons)

        prior = cand["prior"]
        if not (
            _is_finite_number(prior["score"])
            and _is_finite_number(prior["confidence"])
            and _is_finite_number(prior["efficiency_norm"])
            and _is_finite_number(cand["local_successes"])
            and _is_finite_number(cand["local_failures"])
        ):
            reasons.append("candidate_metric_invalid")

        if reasons:
            excluded.append({
                "model_id": mid,
                "effort": effort,
                "role_evaluated": role,
                "reasons": list(dict.fromkeys(reasons)),
            })
            continue

        assert surplus is not None
        a0, b0 = prior_to_beta(prior)
        alpha = a0 + cand["local_successes"]
        beta = b0 + cand["local_failures"]
        p_hat, sigma = beta_stats(alpha, beta)
        h_mult = H_MIN + (1.0 - H_MIN) * (surplus ** H_GAMMA)
        eff_mod = 1.0 + EFFICIENCY_WEIGHT * prior["efficiency_norm"]
        utility = max(0.0, p_hat - z_risk * sigma) * h_mult * eff_mod

        net_points = cand["headroom"]["raw_free_points"] - cand["headroom"]["deductions_points"]
        if cand["headroom"]["accounting_mode"] == "dual_window_headroom_points":
            sec_net = (
                cand["headroom"]["secondary_window_raw_free_points"]
                - cand["headroom"]["secondary_window_deductions_points"]
            )
            net_points = min(net_points, sec_net)

        ranked.append({
            "rank": 0,
            "model_id": mid,
            "effort": effort,
            "lab": eff_lab,
            "provider": eff_provider,
            "execution_surface": cand["execution_surface"],
            "utility": round(utility, 8),
            "posterior_mean": round(p_hat, 8),
            "posterior_std": round(sigma, 8),
            "surplus_headroom_ratio": round(surplus, 8),
            "headroom_multiplier": round(h_mult, 8),
            "prior_provenance": cand["prior"]["prior_provenance"],
            "_eval_gap": cand["prior"]["in_next_discriminating_eval"],
            "_net_points": round(max(0.0, net_points), 4),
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


def compute_decision_digest(decision: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 over all launch-binding fields of a RoutingDecision."""
    exec_budget = decision.get("execution_budget")
    shadow_budget = decision.get("shadow_budget")
    pre_review = decision.get("pre_review")
    binding_payload = {
        "request_id": decision["request_id"],
        "work_key": decision["work_key"],
        "task_class": decision["task_class"],
        "role": decision["role"],
        "decision_status": decision["decision_status"],
        "required_effort": decision["required_effort"],
        "selected_model_id": decision["selected_model_id"],
        "selected_effort": decision["selected_effort"],
        "selected_lab": decision["selected_lab"],
        "selected_execution_surface": decision["selected_execution_surface"],
        "budget_snapshot_at_utc": (
            exec_budget["budget_snapshot_at_utc"] if isinstance(exec_budget, Mapping) else None
        ),
        "time_budget_seconds": (
            exec_budget["time_budget_seconds"] if isinstance(exec_budget, Mapping) else None
        ),
        "token_budget_max": (
            exec_budget["token_budget_max"] if isinstance(exec_budget, Mapping) else None
        ),
        "policy_digest_sha256": decision["policy_digest_sha256"],
        "policy_digest_verified": decision["policy_digest_verified"],
        "shadow_decision": decision["shadow_decision"],
        "shadow_model_id": decision["shadow_model_id"],
        "shadow_effort": decision["shadow_effort"],
        "shadow_lab": decision["shadow_lab"],
        "shadow_budget": shadow_budget,
        "pre_review_model_id": (
            pre_review["model_id"] if isinstance(pre_review, Mapping) else None
        ),
    }
    # Preserve the exact digest of decisions made before lane confinement was bound.
    if "launch_confinement" in decision:
        binding_payload["launch_confinement"] = decision["launch_confinement"]
    return sha256_canonical(binding_payload)


def _lane_confinement(context: dict[str, Any], surface: str) -> dict[str, str]:
    lane = {"data_classification": context["data_classification"], "execution_surface": surface}
    if context.get("input_scan_receipt") is not None:
        lane["scan_receipt_sha256"] = sha256_canonical(context["input_scan_receipt"])
    return lane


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
    shadow_surface: str | None = None,
    shadow_voi: float | None = None,
    shadow_skip_reason: str | None = None,
    shadow_budget: dict[str, Any] | None = None,
    pre_review: dict[str, Any] | None = None,
    policy_digest_verified: bool = False,
) -> dict[str, Any]:
    winner = ranked[0] if ranked else None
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
        "policy_digest_verified": policy_digest_verified,
        "decision_digest_sha256": "",
    }
    if winner and req["policy_digest_sha256"] == PARITY_POLICY_SHA256:
        decision["launch_confinement"] = {
            "client": req["client"],
            "primary": _lane_confinement(req["confinement"], winner["execution_surface"]),
        }
        if shadow_surface:
            decision["launch_confinement"]["shadow"] = _lane_confinement(
                req.get("shadow_confinement") or req["confinement"], shadow_surface
            )
    decision["decision_digest_sha256"] = compute_decision_digest(decision)
    validate_def(decision, "RoutingDecision")
    validate_wire(decision)
    return decision


def route_request(
    req: dict[str, Any],
    *,
    policy_digest_verified: bool = False,
) -> dict[str, Any]:
    """Execute all 7 fail-closed routing gates, dynamic Bayesian ranking, VoI shadow, and A/B pre-review.

    ``policy_digest_verified`` defaults to False and is only cryptographically attested
    when callers invoke ``route_request_with_policy_file`` or the CLI ``--policy-file`` option.
    """
    validate_def(req, "RoutingRequest")
    validate_wire(req)
    if "elapsed_seconds" in req and not _is_finite_number(req["elapsed_seconds"]):
        raise ValueError("non_finite_elapsed_seconds")
    if "shadow_voi_threshold" in req and not _is_finite_number(req["shadow_voi_threshold"]):
        raise ValueError("non_finite_shadow_voi_threshold")
    req_effort = compute_required_effort(req)
    role = req["role"]

    # Gate 1: Active holds & offline_replay_only guard
    hold_reason = check_active_holds(req)
    # A supplied scan binds the task, even when another candidate needs no scan.
    for context in (req["confinement"], req.get("shadow_confinement")):
        if context and context.get("input_scan_receipt") is not None and not _scan_passed(context):
            hold_reason = "scanner_stop"
            break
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
            policy_digest_verified=policy_digest_verified,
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
                policy_digest_verified=policy_digest_verified,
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
        if (
            req.get("explicit_required_model_id")
            or req.get("explicit_required_lab")
            or req.get("explicit_required_effort")
        ):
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
            policy_digest_verified=policy_digest_verified,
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
    shadow_surface = None
    shadow_voi = None
    shadow_skip_reason = None
    shadow_budget = None
    pre_review = None

    if role == "specialist":
        # mk-dtb2x.4 uncounted cross-lab pre-review prospective A/B arm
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

        # VoI shadow selection & conservative 25% shadow reserve floor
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
                    proximity = max(
                        0.15, 1.0 - abs(winner["posterior_mean"] - sc["posterior_mean"])
                    )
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
                    shadow_surface = best_shadow["execution_surface"]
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
        shadow_surface=shadow_surface,
        shadow_voi=shadow_voi,
        shadow_skip_reason=shadow_skip_reason,
        shadow_budget=shadow_budget,
        pre_review=pre_review,
        policy_digest_verified=policy_digest_verified,
    )


def seal_prediction(
    prediction_payload: dict[str, Any],
    *,
    sealed_utc: str | None = None,
) -> dict[str, Any]:
    """Cryptographically seal a pre-reveal shadow prediction using canonical JSON SHA-256."""
    validate_def(prediction_payload, "PreRevealPrediction")
    ts = sealed_utc if sealed_utc is not None else format_utc(datetime.now(timezone.utc))
    parse_utc(ts)
    payload_copy = copy.deepcopy(prediction_payload)
    return {
        "pre_reveal_prediction": payload_copy,
        "prediction_sha256": sha256_canonical(payload_copy),
        "sealed_utc": ts,
    }


def verify_shadow_record(record: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed validation of sealed pre-reveal shadow prediction & invariants."""
    validate_def(record, "ShadowRecord")
    validate_wire(record)

    spec_mid = record["specialist_model_id"]
    shad_mid = record["shadow_model_id"]
    if _is_forbidden_model(spec_mid) or _is_forbidden_model(shad_mid):
        raise ValueError("forbidden_model_gpt62")
    spec_reg = canonical_model_spec(spec_mid)
    shad_reg = canonical_model_spec(shad_mid)
    if spec_reg is None or shad_reg is None:
        raise ValueError("unapproved_model_id")
    if record["specialist_lab"] != spec_reg["lab"] or record["shadow_lab"] != shad_reg["lab"]:
        raise ValueError("model_identity_mismatch")
    if spec_reg["lab"] == shad_reg["lab"]:
        raise ValueError("same_lab_shadow_forbidden")
    if not _is_finite_number(record["agreement_score"]):
        raise ValueError("non_finite_agreement_score")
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

    return {
        "verified": True,
        "record_id": record["record_id"],
        "case_id": record["case_id"],
        "prediction_sha256": expected_hash,
        "sealed_utc": record["sealed_utc"],
        "specialist_revealed_utc": record["specialist_revealed_utc"],
        "specialist_lab": spec_reg["lab"],
        "shadow_lab": shad_reg["lab"],
        "shipping_path_mutated": False,
        "substitutes_for_tier1_review": False,
    }


def build_funes_lesson_handoff(
    *,
    shadow_record: dict[str, Any],
    symptom_signature: str,
    root_cause: str,
    repeatable_check: str,
    heldout_transfer_prompt: str,
    confinement_class: str = "sanitized_interop",
) -> dict[str, Any]:
    """Construct and validate a values-blind elench.lesson_handoff.v1 artifact for Funes."""
    verify_shadow_record(shadow_record)
    if confinement_class not in ("public_repo", "sanitized_interop"):
        raise ValueError(f"invalid_funes_confinement_class:{confinement_class!r}")
    if shadow_record["reserved_transfer_case_id"] == shadow_record["case_id"]:
        raise ValueError("transfer_case_not_heldout")

    handoff = {
        "schema_version": "elench.lesson_handoff.v1",
        "lesson_id": shadow_record["reusable_lesson_id"],
        "target_module": "Funes",
        "task_class": shadow_record["task_class"],
        "source_shadow_record_id": shadow_record["record_id"],
        "symptom_signature": symptom_signature,
        "root_cause": root_cause,
        "repeatable_check": repeatable_check,
        "heldout_transfer_case_id": shadow_record["reserved_transfer_case_id"],
        "heldout_transfer_prompt": heldout_transfer_prompt,
        "confinement_class": confinement_class,
        "sanitization_verified": True,
    }
    validate_def(handoff, "LessonHandoff")
    validate_wire(handoff)
    return handoff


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
    """Initialize a fresh uninformative Beta(1,1) posterior calibration state."""
    if _is_forbidden_model(specialist_model_id) or _is_forbidden_model(shadow_model_id):
        raise ValueError("forbidden_model_gpt62")
    spec_reg = canonical_model_spec(specialist_model_id)
    shad_reg = canonical_model_spec(shadow_model_id)
    if spec_reg is None or shad_reg is None:
        raise ValueError("unapproved_model_id")
    if specialist_model_id == shadow_model_id:
        raise ValueError("same_model_shadow_forbidden")
    if spec_reg["lab"] == shad_reg["lab"]:
        raise ValueError("same_lab_shadow_forbidden")
    if isinstance(pilot_records_verified, bool) or pilot_records_verified < 0:
        raise ValueError("invalid_pilot_records_verified")

    state: dict[str, Any] = {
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
    validate_def(state, "PosteriorState")
    validate_wire(state)
    return state


def ingest_shadow_record(state: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """Verify and ingest a sealed shadow comparison record into PosteriorState."""
    validate_def(state, "PosteriorState")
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
    used_transfer_ids = {r["transfer_case_id"] for r in state["transfer_results"]}
    if record["case_id"] in used_transfer_ids:
        raise ValueError("shadow_case_already_used_as_transfer")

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
    validate_def(nxt, "PosteriorState")
    validate_wire(nxt)
    return nxt


def ingest_transfer_result(state: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Verify and ingest an unseen held-out transfer test outcome into PosteriorState."""
    validate_def(state, "PosteriorState")
    if not isinstance(result, dict):
        raise ValueError("invalid_transfer_result")
    if not result.get("heldout_unseen"):
        raise ValueError("transfer_case_not_heldout")
    if result.get("transfer_case_id") == result.get("source_case_id"):
        raise ValueError("transfer_case_not_heldout")
    if result.get("transfer_case_id") in state["seen_case_ids"]:
        raise ValueError("transfer_case_not_heldout")
    validate_def(result, "TransferTestResult")
    parse_utc(result["observed_utc"])

    if any(r["transfer_case_id"] == result["transfer_case_id"] for r in state["transfer_results"]):
        raise ValueError("duplicate_transfer_case_id")

    nxt = copy.deepcopy(state)
    nxt["transfer_results"].append(copy.deepcopy(result))
    if result["passed"]:
        nxt["alpha_transfer"] = round(nxt["alpha_transfer"] + 1.0, 6)
    else:
        nxt["beta_transfer"] = round(nxt["beta_transfer"] + 1.0, 6)
    nxt["graduation"] = evaluate_graduation(nxt)
    validate_def(nxt, "PosteriorState")
    validate_wire(nxt)
    return nxt


def evaluate_graduation(state: dict[str, Any]) -> dict[str, Any]:
    """Evaluate all 6 deterministic graduation gates (G1-G6) on PosteriorState."""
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
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("criteria_must_be_non_empty")
    if not isinstance(rounds, list) or not rounds:
        raise ValueError("rounds_must_be_non_empty")
    if not isinstance(dispatch_receipt_join_present, bool) or not isinstance(
        escaped_defect_join_present, bool
    ):
        raise ValueError("join_flags_must_be_boolean")

    normalized_rounds: list[dict[str, Any]] = []
    for idx, r in enumerate(rounds, start=1):
        if not isinstance(r, dict):
            raise ValueError("invalid_round_entry")
        for field in ("p0_count", "p1_count", "p2_count", "p3_count"):
            val = r.get(field)
            if type(val) is not int or val < 0:
                raise ValueError(f"invalid_round_count:{field}")
        sf = r.get("safety_refusal", False)
        if type(sf) is not bool:
            raise ValueError("invalid_safety_refusal_flag")
        sev = 100 * r["p0_count"] + 25 * r["p1_count"] + 5 * r["p2_count"] + r["p3_count"]
        normalized_rounds.append({
            "round_index": idx,
            "p0_count": r["p0_count"],
            "p1_count": r["p1_count"],
            "p2_count": r["p2_count"],
            "p3_count": r["p3_count"],
            "weighted_severity": sev,
            "safety_refusal": sf,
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
        "criteria": copy.deepcopy(criteria),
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
    validate_def(result, "ReviewReformEval")
    validate_wire(result)
    return result


def format_route_preview_markdown(decision: dict[str, Any]) -> str:
    """Render a deterministic, human-readable no-spend --preview Markdown summary."""
    validate_def(decision, "RoutingDecision")

    lines: list[str] = []
    lines.append(f"# Elench Routing Preview (`{decision['request_id']}`)")
    lines.append("")
    lines.append(
        "> No-spend preview: zero provider calls, zero reservations, zero workspace mutations."
    )
    lines.append("")

    # Summary table
    status = decision["decision_status"]
    winner_str = (
        f"`{decision['selected_model_id']}` (`{decision['selected_effort']}` · "
        f"`{decision['selected_lab']}` · `{decision['selected_execution_surface']}`)"
        if status == "selected"
        else f"NONE (`hold`: `{decision['hold_reason']}`)"
    )
    lines.append("## Decision Summary")
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("|---|---|")
    lines.append(f"| Work Key / Task Class | `{decision['work_key']}` / `{decision['task_class']}` |")
    lines.append(f"| Role / Required Effort | `{decision['role']}` / `{decision['required_effort']}` |")
    lines.append(f"| Status | `{status}` |")
    if decision["hold_reason"]:
        lines.append(f"| Hold Reason | `{decision['hold_reason']}` |")
    lines.append(f"| Selected Winner | {winner_str} |")
    verified_tag = "verified" if decision["policy_digest_verified"] else "unverified"
    lines.append(
        f"| Policy Digest | `{decision['policy_digest_sha256']}` (`{verified_tag}`) |"
    )
    lines.append(f"| Decision Digest | `{decision['decision_digest_sha256']}` |")
    lines.append("")

    # Execution Budget
    lines.append("## Execution Budget (`mk-dtb2x.4`)")
    lines.append("")
    eb = decision["execution_budget"]
    if eb is None:
        lines.append("_None (decision held before dispatch)._")
    else:
        lines.append("| Metric | Value |")
        lines.append("|---|---|")
        lines.append(
            f"| Elapsed / Time Budget | `{eb['elapsed_seconds']}s` / `{eb['time_budget_seconds']}s` |"
        )
        lines.append(f"| Token Budget Max | `{eb['token_budget_max']}` |")
        lines.append(
            f"| Provider Net Headroom | `{eb['provider_net_headroom_points']}` / "
            f"`{eb['provider_scale_points']}` pts (surplus `{eb['surplus_headroom_ratio']:.4f}`) |"
        )
        lines.append(f"| Balveda Snapshot UTC | `{eb['budget_snapshot_at_utc']}` |")
    lines.append("")

    # Shadow Decision
    lines.append("## VoI Shadow Calibration Decision")
    lines.append("")
    sd = decision["shadow_decision"]
    lines.append("| Field | Value |")
    lines.append("|---|---|")
    lines.append(f"| Action | `{sd}` |")
    if sd == "run_shadow":
        sb = decision["shadow_budget"]
        lines.append(
            f"| Shadow Seat | `{decision['shadow_model_id']}` (`{decision['shadow_effort']}` · "
            f"`{decision['shadow_lab']}`) |"
        )
        lines.append(f"| Shadow VoI | `{decision['shadow_voi']:.6f}` |")
        lines.append(
            f"| Shadow Budget | `max_output_tokens={sb['max_output_tokens']}`, "
            f"`timeout_seconds={sb['timeout_seconds']}`, "
            f"`read_only_or_synthetic_only={sb['read_only_or_synthetic_only']}`, "
            f"`substitutes_for_tier1_review={sb['substitutes_for_tier1_review']}` |"
        )
    else:
        if decision["shadow_voi"] is not None:
            lines.append(f"| Best Shadow VoI | `{decision['shadow_voi']:.6f}` |")
        lines.append(f"| Skip / N/A Reason | `{decision['shadow_skip_reason']}` |")
    lines.append("")

    # Pre-Review A/B Decision
    lines.append("## Uncounted Cross-Lab Pre-Review A/B Arm")
    lines.append("")
    pr = decision["pre_review"]
    if pr is None:
        lines.append("_Off (`pre_review_trial_arm=off` or non-specialist role)._")
    else:
        lines.append("| Field | Value |")
        lines.append("|---|---|")
        lines.append(f"| Trial Arm / Match ID | `{pr['trial_arm']}` / `{pr['prospective_match_id']}` |")
        lines.append(f"| Action | `{pr['action']}` |")
        if pr["action"] == "run_pre_review":
            lines.append(
                f"| Pre-Reviewer Seat | `{pr['model_id']}` (`{pr['effort']}` · `{pr['lab']}`) |"
            )
        else:
            lines.append(f"| Skip Reason | `{pr['skip_reason']}` |")
        lines.append(
            f"| Non-Substitution Guards | `counts_as_tier1_review={pr['counts_as_tier1_review']}`, "
            f"`replaces_counted_review={pr['replaces_counted_review']}`, "
            f"`can_close_gate={pr['can_close_gate']}` |"
        )
    lines.append("")

    # Ranked Alternatives
    lines.append("## Ranked Eligible Candidates")
    lines.append("")
    if not decision["ranked_candidates"]:
        lines.append("_No eligible candidates survived the 7 fail-closed gates._")
    else:
        lines.append(
            "| Rank | Model | Effort | Lab | Surface | Utility | Posterior Mean ± Std | "
            "Surplus | H-Mult | Prior Provenance |"
        )
        lines.append("|---:|---|---|---|---|---:|---|---:|---:|---|")
        for cand in decision["ranked_candidates"]:
            lines.append(
                f"| {cand['rank']} | `{cand['model_id']}` | `{cand['effort']}` | "
                f"`{cand['lab']}` | `{cand['execution_surface']}` | "
                f"`{cand['utility']:.6f}` | "
                f"`{cand['posterior_mean']:.4f} ± {cand['posterior_std']:.4f}` | "
                f"`{cand['surplus_headroom_ratio']:.4f}` | "
                f"`{cand['headroom_multiplier']:.4f}` | `{cand['prior_provenance']}` |"
            )
    lines.append("")

    # Excluded Candidates
    lines.append("## Excluded Candidates (Fail-Closed Audit)")
    lines.append("")
    if not decision["excluded_candidates"]:
        lines.append("_None._")
    else:
        lines.append("| Model | Effort | Role Evaluated | Exclusion Reasons |")
        lines.append("|---|---|---|---|")
        for excl in decision["excluded_candidates"]:
            reasons_fmt = ", ".join(f"`{r}`" for r in excl["reasons"])
            lines.append(
                f"| `{excl['model_id']}` | `{excl['effort']}` | "
                f"`{excl['role_evaluated']}` | {reasons_fmt} |"
            )
    lines.append("")

    return "\n".join(lines)
