#!/usr/bin/env python3
"""Served model for a finished `claude -p --output-format stream-json` run.

The requested model is not evidence of the model that answered: the provider can
hand a request on to another model. Every assistant message in the stream names
the model that produced it, so this reads the events that dispatch retained and
prints one JSON object:

  observed_model, observed_models, observed_effort, observed_source,
  observed_model_matches_requested, observed_model_turns,
  observed_model_stretches, mixed_models, provider_fallback, model_mismatch,
  evidence_incomplete

`provider_fallback` is {requested, served} when the routing catalog lists the
pair in dispatch.provider_fallbacks. `model_mismatch` is true for any other
difference. An alias is compared as the concrete ID that dispatch launches for
it. `mixed_models` is true when more than one model answered; such a run is not
evidence about any single model. `observed_model_turns` lists, in order, each stretch of consecutive
answers from one model, because a session stays on the model it fell back to. It
holds the first MAX_LISTED; `observed_model_stretches` is the full count, and
`observed_models` holds the last MAX_LISTED. `evidence_incomplete` is true when
an event could not be read or an answer names no model. Such a run may show a
mismatch, but it is never a match.
`observed_effort` comes from the session transcript (claude_session_effort.py).
It is one effort only when every answer in the stream ran at it, else "mixed" or
"unknown" with `observed_effort_reason`.
Missing evidence is "unknown", never a match. Always exits 0.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_session_effort  # noqa: E402
import model_catalog  # noqa: E402

# dispatch keeps 8 KiB of this output, and cut-off JSON would hide a mismatch.
# The caps apply to what is printed; every comparison uses the full names.
MAX_LISTED = 20
MAX_NAME = 120


def records(path, unreadable):
    """Yield each JSON object. Append to `unreadable` for a line that is not one."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except (ValueError, RecursionError):
                value = None
            if isinstance(value, dict):
                yield value
            else:
                unreadable.append("line")


def served_turns(path, unreadable, sessions=None, answers=None):
    """Stretches of consecutive main-loop answers: [{model, turns}, ...].

    Fills `sessions` with each session ID and `answers` with {answer ID: model}.
    """
    stretches = []
    last_id = None
    for event in records(path, unreadable):
        # A parent tool use marks a subagent, which has its own model.
        if event.get("type") != "assistant" or event.get("parent_tool_use_id"):
            continue
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
        if not isinstance(model, str) or not model.strip():
            unreadable.append("model")
            continue
        # The CLI labels its own error text "<synthetic>"; no model answered.
        if model.startswith("<"):
            continue
        # One answer is streamed as several events that share a message ID.
        message_id = message.get("id")
        same_answer = message_id is not None and message_id == last_id
        last_id = message_id
        if sessions is not None:
            sessions.add(str(event.get("session_id")))
            answers[message_id if isinstance(message_id, str) else None] = model
        if not stretches or stretches[-1]["model"] != model:
            stretches.append({"model": model, "turns": 1})
        elif not same_answer:
            stretches[-1]["turns"] += 1
    return stretches


def raw_from_ledger(ledger, dispatch_id, unreadable):
    """Raw stream that claude_usage.py kept for this dispatch's last invocation."""
    invocation = None
    for record in records(ledger, unreadable):
        if record.get("dispatch_id") == dispatch_id and isinstance(record.get("invocation_id"), str):
            invocation = record["invocation_id"]
    return f"{ledger}.{invocation}.raw.jsonl" if invocation else None


def printable(name):
    """A model name in at most MAX_NAME characters that JSON never escapes."""
    return re.sub(r"[^\w.:/@\[\]-]", "?", name[:MAX_NAME], flags=re.ASCII)


def unknown(reason, incomplete=False):
    return {"observed_model": "unknown", "observed_effort": "unknown",
            "observed_source": "unavailable", "observed_reason": reason,
            "observed_model_matches_requested": None, "mixed_models": None,
            "provider_fallback": None, "model_mismatch": False,
            "evidence_incomplete": incomplete}


def observe(path, requested, policy, unreadable):
    sessions, answers = set(), {}
    turns = served_turns(path, unreadable, sessions, answers)
    # Each model once, ordered by its latest answer.
    models = list(dict.fromkeys(t["model"] for t in reversed(turns)))[::-1]
    if not models:
        return unknown("no assistant message names a model", bool(unreadable))
    catalog = model_catalog.load_catalog(policy)
    wanted = requested
    if requested:
        try:
            wanted = catalog.claude_launch_model(requested)
        except ValueError:
            pass  # An ID that the catalog refuses can only match itself.
    if len(sessions) == 1 and not unreadable:
        effort, why = claude_session_effort.session_effort(*sessions, expected=answers)
    else:
        effort, why = "unknown", "the retained output does not name one readable session"
    same = model_catalog.same_model
    other = [m for m in models if not same(m, wanted)]
    unlisted = [m for m in other if not catalog.is_provider_fallback(wanted, m)]
    fallback = other[-1] if requested and other and not unlisted else None
    result = {"observed_model": printable(models[-1]),
              "observed_models": [printable(m) for m in models[-MAX_LISTED:]],
              "observed_model_turns": [{**t, "model": printable(t["model"])} for t in turns[:MAX_LISTED]],
              "observed_model_stretches": len(turns),
              "observed_effort": effort, "observed_source": "claude-stream",
              "observed_model_matches_requested": not other if requested else None,
              "mixed_models": len(models) > 1,
              "provider_fallback": {"requested": printable(wanted), "served": printable(fallback)} if fallback else None,
              "model_mismatch": bool(requested and unlisted),
              "evidence_incomplete": bool(unreadable)}
    if why:
        result["observed_effort_reason"] = why
    if unreadable:
        # An event that cannot be read may name another model.
        result["observed_reason"] = f"{len(unreadable)} event(s) could not be read"
        if not other:
            result["observed_model_matches_requested"] = None
        if len(models) == 1:
            result["mixed_models"] = None
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("events", nargs="?", default="")
    parser.add_argument("--ledger", default="")
    parser.add_argument("--dispatch-id", default="")
    parser.add_argument("--requested-model", default="")
    parser.add_argument("--policy", default=None)
    args = parser.parse_args()
    unreadable = []
    try:
        path = raw_from_ledger(args.ledger, args.dispatch_id, unreadable) if args.ledger else args.events
        result = observe(path, args.requested_model, args.policy, unreadable) if path else unknown("no event stream")
    except (OSError, ValueError) as exc:
        result = unknown(type(exc).__name__)
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
