"""Read-only, fail-closed Balveda headroom and Alephrank cold-start prior adapters for Elench.

Enforces strict separation of duties:
  - Zero credentials, tokens, cookies, or secrets accepted anywhere.
  - Zero network calls, zero reservations, zero workspace mutations.
  - Rejects caller-supplied net headroom shortcuts, invalid Balveda balances, unknown fields,
    forbidden gpt-6.2* models, and unapproved or blocked routing aliases fail-closed.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import re
from typing import Any

from .engine import (
    APPROVED_SERVICE_IDS,
    FORBIDDEN_GPT62_RE,
    MODEL_REGISTRY,
    format_utc,
    parse_utc,
    sha256_canonical,
    validate_def,
)

MAX_SAFE_INTEGER = (1 << 53) - 1  # JS Number.MAX_SAFE_INTEGER (view.mjs)

BALVEDA_VIEW_KEYS = frozenset({
    "version",
    "at",
    "limit",
    "charged",
    "held",
    "unsettled",
    "remaining",
    "frozen",
})

BALVEDA_PARSED_VIEW_KEYS = BALVEDA_VIEW_KEYS | frozenset({"snapshot_at_utc"})

BALVEDA_BUNDLE_ALLOWED_KEYS = frozenset({
    "schema_version",
    "balveda_view",
    "providers",
    "max_stale_seconds",
})

VALID_PROVIDERS = frozenset({"claude", "codex", "google_neon", "kimi"})
VALID_EXTRA_USAGE_POLICIES = frozenset({"rejected", "allowed", "unknown"})
EXTRA_USAGE_SEVERITY = {"allowed": 2, "unknown": 1, "rejected": 0}
VALID_BOUND_READY = frozenset({"ready", "exhausted", "held", "unknown"})
BOUND_READY_SEVERITY = {"exhausted": 3, "held": 2, "unknown": 1, "ready": 0}
NON_POOLED_SURFACES = frozenset({
    "native_t3_claude",
    "native_t3_codex",
    "native_t3_antigravity_neon",
    "cli_kimi",
})

FORBIDDEN_CREDENTIAL_KEYS = frozenset({
    "api_key",
    "apikey",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "client_secret",
    "cookie",
    "cookies",
    "authorization",
    "password",
    "credentials",
    "private_key",
})

FORBIDDEN_NET_SHORTCUT_KEYS = frozenset({
    "net_points",
    "remaining_points",
    "net_headroom_points",
})

ROUTE_ID_RE = re.compile(r"^agmodb:model:[a-z0-9][a-z0-9-]*$")
FORBIDDEN_ROUTE_GPT62_RE = re.compile(r"^(?:agmodb:model:)?gpt-6[._-]2(?:$|[-._])", re.IGNORECASE)

DEFAULT_APPROVED_MODELS: dict[str, str] = {
    "agmodb:model:claude-opus-5-5": "claude-opus-5-5",
    "agmodb:model:claude-sonnet-5-5": "claude-sonnet-5-5",
    "agmodb:model:claude-fable-5-2": "claude-fable-5-2",
    "agmodb:model:gpt-6-3-astra": "gpt-6.3-astra",
    "agmodb:model:gpt-6-1-sol": "gpt-6.1-sol",
    "agmodb:model:gemini-4-neon": "gemini-4-neon",
    "agmodb:model:kimi-code-k3": "kimi-code/k3",
}

MODEL_TO_DEFAULT_ROUTE: dict[str, str] = {v: k for k, v in DEFAULT_APPROVED_MODELS.items()}

VALID_PROVENANCES = frozenset({
    "snapshot_v3_observed",
    "snapshot_v3_predicted",
    "snapshot_v2_stale",
    "fallback_uninformative",
})


def _assert_no_credentials(obj: Any, path: str = "$") -> None:
    """Recursively reject credential-like field names fail-closed."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN_CREDENTIAL_KEYS:
                raise ValueError(f"credential_material_forbidden:{path}.{k}")
            _assert_no_credentials(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_credentials(item, f"{path}[{idx}]")


def _require_safe_nonneg_int(val: Any, field: str) -> int:
    if type(val) is not int or val < 0 or val > MAX_SAFE_INTEGER:
        raise ValueError(f"invalid_safe_nonneg_int:{field}")
    return val


def _require_bool(val: Any, field: str) -> bool:
    if type(val) is not bool:
        raise ValueError(f"invalid_boolean:{field}")
    return val


def _require_number(val: Any, field: str, *, min_val: float = 0.0, max_val: float | None = None) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"invalid_number:{field}")
    num = float(val)
    if num != num or num in (float("inf"), float("-inf")):  # NaN / Inf guard
        raise ValueError(f"non_finite_number:{field}")
    if num < min_val:
        raise ValueError(f"number_below_min:{field}")
    if max_val is not None and num > max_val:
        raise ValueError(f"number_above_max:{field}")
    return num


def _epoch_ms_to_utc(at_ms: int) -> str:
    sec, rem_ms = divmod(at_ms, 1000)
    try:
        dt = datetime.fromtimestamp(sec, tz=timezone.utc).replace(microsecond=rem_ms * 1000)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError(f"balveda_view_invalid_epoch_ms:{at_ms}") from exc
    return format_utc(dt)


def _oldest_utc(timestamps: list[str]) -> str:
    if not timestamps:
        raise ValueError("missing_snapshot_timestamp")
    parsed = [(parse_utc(ts), ts) for ts in timestamps]
    parsed.sort(key=lambda pair: pair[0])
    return format_utc(parsed[0][0])


def _extract_raw_free(window: dict[str, Any], *, scale: float, context: str) -> float:
    for shortcut in FORBIDDEN_NET_SHORTCUT_KEYS:
        if shortcut in window:
            raise ValueError(f"caller_net_shortcut_forbidden:{context}.{shortcut}")
    if "raw_free_points" in window and window["raw_free_points"] is not None:
        return round(_require_number(window["raw_free_points"], f"{context}.raw_free_points", min_val=0.0, max_val=scale), 6)
    if "used_fraction" in window and window["used_fraction"] is not None:
        used = _require_number(window["used_fraction"], f"{context}.used_fraction", min_val=0.0, max_val=1.0)
        return round(scale * (1.0 - used), 6)
    raise ValueError(f"missing_raw_free_telemetry:{context}")


def _extract_claude_account(acc: Any, idx: int) -> tuple[float, int, str, str, bool]:
    if not isinstance(acc, dict):
        raise ValueError(f"invalid_claude_account:{idx}")
    for shortcut in FORBIDDEN_NET_SHORTCUT_KEYS:
        if shortcut in acc:
            raise ValueError(f"caller_net_shortcut_forbidden:accounts[{idx}].{shortcut}")

    if "free_points" in acc and acc["free_points"] is not None:
        free = _require_number(acc["free_points"], f"accounts[{idx}].free_points", min_val=0.0, max_val=100.0)
    elif "weekly_used_fraction" in acc and acc["weekly_used_fraction"] is not None:
        used = _require_number(acc["weekly_used_fraction"], f"accounts[{idx}].weekly_used_fraction", min_val=0.0, max_val=1.0)
        free = 100.0 * (1.0 - used)
    elif "weekly_used" in acc and acc["weekly_used"] is not None:
        used = _require_number(acc["weekly_used"], f"accounts[{idx}].weekly_used", min_val=0.0, max_val=1.0)
        free = 100.0 * (1.0 - used)
    elif "weekly" in acc and isinstance(acc["weekly"], list) and acc["weekly"]:
        used = _require_number(acc["weekly"][0], f"accounts[{idx}].weekly[0]", min_val=0.0, max_val=1.0)
        free = 100.0 * (1.0 - used)
    else:
        raise ValueError(f"missing_claude_account_usage:{idx}")

    inflight_raw = acc.get("in_flight", acc.get("inFlight", 0))
    inflight = _require_safe_nonneg_int(inflight_raw, f"accounts[{idx}].in_flight")

    extra = acc.get("extra_usage_policy", acc.get("extra", "unknown"))
    if extra not in VALID_EXTRA_USAGE_POLICIES:
        raise ValueError(f"invalid_extra_usage_policy:accounts[{idx}]")

    ready = acc.get("ready", "unknown")
    if ready not in VALID_BOUND_READY:
        raise ValueError(f"invalid_bound_identity_ready:accounts[{idx}]")

    is_match = _require_bool(acc.get("match", False), f"accounts[{idx}].match")
    return round(free, 6), inflight, extra, ready, is_match


class BalvedaAdapter:
    """Read-only, fail-closed adapter from Balveda v4 aggregate views & fresh provider windows."""

    @staticmethod
    def parse_balveda_view(view_data: dict[str, Any]) -> dict[str, Any]:
        """Validate a balveda.json aggregate view (standalone-06/src/view.mjs v1) fail-closed."""
        if not isinstance(view_data, dict):
            raise ValueError("balveda_view_must_be_object")
        _assert_no_credentials(view_data, "balveda_view")

        keys = set(view_data.keys())
        unknown = keys - BALVEDA_VIEW_KEYS
        if unknown:
            raise ValueError(f"balveda_view_unknown_fields:{','.join(sorted(unknown))}")
        missing = BALVEDA_VIEW_KEYS - keys
        if missing:
            raise ValueError(f"balveda_view_missing_fields:{','.join(sorted(missing))}")

        version = view_data["version"]
        if type(version) is not int or version != 1:
            raise ValueError(f"balveda_view_unsupported_version:{version!r}")

        at_ms = _require_safe_nonneg_int(view_data["at"], "balveda_view.at")
        limit = _require_safe_nonneg_int(view_data["limit"], "balveda_view.limit")
        charged = _require_safe_nonneg_int(view_data["charged"], "balveda_view.charged")
        held = _require_safe_nonneg_int(view_data["held"], "balveda_view.held")
        unsettled = _require_safe_nonneg_int(view_data["unsettled"], "balveda_view.unsettled")
        remaining = _require_safe_nonneg_int(view_data["remaining"], "balveda_view.remaining")
        frozen = _require_bool(view_data["frozen"], "balveda_view.frozen")

        if charged + held > MAX_SAFE_INTEGER:
            raise ValueError("balveda_view_sum_overflow")

        expected_remaining = max(0, limit - charged - held)
        if remaining != expected_remaining:
            raise ValueError(
                f"balveda_view_remaining_mismatch:expected={expected_remaining},got={remaining}"
            )

        if charged + held > limit and not frozen:
            raise ValueError("balveda_view_overlimit_must_be_frozen")

        return {
            "version": 1,
            "at": at_ms,
            "snapshot_at_utc": _epoch_ms_to_utc(at_ms),
            "limit": limit,
            "charged": charged,
            "held": held,
            "unsettled": unsettled,
            "remaining": remaining,
            "frozen": frozen,
        }

    @staticmethod
    def _normalize_optional_view(balveda_view: dict[str, Any] | None) -> dict[str, Any] | None:
        if balveda_view is None:
            return None
        if not isinstance(balveda_view, dict):
            raise ValueError("balveda_view_must_be_object")
        keys = set(balveda_view.keys())
        if keys == BALVEDA_PARSED_VIEW_KEYS:
            raw = {k: balveda_view[k] for k in BALVEDA_VIEW_KEYS}
            parsed = BalvedaAdapter.parse_balveda_view(raw)
            if parse_utc(balveda_view["snapshot_at_utc"]) != parse_utc(parsed["snapshot_at_utc"]):
                raise ValueError("balveda_view_timestamp_mismatch")
            return parsed
        return BalvedaAdapter.parse_balveda_view(balveda_view)

    @staticmethod
    def build_provider_headroom(
        provider: str,
        *,
        balveda_view: dict[str, Any] | None,
        provider_window: dict[str, Any],
        max_stale_seconds: int = 60,
    ) -> dict[str, Any]:
        """Combine optional Balveda aggregate view with fresh provider window telemetry."""
        if provider not in VALID_PROVIDERS:
            raise ValueError(f"unsupported_provider:{provider!r}")
        if type(max_stale_seconds) is not int or not (1 <= max_stale_seconds <= 3600):
            raise ValueError("invalid_max_stale_seconds")
        if not isinstance(provider_window, dict):
            raise ValueError("provider_window_must_be_object")

        _assert_no_credentials(provider_window, f"provider_window[{provider}]")
        for shortcut in FORBIDDEN_NET_SHORTCUT_KEYS:
            if shortcut in provider_window:
                raise ValueError(f"caller_net_shortcut_forbidden:{provider}.{shortcut}")

        parsed_view = BalvedaAdapter._normalize_optional_view(balveda_view)

        if "snapshot_at_utc" not in provider_window:
            raise ValueError(f"missing_provider_snapshot_at_utc:{provider}")
        timestamps = [provider_window["snapshot_at_utc"]]
        if parsed_view is not None:
            timestamps.append(parsed_view["snapshot_at_utc"])

        window_frozen = _require_bool(provider_window.get("frozen", False), f"{provider}.frozen")
        governor_level = _require_safe_nonneg_int(
            provider_window.get("governor_level", 0), f"{provider}.governor_level"
        )
        paid_overage_required = _require_bool(
            provider_window.get("paid_overage_required", False),
            f"{provider}.paid_overage_required",
        )
        extra_credit_counted = _require_bool(
            provider_window.get("extra_credit_counted", False),
            f"{provider}.extra_credit_counted",
        )

        secondary_raw: float | None = None
        secondary_ded: float | None = None
        extra_frozen = False

        if provider == "claude":
            accounting_mode = "aggregate_pool_headroom_points"
            pooled_routing_active = _require_bool(
                provider_window.get("pooled_routing_active", False),
                "claude.pooled_routing_active",
            )
            bounded_subscription_exposure = _require_bool(
                provider_window.get("bounded_subscription_exposure", True),
                "claude.bounded_subscription_exposure",
            )
            extra_ded = _require_number(
                provider_window.get("extra_deductions_points", 0.0),
                "claude.extra_deductions_points",
                min_val=0.0,
            )

            if "accounts" in provider_window:
                accounts = provider_window["accounts"]
                if not isinstance(accounts, list) or not accounts:
                    raise ValueError("claude_accounts_must_be_non_empty")
                scale_points = float(100 * len(accounts))
                policy_floor = round(0.10 * scale_points, 6)
                shadow_floor = round(0.25 * scale_points, 6)

                total_free = 0.0
                total_inflight = 0
                acc_extras: list[str] = []
                matched_readies: list[str] = []
                all_readies: list[str] = []
                for idx, acc in enumerate(accounts):
                    free, inflight, extra_pol, ready, is_match = _extract_claude_account(acc, idx)
                    total_free += free
                    total_inflight += inflight
                    acc_extras.append(extra_pol)
                    all_readies.append(ready)
                    if is_match:
                        matched_readies.append(ready)

                raw_free = round(total_free, 6)
                deductions = round(10.0 + 10.0 + 5.0 * total_inflight + extra_ded, 6)

                if all(e == "rejected" for e in acc_extras):
                    acc_extra_policy = "rejected"
                elif any(e == "allowed" for e in acc_extras):
                    acc_extra_policy = "allowed"
                else:
                    acc_extra_policy = "unknown"

                if "extra_usage_policy" in provider_window:
                    win_extra = provider_window["extra_usage_policy"]
                    if win_extra not in VALID_EXTRA_USAGE_POLICIES:
                        raise ValueError(f"invalid_extra_usage_policy:{provider}:{win_extra!r}")
                    extra_usage_policy = max(
                        (acc_extra_policy, win_extra),
                        key=lambda p: EXTRA_USAGE_SEVERITY[p],
                    )
                else:
                    extra_usage_policy = acc_extra_policy

                if matched_readies:
                    acc_bound_ready = max(
                        matched_readies, key=lambda r: BOUND_READY_SEVERITY[r]
                    )
                elif pooled_routing_active and any(r == "ready" for r in all_readies):
                    acc_bound_ready = "ready"
                else:
                    acc_bound_ready = "unknown"

                if "bound_identity_ready" in provider_window:
                    win_ready = provider_window["bound_identity_ready"]
                    if win_ready not in VALID_BOUND_READY:
                        raise ValueError(f"invalid_bound_identity_ready:{provider}:{win_ready!r}")
                    bound_identity_ready = max(
                        (acc_bound_ready, win_ready),
                        key=lambda r: BOUND_READY_SEVERITY[r],
                    )
                else:
                    bound_identity_ready = acc_bound_ready
            else:
                scale_points = 300.0
                policy_floor = 30.0
                shadow_floor = 75.0
                raw_free = _extract_raw_free(provider_window, scale=scale_points, context="claude")
                inflight = _require_safe_nonneg_int(
                    provider_window.get("inflight", provider_window.get("in_flight", 0)),
                    "claude.inflight",
                )
                deductions = round(10.0 + 10.0 + 5.0 * inflight + extra_ded, 6)
                extra_usage_policy = provider_window.get("extra_usage_policy", "unknown")
                bound_identity_ready = provider_window.get(
                    "bound_identity_ready",
                    "ready" if pooled_routing_active else "unknown",
                )

        elif provider == "codex":
            accounting_mode = "single_account_headroom_points"
            scale_points = 100.0
            policy_floor = 10.0
            shadow_floor = 25.0
            raw_free = _extract_raw_free(provider_window, scale=scale_points, context="codex")
            committed = _require_number(
                provider_window.get("committed_points", 0.0),
                "codex.committed_points",
                min_val=0.0,
            )
            deductions = round(10.0 + committed, 6)
            extra_usage_policy = provider_window.get("extra_usage_policy", "unknown")
            pooled_routing_active = _require_bool(
                provider_window.get("pooled_routing_active", False),
                "codex.pooled_routing_active",
            )
            bound_identity_ready = provider_window.get("bound_identity_ready", "unknown")
            bounded_subscription_exposure = _require_bool(
                provider_window.get("bounded_subscription_exposure", False),
                "codex.bounded_subscription_exposure",
            )

        elif provider == "google_neon":
            accounting_mode = "dual_window_headroom_points"
            scale_points = 100.0
            policy_floor = 10.0
            shadow_floor = 25.0

            weekly = provider_window.get("weekly")
            five_hour = provider_window.get("five_hour")
            if isinstance(weekly, dict) and isinstance(five_hour, dict):
                raw_free = _extract_raw_free(weekly, scale=scale_points, context="google_neon.weekly")
                weekly_committed = _require_number(
                    weekly.get("committed_points", 0.0),
                    "google_neon.weekly.committed_points",
                    min_val=0.0,
                )
                deductions = round(10.0 + 10.0 + weekly_committed, 6)
                if "snapshot_at_utc" in weekly:
                    timestamps.append(weekly["snapshot_at_utc"])
                if _require_bool(weekly.get("frozen", False), "google_neon.weekly.frozen"):
                    extra_frozen = True

                secondary_raw = _extract_raw_free(
                    five_hour, scale=scale_points, context="google_neon.five_hour"
                )
                fh_committed = _require_number(
                    five_hour.get("committed_points", 0.0),
                    "google_neon.five_hour.committed_points",
                    min_val=0.0,
                )
                secondary_ded = round(10.0 + 10.0 + fh_committed, 6)
                if "snapshot_at_utc" in five_hour:
                    timestamps.append(five_hour["snapshot_at_utc"])
                if _require_bool(five_hour.get("frozen", False), "google_neon.five_hour.frozen"):
                    extra_frozen = True
            elif (
                "weekly_raw_free_points" in provider_window
                and "five_hour_raw_free_points" in provider_window
            ):
                raw_free = round(
                    _require_number(
                        provider_window["weekly_raw_free_points"],
                        "google_neon.weekly_raw_free_points",
                        min_val=0.0,
                        max_val=scale_points,
                    ),
                    6,
                )
                secondary_raw = round(
                    _require_number(
                        provider_window["five_hour_raw_free_points"],
                        "google_neon.five_hour_raw_free_points",
                        min_val=0.0,
                        max_val=scale_points,
                    ),
                    6,
                )
                deductions = round(
                    20.0
                    + _require_number(
                        provider_window.get("weekly_committed_points", 0.0),
                        "google_neon.weekly_committed_points",
                        min_val=0.0,
                    ),
                    6,
                )
                secondary_ded = round(
                    20.0
                    + _require_number(
                        provider_window.get("five_hour_committed_points", 0.0),
                        "google_neon.five_hour_committed_points",
                        min_val=0.0,
                    ),
                    6,
                )
            else:
                raise ValueError("missing_neon_dual_window")

            extra_usage_policy = provider_window.get("extra_usage_policy", "unknown")
            pooled_routing_active = _require_bool(
                provider_window.get("pooled_routing_active", False),
                "google_neon.pooled_routing_active",
            )
            bound_identity_ready = provider_window.get("bound_identity_ready", "unknown")
            bounded_subscription_exposure = _require_bool(
                provider_window.get("bounded_subscription_exposure", True),
                "google_neon.bounded_subscription_exposure",
            )

        else:  # kimi
            accounting_mode = "single_account_headroom_points"
            scale_points = 100.0
            policy_floor = 10.0
            shadow_floor = 25.0
            raw_free = _extract_raw_free(provider_window, scale=scale_points, context="kimi")
            committed = _require_number(
                provider_window.get("committed_points", 0.0),
                "kimi.committed_points",
                min_val=0.0,
            )
            deductions = round(10.0 + 10.0 + committed, 6)
            extra_usage_policy = provider_window.get("extra_usage_policy", "unknown")
            pooled_routing_active = _require_bool(
                provider_window.get("pooled_routing_active", False),
                "kimi.pooled_routing_active",
            )
            bound_identity_ready = provider_window.get("bound_identity_ready", "unknown")
            bounded_subscription_exposure = _require_bool(
                provider_window.get("bounded_subscription_exposure", True),
                "kimi.bounded_subscription_exposure",
            )

        if extra_usage_policy not in VALID_EXTRA_USAGE_POLICIES:
            raise ValueError(f"invalid_extra_usage_policy:{provider}:{extra_usage_policy!r}")
        if bound_identity_ready not in VALID_BOUND_READY:
            raise ValueError(f"invalid_bound_identity_ready:{provider}:{bound_identity_ready!r}")

        combined_frozen = (
            (parsed_view["frozen"] if parsed_view is not None else False)
            or window_frozen
            or extra_frozen
        )
        headroom = {
            "snapshot_at_utc": _oldest_utc(timestamps),
            "max_stale_seconds": max_stale_seconds,
            "frozen": combined_frozen,
            "governor_level": governor_level,
            "accounting_mode": accounting_mode,
            "scale_points": scale_points,
            "raw_free_points": raw_free,
            "deductions_points": deductions,
            "secondary_window_raw_free_points": secondary_raw,
            "secondary_window_deductions_points": secondary_ded,
            "policy_floor_points": policy_floor,
            "shadow_floor_points": shadow_floor,
            "extra_usage_policy": extra_usage_policy,
            "extra_credit_counted": extra_credit_counted,
            "paid_overage_required": paid_overage_required,
            "pooled_routing_active": pooled_routing_active,
            "bound_identity_ready": bound_identity_ready,
            "bounded_subscription_exposure": bounded_subscription_exposure,
        }
        validate_def(headroom, "BalvedaHeadroom")
        return headroom

    @staticmethod
    def apply_balveda_overlay(
        request: dict[str, Any],
        balveda_bundle: dict[str, Any],
    ) -> dict[str, Any]:
        """Populate every candidate's headroom from a staged Balveda bundle, failing closed if missing."""
        if not isinstance(request, dict) or not isinstance(request.get("candidates"), list):
            raise ValueError("invalid_routing_request_structure")
        if not isinstance(balveda_bundle, dict):
            raise ValueError("balveda_bundle_must_be_object")
        _assert_no_credentials(balveda_bundle, "balveda_bundle")

        unknown = set(balveda_bundle.keys()) - BALVEDA_BUNDLE_ALLOWED_KEYS
        if unknown:
            raise ValueError(f"balveda_bundle_unknown_fields:{','.join(sorted(unknown))}")

        providers = balveda_bundle.get("providers")
        if not isinstance(providers, dict):
            raise ValueError("balveda_bundle_missing_providers")

        parsed_view = BalvedaAdapter._normalize_optional_view(balveda_bundle.get("balveda_view"))
        bundle_max_stale = balveda_bundle.get("max_stale_seconds", 60)

        out = copy.deepcopy(request)
        for cand in out["candidates"]:
            if not isinstance(cand, dict) or "provider" not in cand:
                raise ValueError("invalid_candidate_missing_provider")
            mid = cand.get("model_id")
            reg = MODEL_REGISTRY.get(mid) if isinstance(mid, str) else None
            # Key headroom strictly on the canonical registry provider for approved models so a
            # mislabeled candidate cannot attach another provider's pool headroom.
            provider = reg["provider"] if reg is not None else cand["provider"]
            if provider not in providers:
                raise ValueError(f"missing_balveda_provider:{provider}")
            window = copy.deepcopy(providers[provider])
            if not isinstance(window, dict):
                raise ValueError(f"invalid_provider_window:{provider}")
            # A fixed-identity or mismatched client surface can never claim pooled routing.
            surface = cand.get("execution_surface")
            if surface in NON_POOLED_SURFACES or (
                reg is not None and surface not in reg["allowed_surfaces"]
            ):
                window["pooled_routing_active"] = False
            max_stale = window.get("max_stale_seconds", bundle_max_stale)
            cand["headroom"] = BalvedaAdapter.build_provider_headroom(
                provider,
                balveda_view=parsed_view,
                provider_window=window,
                max_stale_seconds=max_stale,
            )
        return out


def _validate_approved_models_map(approved_models: dict[str, str] | None) -> dict[str, str]:
    if approved_models is None:
        return dict(DEFAULT_APPROVED_MODELS)
    if not isinstance(approved_models, dict) or not approved_models:
        raise ValueError("approved_models_must_be_non_empty_dict")
    validated: dict[str, str] = {}
    for route_key, model_id in approved_models.items():
        if not isinstance(route_key, str) or not isinstance(model_id, str):
            raise ValueError("invalid_approved_models_entry")
        if FORBIDDEN_ROUTE_GPT62_RE.match(route_key) or FORBIDDEN_GPT62_RE.match(model_id):
            raise ValueError("forbidden_model_gpt62")
        if model_id not in APPROVED_SERVICE_IDS:
            raise ValueError(f"unapproved_model_id:{model_id}")
        if not ROUTE_ID_RE.match(route_key):
            raise ValueError(f"invalid_route_id:{route_key}")
        validated[route_key] = model_id
    return validated


def _make_fallback_prior(*, packet_id: str, catalog_digest: str) -> dict[str, Any]:
    prior = {
        "packet_id": packet_id,
        "catalog_digest": catalog_digest,
        "route_id": None,
        "prior_provenance": "fallback_uninformative",
        "score": 50.0,
        "confidence": 0.0,
        "efficiency_norm": 0.5,
        "in_next_discriminating_eval": False,
    }
    validate_def(prior, "AlephrankPrior")
    return prior


def _extract_domain_score(entry: dict[str, Any], task_domain: str) -> float | None:
    for container_key in ("domainScores", "scores"):
        container = entry.get(container_key)
        if isinstance(container, dict):
            if task_domain in container and container[task_domain] is not None:
                return _require_number(container[task_domain], f"{container_key}.{task_domain}", min_val=0.0, max_val=100.0)
            if "overall" in container and container["overall"] is not None:
                return _require_number(container["overall"], f"{container_key}.overall", min_val=0.0, max_val=100.0)
    if "score" in entry and entry["score"] is not None:
        return _require_number(entry["score"], "score", min_val=0.0, max_val=100.0)
    return None


class AlephrankAdapter:
    """Read-only, fail-closed cold-start prior adapter for Alephrank / AgMoDB."""

    @staticmethod
    def priors_from_decision_packet(
        packet: dict[str, Any],
        *,
        approved_models: dict[str, str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Map an agmodb.decision-packet.v1 payload to AlephrankPrior dicts keyed by approved model_id."""
        if not isinstance(packet, dict):
            raise ValueError("decision_packet_must_be_object")
        _assert_no_credentials(packet, "decision_packet")

        if packet.get("schemaVersion") != "agmodb.decision-packet.v1":
            raise ValueError(f"invalid_decision_packet_schema_version:{packet.get('schemaVersion')!r}")
        if packet.get("policyVersion") != "agmodb.recommendation.v1":
            raise ValueError(f"invalid_decision_packet_policy_version:{packet.get('policyVersion')!r}")

        packet_id = packet.get("packetId")
        if not isinstance(packet_id, str) or not packet_id.strip():
            raise ValueError("missing_decision_packet_id")

        catalog = packet.get("catalog")
        if not isinstance(catalog, dict) or not isinstance(catalog.get("digest"), str) or not catalog["digest"].strip():
            raise ValueError("missing_decision_packet_catalog_digest")
        catalog_digest = catalog["digest"]
        catalog_version = catalog.get("version", 3)

        approved_map = _validate_approved_models_map(approved_models)
        approved_ids_set = set(approved_map.values())

        next_eval = packet.get("nextDiscriminatingEval") or {}
        if not isinstance(next_eval, dict):
            raise ValueError("invalid_next_discriminating_eval")
        next_eval_routes = set(next_eval.get("candidateRouteIds") or [])

        packet_blocked = set(packet.get("blockedRoutingAliases") or [])

        entries: list[dict[str, Any]] = []
        rec = packet.get("recommended")
        if isinstance(rec, dict):
            entries.append(rec)
        elif isinstance(rec, list):
            entries.extend(rec)
        elif rec is not None:
            raise ValueError("invalid_recommended_field")

        for list_key in ("alternatives", "candidates"):
            val = packet.get(list_key)
            if val is None:
                continue
            if not isinstance(val, list):
                raise ValueError(f"invalid_{list_key}_field")
            entries.extend(val)

        priors: dict[str, dict[str, Any]] = {}
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ValueError(f"invalid_packet_candidate:{idx}")
            route_obj = entry.get("route")
            if route_obj is None:
                route_obj = {}
            elif not isinstance(route_obj, dict):
                raise ValueError(f"invalid_packet_route:{idx}")

            route_id = route_obj.get("id") or entry.get("routeId")
            runnable_model = (
                route_obj.get("runnableModel")
                or entry.get("runnableModel")
                or entry.get("modelId")
            )
            alias = route_obj.get("alias") or entry.get("alias")
            entry_blocked = (
                packet_blocked
                | set(entry.get("blockedRoutingAliases") or [])
                | set(route_obj.get("blockedRoutingAliases") or [])
            )

            # Refuse gpt-6.2* anywhere in route_id, runnableModel, or alias.
            if isinstance(route_id, str) and FORBIDDEN_ROUTE_GPT62_RE.match(route_id):
                continue
            if isinstance(runnable_model, str) and FORBIDDEN_GPT62_RE.match(runnable_model):
                continue
            if isinstance(alias, str) and (
                FORBIDDEN_GPT62_RE.match(alias) or FORBIDDEN_ROUTE_GPT62_RE.match(alias)
            ):
                continue

            if not isinstance(route_id, str) or not ROUTE_ID_RE.match(route_id):
                raise ValueError(f"invalid_route_id:{route_id!r}")

            # Refuse blocked routing aliases.
            if (
                route_id in entry_blocked
                or (isinstance(runnable_model, str) and runnable_model in entry_blocked)
                or (isinstance(alias, str) and alias in entry_blocked)
            ):
                continue

            # Exact approved route -> runnable model mapping (never prefix-only).
            mapped_model = approved_map.get(route_id)
            if mapped_model is None:
                # Refuse unapproved routes/aliases.
                continue
            if runnable_model is not None:
                if not isinstance(runnable_model, str) or runnable_model != mapped_model:
                    # Refuse mismatched runnableModel claims fail-closed.
                    continue
            if mapped_model not in approved_ids_set or mapped_model not in APPROVED_SERVICE_IDS:
                continue

            score = _require_number(entry.get("score"), f"candidates[{idx}].score", min_val=0.0, max_val=100.0)
            uncertainty = entry.get("uncertainty")
            if isinstance(uncertainty, dict) and "confidence" in uncertainty:
                confidence = _require_number(
                    uncertainty["confidence"], f"candidates[{idx}].uncertainty.confidence", min_val=0.0, max_val=1.0
                )
            elif "confidence" in entry:
                confidence = _require_number(
                    entry["confidence"], f"candidates[{idx}].confidence", min_val=0.0, max_val=1.0
                )
            else:
                raise ValueError(f"missing_confidence:{route_id}")

            cost_obj = entry.get("cost") if isinstance(entry.get("cost"), dict) else {}
            eff_raw = entry.get(
                "efficiencyNorm",
                cost_obj.get("efficiencyNorm", cost_obj.get("normalizedEfficiency", 0.5)),
            )
            efficiency_norm = _require_number(
                eff_raw, f"candidates[{idx}].efficiencyNorm", min_val=0.0, max_val=1.0
            )

            freshness = entry.get("freshness") if isinstance(entry.get("freshness"), dict) else {}
            explicit_prov = entry.get("priorProvenance")
            if explicit_prov is not None:
                if explicit_prov not in VALID_PROVENANCES:
                    raise ValueError(f"invalid_prior_provenance:{explicit_prov!r}")
                provenance = explicit_prov
            elif (
                freshness.get("stale") is True
                or (
                    isinstance(freshness.get("ageDays"), (int, float))
                    and not isinstance(freshness.get("ageDays"), bool)
                    and freshness["ageDays"] > 30
                )
                or (isinstance(catalog_version, int) and catalog_version < 3)
            ):
                provenance = "snapshot_v2_stale"
            elif (
                isinstance(uncertainty, dict) and uncertainty.get("predicted") is True
            ) or entry.get("evidenceMode") == "predicted":
                provenance = "snapshot_v3_predicted"
            else:
                provenance = "snapshot_v3_observed"

            prior = {
                "packet_id": packet_id,
                "catalog_digest": catalog_digest,
                "route_id": route_id,
                "prior_provenance": provenance,
                "score": round(score, 6),
                "confidence": round(confidence, 6),
                "efficiency_norm": round(efficiency_norm, 6),
                "in_next_discriminating_eval": route_id in next_eval_routes,
            }
            validate_def(prior, "AlephrankPrior")
            if mapped_model not in priors:
                priors[mapped_model] = prior

        return priors

    @staticmethod
    def priors_from_snapshot(
        snapshot: dict[str, Any],
        *,
        task_domain: str = "coding",
        now_utc: str,
        approved_models: dict[str, str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Extract cold-start priors from a v3 or v2 AgMoDB snapshot without fabricating scores."""
        if not isinstance(snapshot, dict):
            raise ValueError("snapshot_must_be_object")
        _assert_no_credentials(snapshot, "snapshot")
        if not isinstance(task_domain, str) or not task_domain.strip():
            raise ValueError("invalid_task_domain")

        now_dt = parse_utc(now_utc)
        approved_map = _validate_approved_models_map(approved_models)
        allowed_ids = sorted(set(approved_map.values()))
        model_to_route = {m: r for r, m in approved_map.items()}

        raw_ver = snapshot.get("snapshotVersion", snapshot.get("schemaVersion", snapshot.get("version")))
        if raw_ver in (3, "3", "agmodb.snapshot.v3"):
            ver = 3
        elif raw_ver in (2, "2", "agmodb.snapshot.v2"):
            ver = 2
        else:
            raise ValueError(f"unsupported_snapshot_version:{raw_ver!r}")

        generated_at = snapshot.get("generatedAt")
        if not isinstance(generated_at, str):
            raise ValueError("snapshot_missing_generatedAt")
        gen_dt = parse_utc(generated_at)
        age_seconds = (now_dt - gen_dt).total_seconds()
        if age_seconds < 0:
            raise ValueError("snapshot_generated_in_future")
        is_stale = (age_seconds / 86400.0) > 30.0

        catalog_digest = snapshot.get("catalogDigest")
        if not isinstance(catalog_digest, str) or not catalog_digest.strip():
            catalog_digest = sha256_canonical({"version": ver, "generatedAt": generated_at})
        packet_id = f"snapshot_v{ver}_{catalog_digest[:12]}"

        # Initialize every approved model with an explicit uninformative Beta(2,2) fallback.
        priors: dict[str, dict[str, Any]] = {
            mid: _make_fallback_prior(packet_id=packet_id, catalog_digest=catalog_digest)
            for mid in allowed_ids
        }

        if ver == 3:
            families = snapshot.get("modelFamilies")
            if not isinstance(families, list):
                raise ValueError("snapshot_v3_missing_modelFamilies")
            for idx, fam in enumerate(families):
                if not isinstance(fam, dict):
                    raise ValueError(f"invalid_snapshot_v3_family:{idx}")
                runnable = fam.get("runnableModel")
                if not isinstance(runnable, str) or not runnable:
                    continue
                if FORBIDDEN_GPT62_RE.match(runnable):
                    continue
                blocked = set(fam.get("blockedRoutingAliases") or [])
                if runnable in blocked or runnable not in priors:
                    continue

                score = _extract_domain_score(fam, task_domain)
                if score is None:
                    # Leave explicit fallback_uninformative; never fabricate scores.
                    continue

                dom_conf = fam.get("domainConfidence") if isinstance(fam.get("domainConfidence"), dict) else {}
                conf_raw = dom_conf.get(task_domain, fam.get("confidence", 0.75))
                confidence = _require_number(conf_raw, f"modelFamilies[{idx}].confidence", min_val=0.0, max_val=1.0)
                eff_raw = fam.get("efficiencyNorm", 0.5)
                efficiency_norm = _require_number(
                    eff_raw, f"modelFamilies[{idx}].efficiencyNorm", min_val=0.0, max_val=1.0
                )

                if is_stale:
                    provenance = "snapshot_v2_stale"
                elif fam.get("predicted") is True or fam.get("provenance") == "snapshot_v3_predicted":
                    provenance = "snapshot_v3_predicted"
                else:
                    provenance = "snapshot_v3_observed"

                route_id = fam.get("routeId") or model_to_route.get(runnable)
                if route_id is not None and not ROUTE_ID_RE.match(route_id):
                    raise ValueError(f"invalid_route_id:{route_id!r}")

                prior = {
                    "packet_id": packet_id,
                    "catalog_digest": catalog_digest,
                    "route_id": route_id,
                    "prior_provenance": provenance,
                    "score": round(score, 6),
                    "confidence": round(confidence, 6),
                    "efficiency_norm": round(efficiency_norm, 6),
                    "in_next_discriminating_eval": False,
                }
                validate_def(prior, "AlephrankPrior")
                priors[runnable] = prior
        else:
            # v2 snapshot (e.g., mistakeknot/interrank 2026-03-23 where runnableModel is null/absent).
            # Match ONLY exact approved model IDs; missing models remain fallback_uninformative -> Beta(2,2).
            rows = snapshot.get("models")
            if rows is None:
                rows = snapshot.get("modelFamilies", [])
            if not isinstance(rows, list):
                raise ValueError("invalid_snapshot_v2_models")

            for idx, row in enumerate(rows):
                if not isinstance(row, dict):
                    raise ValueError(f"invalid_snapshot_v2_row:{idx}")
                candidate_id = row.get("runnableModel") or row.get("id")
                if not isinstance(candidate_id, str) or not candidate_id:
                    continue
                if FORBIDDEN_GPT62_RE.match(candidate_id):
                    continue
                blocked = set(row.get("blockedRoutingAliases") or [])
                if candidate_id in blocked or candidate_id not in priors:
                    continue

                score = _extract_domain_score(row, task_domain)
                if score is None:
                    continue
                conf_raw = row.get("confidence", 0.5)
                confidence = _require_number(conf_raw, f"models[{idx}].confidence", min_val=0.0, max_val=1.0)
                eff_raw = row.get("efficiencyNorm", 0.5)
                efficiency_norm = _require_number(
                    eff_raw, f"models[{idx}].efficiencyNorm", min_val=0.0, max_val=1.0
                )

                prior = {
                    "packet_id": packet_id,
                    "catalog_digest": catalog_digest,
                    "route_id": None,
                    "prior_provenance": "snapshot_v2_stale",
                    "score": round(score, 6),
                    "confidence": round(confidence, 6),
                    "efficiency_norm": round(efficiency_norm, 6),
                    "in_next_discriminating_eval": False,
                }
                validate_def(prior, "AlephrankPrior")
                priors[candidate_id] = prior

        return priors

    @staticmethod
    def apply_alephrank_overlay(
        request: dict[str, Any],
        alephrank_source: dict[str, Any],
        *,
        task_domain: str = "coding",
        approved_models: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Overlay Alephrank priors from a decision-packet.v1 or v2/v3 snapshot onto request candidates."""
        if not isinstance(request, dict) or not isinstance(request.get("candidates"), list):
            raise ValueError("invalid_routing_request_structure")
        if not isinstance(alephrank_source, dict):
            raise ValueError("alephrank_source_must_be_object")

        if alephrank_source.get("schemaVersion") == "agmodb.decision-packet.v1":
            priors = AlephrankAdapter.priors_from_decision_packet(
                alephrank_source, approved_models=approved_models
            )
            fallback_packet_id = alephrank_source["packetId"]
            fallback_digest = alephrank_source["catalog"]["digest"]
        elif (
            "snapshotVersion" in alephrank_source
            or str(alephrank_source.get("schemaVersion", "")).startswith("agmodb.snapshot.")
            or "version" in alephrank_source
        ):
            if "now_utc" not in request:
                raise ValueError("request_missing_now_utc")
            priors = AlephrankAdapter.priors_from_snapshot(
                alephrank_source,
                task_domain=task_domain,
                now_utc=request["now_utc"],
                approved_models=approved_models,
            )
            any_prior = next(iter(priors.values()))
            fallback_packet_id = any_prior["packet_id"]
            fallback_digest = any_prior["catalog_digest"]
        else:
            raise ValueError("unsupported_alephrank_source")

        out = copy.deepcopy(request)
        for cand in out["candidates"]:
            if not isinstance(cand, dict) or "model_id" not in cand:
                raise ValueError("invalid_candidate_missing_model_id")
            mid = cand["model_id"]
            if mid in priors and not FORBIDDEN_GPT62_RE.match(mid) and mid in APPROVED_SERVICE_IDS:
                cand["prior"] = copy.deepcopy(priors[mid])
            else:
                cand["prior"] = _make_fallback_prior(
                    packet_id=fallback_packet_id,
                    catalog_digest=fallback_digest,
                )
        return out


# Convenience module-level aliases
parse_balveda_view = BalvedaAdapter.parse_balveda_view
build_provider_headroom = BalvedaAdapter.build_provider_headroom
apply_balveda_overlay = BalvedaAdapter.apply_balveda_overlay
priors_from_decision_packet = AlephrankAdapter.priors_from_decision_packet
priors_from_snapshot = AlephrankAdapter.priors_from_snapshot
apply_alephrank_overlay = AlephrankAdapter.apply_alephrank_overlay
