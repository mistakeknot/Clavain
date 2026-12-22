#!/usr/bin/env python3
"""PreToolUse: apply the review-round limit to delegate_task reviews (mk-ua8z8).

Only calls with role "review" are looked at. The first non-blank line of the task
must read:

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


def review_call(payload):
    """Return (antigravity, delegate_task arguments when this is a review)."""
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
    if (isinstance(name, str) and name.endswith("delegate_task")
            and isinstance(args, dict) and args.get("role") == "review"):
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
        antigravity, args = review_call(payload)
    except Exception:  # not a payload we can read, so not known to be a review
        return
    reason = None
    if args is not None:
        try:
            reason = admit(args)
        except Exception as error:
            # Name the failure only: receipts may contain private data.
            reason = f"cannot check the review-round limit ({type(error).__name__})."
    if reason is not None:
        reason = f"Review launch refused: {reason}"
    if antigravity:
        print(json.dumps({"decision": "allow"} if reason is None else {"decision": "deny", "reason": reason}))
    elif reason is not None:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


if __name__ == "__main__":
    main()
