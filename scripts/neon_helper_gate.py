"""PreToolUse Neon-first check for new routine/small Codex helpers.

Stdlib-only helper loaded lazily by hooks/review-launch-gate.py ONLY on non-review
delegate_task calls targeting Codex. Never touches reviews, forbidden models, or
non-Codex launches.

Configuration and outside-user behavior:
- Checker location comes strictly from private local configuration:
  1. Environment variable CLAVAIN_LAUNCH_CHECK_CMD (wins whenever present in env), or
  2. Regular non-symlink config file ~/.config/clavain/neon-guard.json (<= 64 KiB):
     {"version": 1, "check_cmd": "/abs/path/to/checker"}.
- When no checker is configured and this machine has never run the guard with a
  checker before (every outside user), allow immediately: start no process, write no
  file, print nothing, and count no outage or fault.
- If the guard has run here before with a checker and the setting is now gone, or a
  setting is present but unusable (bad config file, absent checker, or not runnable),
  still allow, record allow_checker_config_error with its allowlisted reason code,
  and emit one line on stderr (never private text).

Trust and latency design:
- Launch: ticket text supplies only the lead-claimed kind/need/bead (never authority
  for launch advice or exceptions).
- Fixed dynamic hook budget (8.5 s total inside hooks.json's 10 s cap, subtracting
  time already spent in review-launch-gate.py; checker cap 8.0 s) kills the entire
  checker process group on timeout so no orphan child processes survive.
- Refusal-only 120 s cache ($XDG_STATE_HOME/clavain/neon-cache/neon-first-<need>.json,
  bounded by observed_at < 15 min) caches ONLY verified neon-high-first results, is
  consulted ONLY when no operator exception matches, and is cleared on any live
  answer that is not Neon-high-first (including when that answer counts as an outage).
- Proven exceptions come only from operator-managed ~/.config/clavain/neon-exceptions.json
  (non-symlink regular file <= 64 KiB). Each entry requires an unexpired expires_at_ms
  AND at least one of bead or client_request_id (role alone never matches). Valid
  exceptions still verify Codex is freshly open in live checker output.
- S1(a): any launch-check outage, timeout, or stale/missing reading allows and records
  (never blocks for lack of evidence). Verified fresh Codex non-open readings refuse.
- Private mode-0600 JSONL log ($XDG_STATE_HOME/clavain/neon-guard.jsonl) holds
  allowlisted metadata only (zero prompt/message text). Log/gate/config faults trace
  error type or allowlisted code only to stderr.
"""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time

SCHEMA_VERSION = 1
MAX_AGE_MS = 15 * 60 * 1000  # 15 minutes
MIN_EPOCH_MS = 0
MAX_EPOCH_MS = 253_402_300_799_999  # 9999-12-31T23:59:59.999Z
HOOK_BUDGET_S = 8.5
DEFAULT_TIMEOUT_S = 8.0
MIN_TIMEOUT_S = 0.2
CACHE_TTL_MS = 120_000
FILE_MAX_BYTES = 64 * 1024
LOG_SCAN_MAX_BYTES = 4 * 1024 * 1024

EXCEPTION_CODES = frozenset((
    "neon_full",
    "neon_unavailable",
    "reviewer_independence",
    "role_restriction",
    "explicit_pin",
    "project_restriction",
))
DEFAULT_NEEDS = {
    "build": "routine",
    "fix": "routine",
    "operations": "small",
    "research": "small",
    "writing": "small",
}
TARGET_NEEDS = frozenset(("routine", "small"))
NON_TARGET_NEEDS = frozenset(("hard", "security", "decision"))

FULL_REASONS = frozenset((
    "below_provider_floor",
    "hard_floor",
    "prior_hard_floor",
    "login_at_reserve",
    "refused",
))
HOLD_REASONS = frozenset((
    "neon_not_available",
    "account_held",
    "account_disabled",
    "account_not_ready",
    "usage_restricted",
    "extra_usage_not_rejected",
    "approval_expired",
))
FAILURE_REASONS = frozenset((
    "check_failed",
    "samples_kept_changing",
    "unknown_plan",
    "bb_unavailable",
    "missing_evidence",
    "conflicting_evidence",
    "incomplete_pool",
    "unexpected_accounts",
    "login_unknown",
    "windows_unclear",
    "older_than_saved_reading",
    "account_status_unknown",
    "model_limits_unreadable",
    "plan_tiers_differ_or_unknown",
    "neon_usage_low_or_unknown",
    "in_flight_unknown",
    "missing",
    "invalid",
    "stale",
    "future_dated",
    "expired_or_bad_reset",
    "t3_report_unreadable",
    "t3_report_unclear",
    "extra_usage_undated",
    "extra_usage_stale",
    "extra_usage_future_dated",
))
OUTAGE_OUTCOMES = frozenset((
    "allow_s1_outage_fallback",
    "allow_gate_fault",
    "allow_checker_config_error",
))

ROLE_PREFIX_RE = re.compile(r"Act as the [a-z]+ sub-agent for this task\.")
LAUNCH_LINE_RE = re.compile(
    r"Launch: v1 bead=(?P<bead>[a-z][a-z0-9]*-[a-z0-9]+(?:\.[0-9]+)*) "
    r"kind=(?P<kind>build|fix|review|fix-check|research|writing|operations|other) "
    r"need=(?P<need>routine|small|hard|security|decision|review|none) "
    r"advised=(?P<advised>none|wait|unknown|[a-z0-9.-]+/[a-z]+(?:,[a-z0-9.-]+/[a-z]+)*) "
    r"tool=(?P<tool>unknown|[0-9a-f]{8}) at=(?P<at>\d{4}-\d\d-\d\dT\d\d:\d\dZ) "
    r"why=(?P<why>advice|[a-z][a-z0-9]*-asked|review-rule|plan-full|own-choice) id=(?P<id>[0-9a-f]{8})"
)
RULE_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,80}$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
TOP_LINES = 6


def _finite_number(val):
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return True
    if isinstance(val, float):
        return math.isfinite(val)
    return False


def _valid_epoch_ms(val):
    return _finite_number(val) and MIN_EPOCH_MS <= val <= MAX_EPOCH_MS


def _now_ms():
    return int(time.time() * 1000)


def _compute_timeout_s(hook_started):
    elapsed = max(0.0, time.monotonic() - hook_started)
    remaining = HOOK_BUDGET_S - elapsed
    if remaining < MIN_TIMEOUT_S:
        return 0.0
    return min(DEFAULT_TIMEOUT_S, remaining)


def _utc_iso(ms):
    if not _valid_epoch_ms(ms):
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except (OverflowError, OSError, ValueError):
        return None


def _safe_short(val):
    if isinstance(val, str) and SAFE_ID_RE.fullmatch(val.strip()):
        return val.strip()
    return None


def _is_neon_high(choice):
    return (
        isinstance(choice, dict)
        and choice.get("plan") == "neon"
        and choice.get("model") == "gemini-4-neon"
        and choice.get("effort") == "high"
    )


def _neon_outage_code(reason):
    if isinstance(reason, str) and reason.startswith("neon_"):
        return reason
    return f"neon_{reason}"


def _emit_stderr(msg):
    try:
        sys.stderr.write(msg + "\n")
    except OSError:
        pass


def _state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"


def _config_path():
    return Path.home() / ".config" / "clavain" / "neon-guard.json"


def _exceptions_path():
    return Path.home() / ".config" / "clavain" / "neon-exceptions.json"


def _used_marker_path():
    return _state_dir() / "neon-guard-used"


def _cache_path(need):
    return _state_dir() / "neon-cache" / f"neon-first-{need}.json"


def _log_path():
    return _state_dir() / "neon-guard.jsonl"


def _read_regular_json(path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = None
    try:
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(FILE_MAX_BYTES + 1)
        if len(raw) > FILE_MAX_BYTES:
            return None
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _validate_check_cmd(raw_cmd):
    if not isinstance(raw_cmd, str):
        return "invalid", None, "checker_config_invalid"
    cmd = raw_cmd.strip()
    if not cmd or "\x00" in cmd or not os.path.isabs(cmd):
        return "invalid", None, "checker_config_invalid"
    try:
        st = os.stat(cmd)
    except FileNotFoundError:
        return "invalid", None, "checker_absent"
    except OSError:
        return "invalid", None, "checker_not_runnable"
    if not stat.S_ISREG(st.st_mode):
        return "invalid", None, "checker_not_runnable"
    if cmd.endswith(".py"):
        if not (os.access(cmd, os.R_OK) and bool(st.st_mode & 0o444)):
            return "invalid", None, "checker_not_runnable"
    else:
        if not (os.access(cmd, os.X_OK) and bool(st.st_mode & 0o111)):
            return "invalid", None, "checker_not_runnable"
    return "ok", cmd, None


def resolve_checker_config():
    """Resolve checker path from local configuration.

    Precedence: CLAVAIN_LAUNCH_CHECK_CMD env var wins over ~/.config/clavain/neon-guard.json
    whenever present in the environment (no silent fallback if set to an unusable value).

    Returns (status, cmd_or_None, error_code_or_None) where status is one of:
    - "ok": valid runnable checker path
    - "unconfigured": neither env var nor config file is present
    - "invalid": setting is present but bad, absent, or not runnable
    """
    if "CLAVAIN_LAUNCH_CHECK_CMD" in os.environ:
        return _validate_check_cmd(os.environ.get("CLAVAIN_LAUNCH_CHECK_CMD"))

    cfg = _config_path()
    if not os.path.lexists(cfg):
        return "unconfigured", None, None
    if cfg.parent.is_symlink():
        return "invalid", None, "checker_config_invalid"
    data = _read_regular_json(cfg)
    if (not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
            or not isinstance(data.get("check_cmd"), str)):
        return "invalid", None, "checker_config_invalid"
    return _validate_check_cmd(data["check_cmd"])


def _has_prior_checker_use():
    """True if this machine has previously run the guard with a configured checker."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    marker = _used_marker_path()
    fd = None
    try:
        fd = os.open(marker, flags)
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return True
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    # Fallback for upgrades from earlier logs that predate the marker file.
    log = _log_path()
    fd = None
    try:
        fd = os.open(log, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size == 0:
            return False
        with os.fdopen(fd, "rb") as stream:
            fd = None
            raw = stream.read(LOG_SCAN_MAX_BYTES)
        for line in raw.decode("utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except (ValueError, TypeError, OverflowError, RecursionError):
                continue
            if isinstance(rec, dict) and rec.get("advice_source") in ("live_check_plans", "cached_neon_first"):
                return True
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    return False


def _mark_prior_checker_use(now_ms):
    """Best-effort one-time mode-0600 marker recording that this machine ran with a checker."""
    marker = _used_marker_path()
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(marker, flags)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                return
        finally:
            os.close(fd)
    except OSError:
        pass

    try:
        parent = marker.parent
        parent.mkdir(parents=True, exist_ok=True)
        if parent.is_symlink() or (os.path.lexists(marker) and marker.is_symlink()):
            return
        fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=".neon-guard-used-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                fd = None
                json.dump({"version": 1, "first_seen_utc": _utc_iso(now_ms)}, stream, sort_keys=True)
            os.replace(tmp_name, marker)
            tmp_name = None
        finally:
            if fd is not None:
                os.close(fd)
            if tmp_name is not None and os.path.exists(tmp_name):
                os.unlink(tmp_name)
    except OSError:
        pass


def parse_launch_ticket(task):
    """Return (state, fields) matching the Launch: v1 grammar. Never returns body text."""
    if not isinstance(task, str):
        return "no_ticket", {}
    lines = [line.strip() for line in task.splitlines() if line.strip()]
    if lines and ROLE_PREFIX_RE.fullmatch(lines[0]):
        lines = lines[1:]
    if lines and lines[0].startswith("Review:"):
        lines = lines[2:] if len(lines) > 1 and lines[1].startswith("Authors:") else lines[1:]
    if not lines or not lines[0].startswith("Launch:"):
        if any(LAUNCH_LINE_RE.fullmatch(line) for line in lines[:TOP_LINES]):
            return "unreadable_ticket", {}
        return "no_ticket", {}
    match = LAUNCH_LINE_RE.fullmatch(lines[0])
    if not match or (len(lines) > 1 and lines[1].startswith("Launch:")):
        return "unreadable_ticket", {}
    return "matched", match.groupdict()


def load_exceptions(path):
    """Load operator-managed structured exceptions from a regular non-symlink file <= 64 KiB."""
    if path.parent.is_symlink():
        return []
    data = _read_regular_json(path)
    if (not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
            or not isinstance(data.get("exceptions"), list)):
        return []
    return data["exceptions"]


def match_exception(entries, *, bead, client_request_id, role, now_ms):
    """Return (exception_code, rule) for the first valid unexpired matching entry, else (None, None).

    Each entry requires an allowlisted string code, valid rule, unexpired expires_at_ms,
    and at least one of bead or client_request_id (role alone never matches).
    Malformed entries are skipped so remaining entries still count.
    """
    actual = {"bead": bead, "client_request_id": client_request_id, "role": role}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        code = entry.get("code")
        rule = entry.get("rule")
        if not isinstance(code, str) or code not in EXCEPTION_CODES:
            continue
        if not isinstance(rule, str) or not RULE_RE.fullmatch(rule):
            continue
        if "expires_at_ms" not in entry:
            continue
        exp = entry.get("expires_at_ms")
        if not _valid_epoch_ms(exp) or now_ms >= exp:
            continue
        if "allowed_plans" in entry:
            allowed = entry.get("allowed_plans")
            if not isinstance(allowed, list) or not any(isinstance(p, str) and p == "codex" for p in allowed):
                continue
        primary = [k for k in ("bead", "client_request_id") if k in entry and entry[k] is not None]
        if not primary:
            continue
        selectors = [k for k in ("bead", "client_request_id", "role") if k in entry and entry[k] is not None]
        if all(isinstance(entry[k], str) and entry[k] and entry[k] == actual[k] for k in selectors):
            return code, rule
    return None, None


def _reason_code(raw):
    if not isinstance(raw, str):
        return None
    head = raw.split(":", 1)[0]
    if head in FULL_REASONS or head in HOLD_REASONS or head in FAILURE_REASONS:
        return head
    return None


def _not_now_reason(plan_name, advice):
    not_now = advice.get("not_now") if isinstance(advice, dict) else None
    msg = not_now.get(plan_name) if isinstance(not_now, dict) else None
    if not isinstance(msg, str):
        return "not_offered"
    low = msg.lower()
    if low.startswith("conserving"):
        return "conserving"
    if low.startswith("kept for hard work"):
        return "kept_for_hard"
    if "job-models.json" in low or "not this lab's own model" in low or "does not know the limits" in low:
        return "not_configured"
    if "cannot read its quota" in low:
        return "cannot_read_quota"
    if "wrote the work" in low:
        return "reviewer_independence"
    return "not_offered"


def classify_plan(plan_name, plans, advice, now_ms):
    """Classify one plan (neon or codex) into allowlisted state and reason codes."""
    info = plans.get(plan_name) if isinstance(plans, dict) else None
    if info is None:
        nn = _not_now_reason(plan_name, advice)
        if nn in ("not_configured", "reviewer_independence"):
            return {"state": "not_checked", "reason": nn, "observed_at": None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": False}
        return {"state": "reading_failed", "reason": "missing_plan", "observed_at": None,
                "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
    if not isinstance(info, dict):
        return {"state": "reading_failed", "reason": "bad_plan_entry", "observed_at": None,
                "fresh_open": False, "fresh_non_open": False, "reading_failed": True}

    pstate = info.get("state")
    raw_reasons = info.get("reasons")
    if raw_reasons is None:
        codes = []
    elif isinstance(raw_reasons, list) and all(isinstance(r, str) for r in raw_reasons):
        codes = [_reason_code(r) for r in raw_reasons]
    else:
        return {"state": "reading_failed", "reason": "bad_reasons", "observed_at": None,
                "fresh_open": False, "fresh_non_open": False, "reading_failed": True}

    has_obs = "observed_at" in info and info.get("observed_at") is not None
    obs = info.get("observed_at") if has_obs else None
    if has_obs:
        if not _valid_epoch_ms(obs):
            return {"state": "reading_failed", "reason": "bad_timestamp", "observed_at": None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
        if obs > now_ms:
            return {"state": "reading_failed", "reason": "future_dated", "observed_at": obs,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
        if now_ms - obs >= MAX_AGE_MS:
            return {"state": "reading_failed", "reason": "stale", "observed_at": obs,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}

    if pstate == "open":
        if not has_obs:
            return {"state": "reading_failed", "reason": "missing_timestamp", "observed_at": None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
        choices = advice.get("choices") if isinstance(advice, dict) and isinstance(advice.get("choices"), list) else []
        idx = next((i for i, c in enumerate(choices) if isinstance(c, dict) and c.get("plan") == plan_name), None)
        if idx == 0:
            reason = "advised_first"
        elif idx is not None:
            reason = "outranked" if plan_name == "neon" else "advised_alternative"
        else:
            reason = _not_now_reason(plan_name, advice)
        return {"state": "open", "reason": reason, "observed_at": obs,
                "fresh_open": True, "fresh_non_open": False, "reading_failed": False}

    if pstate == "hold":
        fail_code = next((c for c in codes if c in FAILURE_REASONS), None)
        if fail_code is not None:
            return {"state": "reading_failed", "reason": fail_code, "observed_at": obs if has_obs else None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
        if not codes:
            return {"state": "reading_failed", "reason": "empty_hold_reasons", "observed_at": obs if has_obs else None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
        if any(c is None for c in codes):
            return {"state": "reading_failed", "reason": "unknown_hold_reason", "observed_at": obs if has_obs else None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": True}
        full_code = next((c for c in codes if c in FULL_REASONS), None)
        hold_code = next((c for c in codes if c in HOLD_REASONS), None)
        if has_obs:
            if full_code is not None:
                return {"state": "full", "reason": full_code, "observed_at": obs,
                        "fresh_open": False, "fresh_non_open": True, "reading_failed": False}
            return {"state": "held", "reason": hold_code, "observed_at": obs,
                    "fresh_open": False, "fresh_non_open": True, "reading_failed": False}
        # Undated hold (e.g. early return): never counts as fresh_non_open
        if hold_code is not None:
            return {"state": "held", "reason": hold_code, "observed_at": None,
                    "fresh_open": False, "fresh_non_open": False, "reading_failed": False}
        return {"state": "full", "reason": full_code, "observed_at": None,
                "fresh_open": False, "fresh_non_open": False, "reading_failed": False}

    return {"state": "reading_failed", "reason": "bad_plan_state", "observed_at": None,
            "fresh_open": False, "fresh_non_open": False, "reading_failed": True}


def validate_advice_payload(data, need, now_ms, returncode):
    """Validate checker --for <need> --json payload.

    Returns (status, payload_or_code, advised_first_str, observed_at_ms) where status is:
    - "ok": payload is first choice dict
    - "wait": verified fresh Codex non-open reading with 0 choices
    - "outage": payload is outage_code string (S1(a) fallback applies)
    """
    if not isinstance(data, dict) or not isinstance(data.get("advice"), dict):
        return "outage", "check_plans_bad_json", None, None
    advice = data["advice"]
    choices = advice.get("choices")
    plans = data.get("plans")
    not_now = advice.get("not_now")
    if not isinstance(choices, list) or (plans is not None and not isinstance(plans, dict)):
        return "outage", "check_plans_bad_json", None, None
    if advice.get("kind") != need:
        return "outage", "check_plans_contradictory", None, None
    if (len(choices) > 0 and returncode != 0) or (len(choices) == 0 and returncode != 1):
        return "outage", "check_plans_contradictory", None, None

    if not choices:
        if not isinstance(plans, dict):
            return "outage", "check_plans_bad_json", None, None
        codex_info = classify_plan("codex", plans, advice, now_ms)
        neon_info = classify_plan("neon", plans, advice, now_ms)
        if codex_info["fresh_non_open"]:
            return "wait", None, None, codex_info["observed_at"]
        if codex_info["reading_failed"]:
            if codex_info["reason"] == "future_dated":
                return "outage", "advice_future_dated", None, codex_info["observed_at"]
            if codex_info["reason"] == "stale":
                return "outage", "advice_stale", None, codex_info["observed_at"]
            if codex_info["reason"] == "bad_timestamp":
                return "outage", "advice_bad_timestamp", None, None
            if neon_info["reading_failed"]:
                if neon_info["reason"] == "neon_usage_low_or_unknown":
                    return "outage", "codex_failed_neon_usage_low_or_unknown", None, None
                return "outage", "codex_and_neon_check_failed", None, None
            return "outage", f"codex_{codex_info['reason']}", None, None
        if codex_info["fresh_open"]:
            if neon_info["reading_failed"]:
                return "outage", _neon_outage_code(neon_info["reason"]), None, codex_info["observed_at"]
            return "outage", "no_choices_codex_open", None, codex_info["observed_at"]
        return "outage", "codex_reading_undated", None, None

    if not isinstance(plans, dict):
        return "outage", "check_plans_contradictory", None, None

    observed_ats = []
    for c in choices:
        if not isinstance(c, dict):
            return "outage", "check_plans_contradictory", None, None
        plan, model, effort = c.get("plan"), c.get("model"), c.get("effort")
        if not all(isinstance(x, str) and x for x in (plan, model, effort)):
            return "outage", "check_plans_contradictory", None, None
        if isinstance(not_now, dict) and plan in not_now:
            return "outage", "check_plans_contradictory", None, None
        check_key = c.get("check") if isinstance(c.get("check"), str) and c.get("check") in plans else plan
        info = plans.get(check_key)
        if not isinstance(info, dict) or info.get("state") != "open":
            return "outage", "check_plans_contradictory", None, None
        obs = info.get("observed_at")
        if not _valid_epoch_ms(obs):
            return "outage", "advice_bad_timestamp", None, None
        observed_ats.append(obs)

    first = choices[0]
    advised_first = f"{first['plan']}:{first['model']}/{first['effort']}"
    obs = min(observed_ats)
    if obs > now_ms:
        return "outage", "advice_future_dated", advised_first, obs
    if now_ms - obs >= MAX_AGE_MS:
        return "outage", "advice_stale", advised_first, obs
    return "ok", first, advised_first, obs


def _read_cached_neon_first(need, now_ms):
    """Read refusal-only cached neon-high-first advice. Never returns an allow; bad/non-neon entries miss."""
    try:
        wrapper = _read_regular_json(_cache_path(need))
        if not isinstance(wrapper, dict) or type(wrapper.get("version")) is not int or wrapper["version"] != 1:
            return None
        cached_at = wrapper.get("cached_at_ms")
        if not _valid_epoch_ms(cached_at) or cached_at > now_ms or now_ms - cached_at >= CACHE_TTL_MS:
            return None
        raw_data = wrapper.get("data")
        status, payload, advised_first, obs_ms = validate_advice_payload(raw_data, need, now_ms, returncode=0)
        if status != "ok" or not _is_neon_high(payload):
            return None  # refusal-only invariant: non-neon entries never short-circuit live checks
        return advised_first, obs_ms, raw_data
    except (ValueError, TypeError, OverflowError, KeyError):
        return None


def _write_cached_neon_first(need, now_ms, raw_data):
    """Best-effort atomic mode-0600 write of verified neon-high-first payload."""
    try:
        target = _cache_path(need)
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        if parent.is_symlink() or (target.exists() and target.is_symlink()):
            return
        fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=f".neon-first-{need}-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                fd = None
                json.dump({"version": 1, "cached_at_ms": now_ms, "data": raw_data}, stream, sort_keys=True)
            os.replace(tmp_name, target)
            tmp_name = None
        finally:
            if fd is not None:
                os.close(fd)
            if tmp_name is not None and os.path.exists(tmp_name):
                os.unlink(tmp_name)
    except OSError:
        pass


def _clear_cached_neon_first(need):
    """Remove warm refusal cache when a live check returns a non-Neon-first answer."""
    try:
        target = _cache_path(need)
        parent = target.parent
        if parent.is_symlink() or target.is_symlink():
            return
        target.unlink(missing_ok=True)
    except OSError:
        pass


def _terminate_process_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=1.0)
    except (subprocess.TimeoutExpired, OSError):
        pass


def run_check_plans(need, timeout_s, check_cmd):
    """Run configured checker --for <need> --json in its own process group and validate output.

    Samples wall clock AFTER subprocess completion so readings taken inside the checker
    are never falsely marked future-dated. Kills the entire process group on timeout.
    Returns (status, payload_or_code, advised_first_str, observed_at_ms, raw_data, post_now_ms).
    """
    if timeout_s < MIN_TIMEOUT_S:
        return "outage", "hook_budget_exhausted", None, None, None, _now_ms()
    argv = ([sys.executable, "-B", check_cmd] if check_cmd.endswith(".py") else [check_cmd]) + [
        "--for", need, "--json",
    ]
    proc = None
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        stdout, _stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        if proc is not None:
            _terminate_process_group(proc)
        return "outage", "check_plans_timeout", None, None, None, _now_ms()
    except OSError:
        if proc is not None:
            _terminate_process_group(proc)
        return "outage", "check_plans_unavailable", None, None, None, _now_ms()
    finally:
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    post_now_ms = _now_ms()
    if proc.returncode not in (0, 1):
        if not Path(check_cmd).exists():
            return "outage", "check_plans_unavailable", None, None, None, post_now_ms
        return "outage", f"check_plans_exit_{proc.returncode}", None, None, None, post_now_ms

    try:
        data = json.loads(stdout)
    except (ValueError, TypeError, OverflowError):
        return "outage", "check_plans_bad_json", None, None, None, post_now_ms

    status, payload, advised_first, obs_ms = validate_advice_payload(data, need, post_now_ms, proc.returncode)
    return status, payload, advised_first, obs_ms, data, post_now_ms


def _append_record(record):
    """Best-effort private mode-0600 append. Never writes prompt/message text; traces errors to stderr."""
    try:
        path = _log_path()
        parent = path.parent
        parent.mkdir(parents=True, exist_ok=True)
        if parent.is_symlink():
            _emit_stderr("neon-helper-gate: log_write_failed error=SymlinkParent")
            return
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as error:
        _emit_stderr(f"neon-helper-gate: log_write_failed error={type(error).__name__}")


def _record_priority(rec):
    """Higher wins when two hook copies log the same call_id: a refusal always wins."""
    if rec.get("decision") == "deny":
        return (3, 1 if rec.get("advice_source") == "live_check_plans" else 0)
    if rec.get("outcome") not in OUTAGE_OUTCOMES:
        return (2, 1 if rec.get("advice_source") == "live_check_plans" else 0)
    if rec.get("outcome") == "allow_s1_outage_fallback":
        return (1, 1)
    if rec.get("outcome") == "allow_checker_config_error":
        return (1, 0)
    return (0, 0)


def deduplicate_records(records):
    """Deduplicate log rows by call_id (keeping call_id=None distinct). A refusal wins over an allow."""
    by_id = {}
    order = []
    for rec in records:
        cid = rec.get("call_id")
        if not (isinstance(cid, str) and cid):
            order.append(rec)
            continue
        if cid not in by_id:
            by_id[cid] = rec
            order.append(cid)
        elif _record_priority(rec) > _record_priority(by_id[cid]):
            by_id[cid] = rec
    return [by_id[item] if isinstance(item, str) else item for item in order]


def summarize_records(records):
    """Summarize deduplicated launches with separate outcome and outage counts.

    Neon refusals, allowed exceptions, and refusals for a held Codex are reported
    separately rather than summed together. neon_usage_low_or_unknown is broken out
    from other failed readings. Gate faults on unknown-kind launches (is_target_launch
    is None) are counted in gate_fault_total and outage_total without inflating
    target_total or evaluated_total.
    """
    deduped = deduplicate_records(records)
    targets = [r for r in deduped if r.get("is_target_launch") is True]
    target_outages = [r for r in targets if r.get("outcome") in OUTAGE_OUTCOMES]
    gate_faults = [r for r in deduped if r.get("outcome") == "allow_gate_fault"]
    config_errors = [r for r in deduped if r.get("outcome") == "allow_checker_config_error"]
    outages = [
        r for r in deduped
        if (r.get("is_target_launch") is True and r.get("outcome") in OUTAGE_OUTCOMES)
        or r.get("outcome") in ("allow_gate_fault", "allow_checker_config_error")
    ]
    s1_target_outages = [r for r in target_outages if r.get("outcome") == "allow_s1_outage_fallback"]
    timeouts = [r for r in s1_target_outages if r.get("outage_code") == "check_plans_timeout"]
    neon_low_or_unknown = [
        r for r in s1_target_outages
        if r.get("outage_code") != "check_plans_timeout"
        and (
            r.get("outage_code") == "neon_usage_low_or_unknown"
            or r.get("neon_reason") == "neon_usage_low_or_unknown"
        )
    ]
    other_failed_readings = [
        r for r in s1_target_outages
        if r.get("outage_code") != "check_plans_timeout"
        and r.get("outage_code") != "neon_usage_low_or_unknown"
        and r.get("neon_reason") != "neon_usage_low_or_unknown"
    ]
    outage_by_reason = {}
    for r in outages:
        key = r.get("outage_code") or r.get("outcome") or "unknown"
        outage_by_reason[key] = outage_by_reason.get(key, 0) + 1

    evaluated = [r for r in targets if r.get("outcome") not in OUTAGE_OUTCOMES]
    deny_prefer_neon = [r for r in evaluated if r.get("outcome") == "deny_prefer_neon"]
    allow_proven_exception = [r for r in evaluated if r.get("outcome") == "allow_proven_exception"]
    deny_exception_codex_held = [r for r in evaluated if r.get("outcome") == "deny_exception_codex_held"]
    allow_neon_not_first = [r for r in evaluated if r.get("outcome") == "allow_neon_not_first"]
    allow_codex_not_offered = [r for r in evaluated if r.get("outcome") == "allow_codex_not_offered"]
    deny_advice_wait = [r for r in evaluated if r.get("outcome") == "deny_advice_wait"]

    return {
        "target_total": len(targets),
        "evaluated_total": len(evaluated),
        "deny_prefer_neon_total": len(deny_prefer_neon),
        "allow_proven_exception_total": len(allow_proven_exception),
        "deny_exception_codex_held_total": len(deny_exception_codex_held),
        "allow_neon_not_first_total": len(allow_neon_not_first),
        "allow_codex_not_offered_total": len(allow_codex_not_offered),
        "deny_advice_wait_total": len(deny_advice_wait),
        "target_outage_total": len(target_outages),
        "outage_total": len(outages),
        "timeout_total": len(timeouts),
        "neon_usage_low_or_unknown_total": len(neon_low_or_unknown),
        "other_failed_reading_total": len(other_failed_readings),
        "gate_fault_total": len(gate_faults),
        "config_error_total": len(config_errors),
        "outage_by_reason": outage_by_reason,
    }


def _plan_meta(raw_data, now_ms):
    if not isinstance(raw_data, dict):
        return None, None
    plans = raw_data.get("plans")
    advice = raw_data.get("advice")
    if not isinstance(plans, dict):
        return None, None
    return classify_plan("neon", plans, advice, now_ms), classify_plan("codex", plans, advice, now_ms)


def check_codex_helper(args, call_id=None, *, hook_started=None):
    """Return a refusal reason string, or None to allow.

    When no checker is configured and the guard has never run here before with one,
    returns None immediately without starting a process, writing a file, or printing.
    """
    started = time.monotonic()
    hook_t0 = started if hook_started is None else hook_started
    now_ms = _now_ms()
    target = args.get("target") if isinstance(args.get("target"), dict) else {}
    target_provider = _safe_short(target.get("providerInstanceId") or target.get("driverKind"))
    target_model = _safe_short(target.get("model") or args.get("model"))
    role = _safe_short(args.get("role"))
    client_request_id = _safe_short(args.get("clientRequestId"))

    ticket_state, fields = parse_launch_ticket(args.get("task"))
    bead = fields.get("bead")
    kind = fields.get("kind")
    need = fields.get("need")
    why_claimed = fields.get("why")
    kind_need_overridden = bool(kind in DEFAULT_NEEDS and need is not None and need != DEFAULT_NEEDS[kind])
    is_target_launch = bool(ticket_state == "matched" and need in TARGET_NEEDS)

    def finish(decision, outcome, reason=None, *, outage_code=None, advice_source=None,
               advised_first=None, observed_at_ms=None, exception_code=None,
               exception_rule=None, timeout_budget_ms=None, neon_info=None, codex_info=None):
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 3)
        _append_record({
            "schema_version": SCHEMA_VERSION,
            "timestamp_utc": _utc_iso(now_ms),
            "call_id": call_id,
            "client_request_id": client_request_id,
            "bead": bead,
            "ticket_state": ticket_state,
            "kind": kind,
            "need": need,
            "is_target_launch": is_target_launch,
            "kind_need_overridden": kind_need_overridden,
            "role": role,
            "target_provider": target_provider,
            "target_model": target_model,
            "ticket_why_claimed": why_claimed,
            "decision": decision,
            "outcome": outcome,
            "outage_code": outage_code,
            "advice_source": advice_source,
            "advised_first": advised_first,
            "advice_observed_at_utc": _utc_iso(observed_at_ms),
            "neon_state": neon_info["state"] if neon_info else None,
            "neon_reason": neon_info["reason"] if neon_info else None,
            "codex_state": codex_info["state"] if codex_info else None,
            "codex_reason": codex_info["reason"] if codex_info else None,
            "exception_code": exception_code,
            "exception_rule": exception_rule,
            "timeout_budget_ms": timeout_budget_ms,
            "check_ms": elapsed_ms,
        })
        return reason

    cfg_status, check_cmd, cfg_code = resolve_checker_config()
    if cfg_status == "unconfigured":
        if not _has_prior_checker_use():
            return None
        _emit_stderr("neon-helper-gate: config_error code=checker_config_missing")
        return finish("allow", "allow_checker_config_error", outage_code="checker_config_missing")
    if cfg_status != "ok":
        _emit_stderr(f"neon-helper-gate: config_error code={cfg_code}")
        return finish("allow", "allow_checker_config_error", outage_code=cfg_code)

    _mark_prior_checker_use(now_ms)

    if ticket_state == "no_ticket":
        return finish("allow", "allow_no_ticket")
    if ticket_state != "matched":
        return finish("allow", "allow_unreadable_ticket")

    if kind in ("review", "fix-check") or need == "review":
        return finish("allow", "allow_review_claim_non_review_role")

    if need in NON_TARGET_NEEDS or need not in TARGET_NEEDS:
        return finish("allow", "allow_non_target_claimed")

    # Check operator-managed exceptions BEFORE cache lookup so proven exceptions always run live
    exc_code, exc_rule = match_exception(
        load_exceptions(_exceptions_path()),
        bead=bead,
        client_request_id=client_request_id,
        role=role,
        now_ms=now_ms,
    )

    if exc_code is None:
        cached = _read_cached_neon_first(need, now_ms)
        if cached is not None:
            advised_first, obs_ms, cached_raw = cached
            neon_info, codex_info = _plan_meta(cached_raw, now_ms)
            return finish(
                "deny",
                "deny_prefer_neon",
                f"Codex helper launch refused: fresh launch advice lists Neon High (gemini-4-neon/high) first for {need} work "
                "and no proven exception applies. Use Neon High (gemini-4-neon/high) instead, or record a verified exception "
                "in neon-exceptions.json (ticket why= claims and personal preference do not qualify).",
                advice_source="cached_neon_first",
                advised_first=advised_first,
                observed_at_ms=obs_ms,
                neon_info=neon_info,
                codex_info=codex_info,
            )

    timeout_s = _compute_timeout_s(hook_t0)
    budget_ms = int(round(timeout_s * 1000.0))
    status, payload, advised_first, obs_ms, raw_data, post_now_ms = run_check_plans(need, timeout_s, check_cmd)
    neon_info, codex_info = _plan_meta(raw_data, post_now_ms)

    if status == "outage":
        if raw_data is not None:
            _clear_cached_neon_first(need)
        return finish(
            "allow",
            "allow_s1_outage_fallback",
            outage_code=payload,
            advice_source="live_check_plans",
            advised_first=advised_first,
            observed_at_ms=obs_ms,
            timeout_budget_ms=budget_ms,
            neon_info=neon_info,
            codex_info=codex_info,
        )

    if status == "wait":
        _clear_cached_neon_first(need)
        neon_note = " (Neon reading also failed)" if neon_info and neon_info["reading_failed"] else ""
        return finish(
            "deny",
            "deny_advice_wait",
            f"Codex helper launch refused: launch check returned wait and Codex does not currently clear its reserve{neon_note}. "
            f"Do not retry Codex now or substitute inline; hold this helper, continue unrelated authorized work or yield, "
            f"and re-run the configured launch checker (--for {need}) once fresh readings show an open plan (starting a new attempt with one new selection).",
            advice_source="live_check_plans",
            observed_at_ms=obs_ms,
            timeout_budget_ms=budget_ms,
            neon_info=neon_info,
            codex_info=codex_info,
        )

    if not _is_neon_high(payload):
        _clear_cached_neon_first(need)
        if neon_info is not None and neon_info["reading_failed"]:
            return finish(
                "allow",
                "allow_s1_outage_fallback",
                outage_code=_neon_outage_code(neon_info["reason"]),
                advice_source="live_check_plans",
                advised_first=advised_first,
                observed_at_ms=obs_ms,
                timeout_budget_ms=budget_ms,
                neon_info=neon_info,
                codex_info=codex_info,
            )
        choices = raw_data.get("advice", {}).get("choices", []) if isinstance(raw_data, dict) else []
        codex_offered = any(isinstance(c, dict) and c.get("plan") == "codex" for c in choices)
        outcome = "allow_neon_not_first" if codex_offered else "allow_codex_not_offered"
        return finish(
            "allow",
            outcome,
            advice_source="live_check_plans",
            advised_first=advised_first,
            observed_at_ms=obs_ms,
            timeout_budget_ms=budget_ms,
            neon_info=neon_info,
            codex_info=codex_info,
        )

    _write_cached_neon_first(need, post_now_ms, raw_data)

    if exc_code is not None:
        if codex_info is not None and codex_info["fresh_open"]:
            return finish(
                "allow",
                "allow_proven_exception",
                advice_source="live_check_plans",
                advised_first=advised_first,
                observed_at_ms=obs_ms,
                exception_code=exc_code,
                exception_rule=exc_rule,
                timeout_budget_ms=budget_ms,
                neon_info=neon_info,
                codex_info=codex_info,
            )
        if codex_info is not None and codex_info["fresh_non_open"]:
            return finish(
                "deny",
                "deny_exception_codex_held",
                f"Codex helper launch refused: exception {exc_code} matched, but Codex does not currently clear its reserve "
                f"({codex_info['reason']}). Do not retry Codex now or substitute inline; hold this helper until fresh "
                f"launch checker (--for {need}) readings show Codex open, or use Neon High (gemini-4-neon/high) if Codex is not strictly required.",
                advice_source="live_check_plans",
                advised_first=advised_first,
                observed_at_ms=obs_ms,
                exception_code=exc_code,
                exception_rule=exc_rule,
                timeout_budget_ms=budget_ms,
                neon_info=neon_info,
                codex_info=codex_info,
            )
        outage_reason = f"codex_{codex_info['reason']}" if codex_info and codex_info["reading_failed"] else "codex_reading_undated"
        return finish(
            "allow",
            "allow_s1_outage_fallback",
            outage_code=outage_reason,
            advice_source="live_check_plans",
            advised_first=advised_first,
            observed_at_ms=obs_ms,
            exception_code=exc_code,
            exception_rule=exc_rule,
            timeout_budget_ms=budget_ms,
            neon_info=neon_info,
            codex_info=codex_info,
        )

    return finish(
        "deny",
        "deny_prefer_neon",
        f"Codex helper launch refused: fresh launch advice lists Neon High (gemini-4-neon/high) first for {need} work "
        "and no proven exception applies. Use Neon High (gemini-4-neon/high) instead, or record a verified exception "
        "in neon-exceptions.json (ticket why= claims and personal preference do not qualify).",
        advice_source="live_check_plans",
        advised_first=advised_first,
        observed_at_ms=obs_ms,
        timeout_budget_ms=budget_ms,
        neon_info=neon_info,
        codex_info=codex_info,
    )
