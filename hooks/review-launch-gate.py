#!/usr/bin/env python3
"""PreToolUse: guard delegate_task launches against forbidden models and review-round limits.

1. Refuses any delegate_task call requesting a forbidden model (the GPT 6.2 family or
   any model marked status: forbidden in config/routing.yaml), regardless of role,
   with no silent fallback.
2. For calls with role "review", enforces the review-round limit. The first
   non-blank line of the task must read:

  Review: bead=<id> round=<n> class=prototype|live|protected [stage=plan] [replaces=<id>] [approved="..."]

Counting and limits live in scripts/review-round-limit.py. A launch that belongs to
an experiment registered with scripts/review-experiment.py needs no such line and
is recorded apart from reviews. Any error on a review call refuses it.

A session can run this hook twice for one launch, from the plugin and from its own
settings. Both copies see the same tool call, so that launch is counted once.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time

FORMAT = ('Review: bead=<id> round=<n> class=prototype|live|protected '
          '[stage=plan] [replaces=<clientRequestId or @n>] [approved="<where mk chose one more round>"]')
TOKEN = re.compile(r'\s+([a-z]+)=("[^"]*"|[^\s"]+)')
BEAD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
KEYS = {"bead", "round", "class", "stage", "replaces", "approved"}
# Same family rule as scripts/eval-skill-routing.py: any provider prefix, never gpt-6.20.
FORBIDDEN_GPT62 = re.compile(r"(?:^|[/:\s])gpt[-_]?0*6[._-]0*2(?=$|[^0-9])", re.I)
CODEX_MODEL = re.compile(r"(?:^|[/:\s])(?:gpt-|codex[/:\s])", re.I)
DATED_MODEL = re.compile(r"^(.+)-(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})$")
POLICY_MAX_BYTES = 1 << 20
POLICY_SECONDS = 2  # hooks.json allows 10 for the policy and the review count together


def load_script(name, filename):
    """Import a sibling script without writing bytecode into an installed plugin."""
    sys.dont_write_bytecode = True
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location(name, scripts / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def model_names(value):
    """Every name a model string may carry: the whole string and each provider-separated part."""
    whole = value.strip().lower().split("[", 1)[0].strip()
    names = {whole, *re.split(r"[/:\s]+", whole)} - {""}
    return names | {match.group(1) for match in map(DATED_MODEL.match, names) if match}


def read_policy_text(path):
    """Read a regular file of bounded size. A FIFO or device is refused without blocking."""
    with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("routing policy is not a regular file")
        data = stream.read(POLICY_MAX_BYTES + 1)
    if len(data) > POLICY_MAX_BYTES:
        raise ValueError("routing policy is too large")
    return data.decode("utf-8")


def policy_forbidden_models():
    """Lowercase model IDs marked status: forbidden in routing.yaml.

    Empty when the policy cannot be read in time: the GPT 6.2 rule and the
    review-round limit do not depend on it.
    """
    def expire(signum, frame):
        raise TimeoutError("routing policy took too long")

    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, POLICY_SECONDS)
        try:
            catalog = load_script("model_catalog", "model_catalog.py")
            raw = catalog.parse_policy_text(read_policy_text(catalog.resolve_policy_path()))
            return {model.lower() for model in catalog.ModelCatalog.from_dict(raw).forbidden_models()}
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except Exception:
        return set()
    finally:
        signal.signal(signal.SIGALRM, previous)


def forbidden_model_reason(args):
    """Return a refusal reason if delegate_task requests a forbidden model, else None."""
    target = args.get("target")
    requested = [target.get("model") if isinstance(target, dict) else None, args.get("model")]
    requested = [model for model in requested if isinstance(model, str) and model.strip()]
    if not requested:
        return None
    blocked = next((model for model in requested if FORBIDDEN_GPT62.search(model.strip())), None)
    if blocked is None:  # the policy is read only after the built-in rule has passed
        forbidden = policy_forbidden_models()
        blocked = next((model for model in requested if model_names(model) & forbidden), None)
    if blocked is None:
        return None
    return (f"Dispatch refused: model '{blocked}' is forbidden by policy "
            "(the GPT 6.2 family is prohibited as primary or fallback; use an "
            "allowed model from config/routing.yaml). No fallback applied.")


def parse_header(task):
    """The header's fields, or None when the line is missing or wrong."""
    if not isinstance(task, str):
        return None
    line = next((line.strip() for line in task.splitlines() if line.strip()), "")
    if not line.startswith("Review:"):
        return None
    rest, fields, at = line[len("Review:"):], {}, 0
    while at < len(rest):
        match = TOKEN.match(rest, at)
        if not match or match.group(1) not in KEYS or match.group(1) in fields:
            return None
        value = match.group(2)
        fields[match.group(1)] = value[1:-1].strip() if value.startswith('"') else value
        at = match.end()
    if (not BEAD.fullmatch(fields.get("bead", ""))
            or not re.fullmatch(r"[1-9][0-9]{0,2}", fields.get("round", ""))
            or fields.get("class") not in ("prototype", "live", "protected")
            or fields.get("stage", "plan") != "plan"
            or any(not value for value in fields.values())):
        return None
    return fields


def delegate_call(payload):
    """Return (antigravity, delegate_task arguments dict or None)."""
    call = payload.get("toolCall")
    antigravity = isinstance(call, dict)
    if antigravity:
        name, args = call.get("name"), call.get("args")
        if name == "call_mcp_tool" and isinstance(args, dict):
            name, args = args.get("ToolName"), args.get("Arguments")
    else:
        name, args = payload.get("tool_name"), payload.get("tool_input")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = None
    if isinstance(name, str) and name.endswith("delegate_task") and isinstance(args, dict):
        return antigravity, args
    return antigravity, None


def review_call(payload):
    """Return (antigravity, delegate_task arguments when this is a review)."""
    antigravity, args = delegate_call(payload)
    if args is not None and args.get("role") == "review":
        return antigravity, args
    return antigravity, None


def tool_call(payload):
    """The same value in every copy of this hook that sees this call, or None when the host does not name its calls."""
    ids = [payload.get("session_id"), payload.get("tool_use_id")]
    if not all(isinstance(value, str) and value for value in ids):
        return None
    return hashlib.sha256(json.dumps(ids).encode("utf-8")).hexdigest()


def admit(args, call=None):
    fields = parse_header(args.get("task"))
    if fields is None:
        experiments = load_script("review_experiment", "review-experiment.py")
        try:
            if experiments.admit(args.get("task"), args.get("clientRequestId"), experiments.default_folder(), call):
                return None
        except experiments.ExperimentRefused as refusal:
            return str(refusal)
        return f"the first line of a review task must be:\n{FORMAT}"
    limiter = load_script("review_round_limit", "review-round-limit.py")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"
    reviews = Path(os.environ.get("CLAVAIN_REVIEW_RECEIPT_DIR") or state / "reviews")
    ledger = Path(os.environ.get("CLAVAIN_DISPATCH_RECEIPT_FILE") or state / "dispatch-receipts.jsonl")
    request = args.get("clientRequestId")
    try:
        limiter.admit_launch(fields["bead"], ledger, reviews, stage=fields.get("stage", "code"),
                             review_class=fields["class"], declared_round=int(fields["round"]),
                             client_request_id=request if isinstance(request, str) and request else None,
                             replaces=fields.get("replaces"), approved=fields.get("approved"), tool_call=call)
    except limiter.LaunchRefused as refusal:
        return str(refusal)
    return None


def is_codex_target(args):
    """True only when delegate_task explicitly targets Codex or a GPT model."""
    target = args.get("target")
    if isinstance(target, dict):
        for key in ("providerInstanceId", "driverKind"):
            val = target.get(key)
            if isinstance(val, str) and ("codex" in val.strip().lower() or val.strip().lower() == "openai"):
                return True
        model = target.get("model")
        if isinstance(model, str) and CODEX_MODEL.search(model.strip()):
            return True
    top_model = args.get("model")
    return isinstance(top_model, str) and bool(CODEX_MODEL.search(top_model.strip()))


def _record_neon_gate_fault(call_id, error):
    """Best-effort trace when neon_helper_gate is missing, broken, or raises. Never emits private text."""
    err_type = type(error).__name__
    try:
        sys.stderr.write(f"neon-helper-gate: fault error={err_type}\n")
    except OSError:
        pass
    try:
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"
        state.mkdir(parents=True, exist_ok=True)
        if state.is_symlink():
            raise OSError("symlink_state_dir")
        path = state / "neon-guard.jsonl"
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            rec = {
                "schema_version": 1,
                "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                "call_id": call_id,
                "is_target_launch": None,
                "decision": "allow",
                "outcome": "allow_gate_fault",
                "error_type": err_type,
            }
            os.write(fd, (json.dumps(rec, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as log_err:
        try:
            sys.stderr.write(f"neon-helper-gate: log_write_failed error={type(log_err).__name__}\n")
        except OSError:
            pass


def main():
    hook_started = time.monotonic()
    try:
        payload = json.load(sys.stdin)
        antigravity, args = delegate_call(payload)
    except Exception:  # not a payload we can read
        return
    reason = None
    if args is not None:
        reason = forbidden_model_reason(args)
        if reason is None and args.get("role") == "review":
            try:
                review_reason = admit(args, tool_call(payload))
            except Exception as error:
                # Name the failure only: receipts may contain private data.
                review_reason = f"cannot check the review-round limit ({type(error).__name__})."
            if review_reason is not None:
                reason = f"Review launch refused: {review_reason}"
        elif reason is None and os.environ.get("CLAVAIN_NEON_HELPER_GATE", "1") != "0" and is_codex_target(args):
            call = tool_call(payload)
            try:
                gate = load_script("neon_helper_gate", "neon_helper_gate.py")
                reason = gate.check_codex_helper(args, call, hook_started=hook_started)
            except Exception as error:
                reason = None  # S1(a): never block a launch today's guard allows due to gate fault
                _record_neon_gate_fault(call, error)
    if antigravity:
        print(json.dumps({"decision": "allow"} if reason is None else {"decision": "deny", "reason": reason}))
    elif reason is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
