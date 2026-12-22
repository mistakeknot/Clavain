#!/usr/bin/env python3
"""PreToolUse: guard delegate_task launches against forbidden models and review-round limits.

1. Refuses any delegate_task call requesting a forbidden model (gpt-6.2* or any
   model marked status: forbidden in config/routing.yaml), regardless of role,
   with no silent fallback.
2. For calls with role "review", enforces the review-round limit. The first
   non-blank line of the task must read:

  Review: bead=<id> round=<n> class=prototype|live|protected [stage=plan] [replaces=<id>] [approved="..."]

Counting and limits live in scripts/review-round-limit.py. Any error on a review
call refuses it.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

FORMAT = ('Review: bead=<id> round=<n> class=prototype|live|protected '
          '[stage=plan] [replaces=<clientRequestId or @n>] [approved="<where mk chose one more round>"]')
TOKEN = re.compile(r'\s+([a-z]+)=("[^"]*"|[^\s"]+)')
BEAD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
KEYS = {"bead", "round", "class", "stage", "replaces", "approved"}
FORBIDDEN_GPT62 = re.compile(r"^gpt-0*6[._-]0*2(?:[._-]|$)")
DATED_MODEL = re.compile(r"^(.+)-[0-9]{8}$")


def normalize_model(value):
    """Normalize a model string for policy comparison."""
    norm = value.strip().lower()
    for prefix in ("openai/", "anthropic/", "codex:", "claude:"):
        if norm.startswith(prefix):
            norm = norm[len(prefix):]
            break
    if "[" in norm:
        norm = norm.split("[", 1)[0]
    return norm.strip()


def policy_forbidden_models():
    """Return lowercase model IDs marked status: forbidden in routing.yaml, if readable."""
    env_policy = os.environ.get("CLAVAIN_ROUTING_POLICY") or os.environ.get("CLAVAIN_ROUTING_CONFIG")
    path = Path(env_policy) if env_policy else Path(__file__).resolve().parent.parent / "config" / "routing.yaml"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):  # unreadable policy: the gpt-6.2 rule still applies
        return set()
    forbidden = set()
    section = subsection = current = ""
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            section = stripped[:-1] if stripped.endswith(":") else ""
            subsection = current = ""
            continue
        if section != "dispatch":
            continue
        if indent == 2:
            subsection = stripped[:-1] if stripped.endswith(":") else ""
            current = ""
            continue
        if subsection != "models":
            continue
        if indent == 4 and ":" in stripped:
            key, rest = stripped.split(":", 1)
            current = normalize_model(key.strip().strip("'\""))
            if re.search(r"status:\s*['\"]?forbidden['\"]?(?:\s|,|\}|#|$)", rest, re.I):
                forbidden.add(current)
        elif indent >= 6 and current and re.match(r"status:\s*['\"]?forbidden['\"]?(?:\s|#|$)", stripped, re.I):
            forbidden.add(current)
    return forbidden


def forbidden_model_reason(args):
    """Return a refusal reason if delegate_task requests a forbidden model, else None."""
    candidates = []
    target = args.get("target")
    if isinstance(target, dict) and isinstance(target.get("model"), str):
        candidates.append(target["model"])
    if isinstance(args.get("model"), str):
        candidates.append(args["model"])
    if not candidates:
        return None
    forbidden = policy_forbidden_models()
    for raw in candidates:
        norm = normalize_model(raw)
        if not norm:
            continue
        base = DATED_MODEL.match(norm)
        base_id = base.group(1) if base else norm
        if FORBIDDEN_GPT62.match(norm) or norm in forbidden or base_id in forbidden:
            return (f"Dispatch refused: model '{raw}' is forbidden by policy "
                    "(gpt-6.2 is prohibited as primary or fallback; use an allowed model "
                    "such as gpt-6.3-astra). No fallback applied.")
    return None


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


def admit(args):
    fields = parse_header(args.get("task"))
    if fields is None:
        return f"the first line of a review task must be:\n{FORMAT}"
    sys.dont_write_bytecode = True  # an installed plugin directory stays untouched
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location("review_round_limit", scripts / "review-round-limit.py")
    limiter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(limiter)
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"
    reviews = Path(os.environ.get("CLAVAIN_REVIEW_RECEIPT_DIR") or state / "reviews")
    ledger = Path(os.environ.get("CLAVAIN_DISPATCH_RECEIPT_FILE") or state / "dispatch-receipts.jsonl")
    request = args.get("clientRequestId")
    try:
        limiter.admit_launch(fields["bead"], ledger, reviews, stage=fields.get("stage", "code"),
                             review_class=fields["class"], declared_round=int(fields["round"]),
                             client_request_id=request if isinstance(request, str) and request else None,
                             replaces=fields.get("replaces"), approved=fields.get("approved"))
    except limiter.LaunchRefused as refusal:
        return str(refusal)
    return None


def main():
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
                review_reason = admit(args)
            except Exception as error:
                # Name the failure only: receipts may contain private data.
                review_reason = f"cannot check the review-round limit ({type(error).__name__})."
            if review_reason is not None:
                reason = f"Review launch refused: {review_reason}"
    if antigravity:
        print(json.dumps({"decision": "allow"} if reason is None else {"decision": "deny", "reason": reason}))
    elif reason is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
