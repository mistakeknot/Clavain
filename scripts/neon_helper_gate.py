"""PreToolUse Neon-first check for new routine/small Codex helpers.

Stdlib-only helper loaded lazily by hooks/review-launch-gate.py ONLY on non-review
delegate_task calls targeting Codex. Never touches reviews, forbidden models, or
non-Codex launches.

Configuration and outside-user behavior:
- Checker location comes strictly from private local configuration:
  1. Environment variable CLAVAIN_LAUNCH_CHECK_CMD (wins whenever present in env), or
  2. Regular non-symlink config file ~/.config/clavain/neon-guard.json (<= 64 KiB):
     {"version": 1, "check_cmd": "/abs/path/to/checker"}.
- With no usable setting (none, a bad config file, an absent checker, or one that can't
  run), refuse routine and small Codex helpers, whatever ran here before. The refusal
  says how to add the setting or turn the guard off. One line on stderr gives an
  allowlisted reason code (never private text).
- Every other launch still starts. With no setting at all, it starts no process, writes
  no file and prints nothing. Only launches with a Launch: ticket can be refused.
- CLAVAIN_NEON_HELPER_GATE=0 turns the guard off (read by review-launch-gate.py).

Trust and latency design:
- Launch: ticket text supplies only the lead-claimed kind/need/bead (never authority
  for launch advice or exceptions).
- Fixed dynamic hook budget (8.5 s total inside hooks.json's 10 s cap, subtracting
  time already spent in review-launch-gate.py; checker cap 8.0 s) kills the entire
  checker process group on timeout so no orphan child processes survive.
- One rule for a new routine or small Codex helper: it starts only when the launch check,
  run now, offers Codex and doesn't list Neon High first. read_answer checks the whole
  answer once, and only what it returns is used. The guard never works out why Codex
  isn't offered, and remembers nothing.
- A check that breaks, times out, contradicts itself or isn't set up properly offers
  nothing, so the helper is refused (mk, 30 December 2026, mk-hz9gs).
- Recorded exceptions come only from operator-managed ~/.config/clavain/neon-exceptions.json
  (non-symlink regular file <= 64 KiB). Each entry requires an unexpired expires_at_ms
  AND at least one of bead or client_request_id (role alone never matches). Any code lets
  Codex start while Neon High is first, if the check offers Codex too. Only explicit_pin,
  for a model mk named, also covers a Codex that isn't offered, and only while the check
  says Codex is open. It must give that model ("model": "...") and covers no other. An
  exception that can't be logged doesn't count, and one that isn't needed isn't used.
  No exception helps when Codex is on hold or the check is broken.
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
import time

SCHEMA_VERSION = 1
MIN_EPOCH_MS = 0
MAX_EPOCH_MS = 253_402_300_799_999  # 9999-12-31T23:59:59.999Z
HOOK_BUDGET_S = 8.5
DEFAULT_TIMEOUT_S = 8.0
MIN_TIMEOUT_S = 0.2
FILE_MAX_BYTES = 64 * 1024

NAMED = "explicit_pin"  # the exception code for a model mk named
EXCEPTION_CODES = frozenset((
    "neon_full",
    "neon_unavailable",
    "reviewer_independence",
    "role_restriction",
    NAMED,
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

OUTAGE_OUTCOMES = frozenset((
    "allow_s1_outage_fallback",
    "allow_gate_fault",
    "allow_checker_config_error",
    "deny_check_broken",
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
PLAN_RE = re.compile(r"[a-z][a-z0-9_-]*")
MODEL_RE = re.compile(r"[a-z0-9.-]+")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "persistent", "max", "ultra")
LABS = {"neon": "gemini-", "codex": "gpt-", "claude": "claude-"}  # no plan offers a model that is named like another plan's
SAYS_HOLD = "the check says hold"  # the check's own words for a plan that isn't open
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
        and choice.get("effort") == "high"
    )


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

    Returns ("ok", cmd, None) for a runnable checker, else ("invalid", None, reason code).
    """
    if "CLAVAIN_LAUNCH_CHECK_CMD" in os.environ:
        return _validate_check_cmd(os.environ.get("CLAVAIN_LAUNCH_CHECK_CMD"))

    cfg = _config_path()
    if not os.path.lexists(cfg):  # also when its folder can't be read
        return "invalid", None, "checker_config_missing"
    if os.path.islink(cfg.parent):
        return "invalid", None, "checker_config_invalid"
    data = _read_regular_json(cfg)
    if (not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
            or not isinstance(data.get("check_cmd"), str)):
        return "invalid", None, "checker_config_invalid"
    return _validate_check_cmd(data["check_cmd"])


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
    if os.path.islink(path.parent):
        return []
    data = _read_regular_json(path)
    if (not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
            or not isinstance(data.get("exceptions"), list)):
        return []
    return data["exceptions"]


def match_exception(entries, *, bead, client_request_id, role, model, now_ms, codes=EXCEPTION_CODES):
    """Return (exception_code, rule) for the first valid unexpired matching entry, else (None, None).

    Each entry requires an allowlisted string code, valid rule, unexpired expires_at_ms,
    and at least one of bead or client_request_id (role alone never matches).
    explicit_pin also requires the model that was named, and it must be the one the launch asks for.
    Malformed entries are skipped so remaining entries still count.
    """
    actual = {"bead": bead, "client_request_id": client_request_id, "role": role}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        code = entry.get("code")
        rule = entry.get("rule")
        if not isinstance(code, str) or code not in codes:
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
        if (code == NAMED or entry.get("model") is not None) and not (isinstance(model, str) and entry.get("model") == model):
            continue
        primary = [k for k in ("bead", "client_request_id") if k in entry and entry[k] is not None]
        if not primary:
            continue
        selectors = [k for k in ("bead", "client_request_id", "role") if k in entry and entry[k] is not None]
        if all(isinstance(entry[k], str) and entry[k] and entry[k] == actual[k] for k in selectors):
            return code, rule
    return None, None


def read_answer(data, need, returncode):
    """Check the whole answer once. Return (choices, states), or None if any part of it is broken or contradicts another.

    choices: the plans offered, best first. states: {plan: "open" or "hold"}, one for each plan the check looked at.
    Everything after this uses only these two, never the answer itself.
    """
    advice, rows = (data.get("advice"), data.get("plans")) if isinstance(data, dict) else (None, None)
    if not isinstance(advice, dict) or not isinstance(rows, dict):
        return None
    offers, not_now = advice.get("choices"), advice.get("not_now")
    if not isinstance(offers, list) or not isinstance(not_now, dict) or advice.get("kind") != need or returncode != (0 if offers else 1):
        return None

    states, names = {}, {}  # names: the key of each plan's row, such as "codex" or "claude:opus"
    for name, row in rows.items():
        if not isinstance(row, dict):
            return None
        plan, state, reasons = row.get("plan"), row.get("state"), row.get("reasons")
        if not _matches(PLAN_RE, plan) or plan in states or name.partition(":")[0] != plan or (plan == "codex" and name != "codex"):
            return None
        if state not in ("open", "hold") or not isinstance(reasons, list) or not all(isinstance(r, str) and r for r in reasons):
            return None
        if (state == "open") != (not reasons):  # a hold always has a reason, and an open plan has none
            return None
        states[plan], names[plan] = state, name

    choices = []
    for offer in offers:
        if not isinstance(offer, dict):
            return None
        plan, model, effort = offer.get("plan"), offer.get("model"), offer.get("effort")
        if not _matches(PLAN_RE, plan) or not _matches(MODEL_RE, model) or not isinstance(effort, str) or effort not in EFFORTS:
            return None
        if states.get(plan) != "open" or offer.get("check") != names[plan] or any(c["plan"] == plan for c in choices):
            return None
        if any(model.startswith(lab) for other, lab in LABS.items() if other != plan):
            return None
        choices.append({"plan": plan, "model": model, "effort": effort})

    offered = {c["plan"] for c in choices}
    for plan, why in not_now.items():
        if not _matches(PLAN_RE, plan) or plan in offered or not isinstance(why, str) or not why:
            return None
        if why == SAYS_HOLD and states.get(plan) != "hold":
            return None
    if any(plan not in offered and plan not in not_now for plan in states):  # each plan looked at is offered or ruled out
        return None
    return choices, states


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _no_repeats(pairs):
    """json.loads silently keeps the last of two equal keys. Here a repeated key makes the answer unreadable."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("repeated key")
    return found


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
    """Run configured checker --for <need> --json in its own process group.

    Kills the entire process group on timeout. Returns (choices, states, None),
    or (None, None, code) when the check gave no usable answer.
    """
    if timeout_s < MIN_TIMEOUT_S:
        return None, None, "hook_budget_exhausted"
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
            errors="replace",
            start_new_session=True,
        )
        stdout, _stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        if proc is not None:
            _terminate_process_group(proc)
        return None, None, "check_plans_timeout"
    except OSError:
        if proc is not None:
            _terminate_process_group(proc)
        return None, None, "check_plans_unavailable"
    finally:
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    if proc.returncode not in (0, 1):
        if not Path(check_cmd).exists():
            return None, None, "check_plans_unavailable"
        return None, None, f"check_plans_exit_{proc.returncode}"

    try:
        data = json.loads(stdout, object_pairs_hook=_no_repeats)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return None, None, "check_plans_bad_json"

    answer = read_answer(data, need, proc.returncode)
    return (None, None, "check_plans_contradictory") if answer is None else (*answer, None)


def _append_record(record):
    """Private mode-0600 append. True if written to a regular file, on a line of its own. Never writes prompt/message text; traces errors to stderr."""
    try:
        path = _log_path()
        parent = path.parent
        parent.mkdir(parents=True, exist_ok=True)
        if parent.is_symlink():
            _emit_stderr("neon-helper-gate: log_write_failed error=SymlinkParent")
            return False
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("not a regular file")
            os.fchmod(fd, 0o600)
            raw = ("\n" + json.dumps(record, sort_keys=True) + "\n").encode("utf-8")  # the first newline ends a line cut short before
            if os.write(fd, raw) != len(raw):
                raise OSError("short write")
        finally:
            os.close(fd)
        return True
    except Exception as error:
        _emit_stderr(f"neon-helper-gate: log_write_failed error={type(error).__name__}")
        return False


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
    s1_target_outages = [r for r in target_outages if r.get("outcome") in ("allow_s1_outage_fallback", "deny_check_broken")]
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
    deny_codex_not_offered = [r for r in evaluated if r.get("outcome") == "deny_codex_not_offered"]
    deny_check_broken = [r for r in targets if r.get("outcome") == "deny_check_broken"]
    deny_advice_wait = [r for r in evaluated if r.get("outcome") == "deny_advice_wait"]

    return {
        "target_total": len(targets),
        "evaluated_total": len(evaluated),
        "deny_prefer_neon_total": len(deny_prefer_neon),
        "allow_proven_exception_total": len(allow_proven_exception),
        "deny_exception_codex_held_total": len(deny_exception_codex_held),
        "allow_neon_not_first_total": len(allow_neon_not_first),
        "allow_codex_not_offered_total": len(allow_codex_not_offered),
        "deny_codex_not_offered_total": len(deny_codex_not_offered),
        "deny_check_broken_total": len(deny_check_broken),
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


def check_codex_helper(args, call_id=None, *, hook_started=None):
    """Return a refusal reason string, or None to allow. A fault in the guard itself refuses like a broken check."""
    try:
        return _check_codex_helper(args, call_id, hook_started)
    except Exception as error:
        ticket_state, fields = parse_launch_ticket(args.get("task"))
        if ticket_state != "matched" or fields["need"] not in TARGET_NEEDS or fields["kind"] in ("review", "fix-check"):
            raise  # the hook records it and allows: this rule covers only routine and small helpers
        _emit_stderr(f"neon-helper-gate: fault error={type(error).__name__}")
        _append_record({"schema_version": SCHEMA_VERSION, "timestamp_utc": _utc_iso(_now_ms()), "call_id": call_id,
                        "bead": fields["bead"], "need": fields["need"], "is_target_launch": True, "decision": "deny",
                        "outcome": "deny_check_broken", "outage_code": "gate_fault"})
        return _broken_reason(fields["need"], "gate_fault")


def _broken_reason(need, code):
    return (f"Codex helper launch refused: the launch check gave no usable answer ({code}), and a {need} Codex helper starts "
            f"only when the check offers Codex. Run the launch checker (--for {need}) again. Launch again if it lists Codex "
            "first. Otherwise use another plan it lists, unless the owner named this model, or hold this helper and continue other "
            "authorized work. Don't relabel the job.")


def _setting_reason(need, code):
    if "CLAVAIN_LAUNCH_CHECK_CMD" in os.environ:
        what = "CLAVAIN_LAUNCH_CHECK_CMD is set for this session, but it doesn't give a launch checker that can run"
        fix = ("start sessions with the full path of a working checker in it. Or start them without it, so that "
               "~/.config/clavain/neon-guard.json counts")
    else:
        what = "~/.config/clavain/neon-guard.json is missing, can't be read, or doesn't give a launch checker that can run"
        fix = 'make it a plain, readable file (no link, and not in a linked folder) with {"version": 1, "check_cmd": "/full/path/to/checker"}, for a checker that can run'
    return (f"Codex helper launch refused: {what} ({code}). A {need} Codex helper starts only when that checker offers Codex. "
            f"The computer's owner can {fix}. To turn this guard off instead, start sessions with CLAVAIN_NEON_HELPER_GATE=0. "
            "Until then, use another plan that is open, unless the owner named this model, or hold this helper. Don't relabel the job.")


def _check_codex_helper(args, call_id, hook_started):
    """The one rule, and a log line for each launch. With no setting, launches it doesn't cover leave no trace."""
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
    is_target_launch = bool(ticket_state == "matched" and need in TARGET_NEEDS and kind not in ("review", "fix-check"))

    def finish(decision, outcome, reason=None, *, outage_code=None, advice_source=None,
               advised_first=None, exception_code=None,
               exception_rule=None, timeout_budget_ms=None, states=None):
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 3)
        recorded = _append_record({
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
            "neon_state": (states or {}).get("neon"),
            "codex_state": (states or {}).get("codex"),
            "exception_code": exception_code,
            "exception_rule": exception_rule,
            "timeout_budget_ms": timeout_budget_ms,
            "check_ms": elapsed_ms,
        })
        if outcome == "allow_proven_exception" and not recorded:
            return ("Codex helper launch refused: a recorded exception covers it, but the pass couldn't be written to the guard's "
                    "log, and an exception counts only when recorded. Make the log writable, then launch again.")
        return reason

    cfg_status, check_cmd, cfg_code = resolve_checker_config()
    if cfg_code == "checker_config_missing" and not is_target_launch:
        return None
    if cfg_status != "ok":
        _emit_stderr(f"neon-helper-gate: config_error code={cfg_code}")
        if is_target_launch:
            return finish("deny", "deny_check_broken", _setting_reason(need, cfg_code), outage_code=cfg_code)
        return finish("allow", "allow_checker_config_error", outage_code=cfg_code)

    if ticket_state == "no_ticket":
        return finish("allow", "allow_no_ticket")
    if ticket_state != "matched":
        return finish("allow", "allow_unreadable_ticket")

    if kind in ("review", "fix-check") or need == "review":
        return finish("allow", "allow_review_claim_non_review_role")

    if need in NON_TARGET_NEEDS or need not in TARGET_NEEDS:
        return finish("allow", "allow_non_target_claimed")

    timeout_s = _compute_timeout_s(hook_t0)
    choices, states, broken = run_check_plans(need, timeout_s, check_cmd)
    first = choices[0] if choices else None
    seen = dict(
        advice_source="live_check_plans",
        advised_first=f"{first['plan']}:{first['model']}/{first['effort']}" if first else None,
        timeout_budget_ms=int(round(timeout_s * 1000.0)),
        states=states,
    )
    if broken is not None:
        return finish("deny", "deny_check_broken", _broken_reason(need, broken), outage_code=broken, **seen)

    offered = any(c["plan"] == "codex" for c in choices)
    if offered and not _is_neon_high(first):
        return finish("allow", "allow_neon_not_first", **seen)

    who = dict(bead=bead, client_request_id=client_request_id, role=role, model=_safe_short(target.get("model")), now_ms=_now_ms())
    entries = load_exceptions(_exceptions_path())
    exc_code, exc_rule = match_exception(entries, codes=(NAMED,), **who)
    if exc_code is None:
        exc_code, exc_rule = match_exception(entries, **who)
    seen.update(exception_code=exc_code, exception_rule=exc_rule)

    named_and_open = exc_code == NAMED and states.get("codex") == "open"
    if (offered and exc_code is not None) or named_and_open:  # read_answer lets a plan be offered only while its own state is open
        return finish("allow", "allow_proven_exception", **seen)

    if exc_code == NAMED:
        use = "The owner named this model, so hold this helper until Codex is open. Use another plan only if the owner allows it."
    elif first:
        use = (f"Use the first plan it lists: {first['plan']}, {first['model']} at {first['effort']}. "
               "If the owner named this model, hold this helper instead.")
    else:
        use = "It lists no plan now: hold this helper and continue other authorized work."
    if exc_code is not None:
        outcome, why = "deny_exception_codex_held", (
            f"the launch check doesn't offer Codex for {need} work now, and the recorded exception ({exc_code}) doesn't cover that")
    elif offered:
        outcome, why = "deny_prefer_neon", f"the launch check lists Neon High first for {need} work, and no recorded exception applies"
    else:
        outcome, why = "deny_codex_not_offered" if first else "deny_advice_wait", (
            f"the launch check doesn't offer Codex for {need} work now")
    return finish("deny", outcome, f"Codex helper launch refused: {why}. {use} Run the launch checker (--for {need}) "
                  "again before the next launch. Don't relabel the job.", **seen)
