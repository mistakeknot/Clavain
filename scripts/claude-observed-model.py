#!/usr/bin/env python3
"""Served model for a finished `claude -p --output-format stream-json` run.

The requested model is not evidence of the model that answered: the provider can
hand a request on to another model. Every assistant message in the stream names
the model that produced it, so this reads the events that dispatch retained and
prints one JSON object:

  observed_model, observed_models, observed_effort, observed_source,
  observed_model_matches_requested, observed_model_turns,
  observed_model_stretches, mixed_models, provider_fallback, model_mismatch

`provider_fallback` is {requested, served} when the routing catalog lists the
pair in dispatch.provider_fallbacks. `model_mismatch` is true for any other
difference. An alias is compared as the concrete ID that dispatch launches for
it. `mixed_models` is true when more than one model answered; such a run is not
evidence about any single model. `observed_model_turns` lists, in order, each stretch of consecutive
answers from one model, because a session stays on the model it fell back to. It
holds the first MAX_STRETCHES; `observed_model_stretches` is the full count.
Missing evidence is "unknown", never a match. Always exits 0.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_catalog  # noqa: E402

MAX_LINE = 8 << 20
# dispatch keeps 8 KiB of this output, and cut-off JSON would hide a mismatch.
MAX_STRETCHES = 40


def records(path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if len(line) > MAX_LINE:
                continue
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                yield value


def served_turns(path):
    """Stretches of consecutive main-loop answers: [{model, turns}, ...]."""
    stretches = []
    last_id = None
    for event in records(path):
        # A parent tool use marks a subagent, which has its own model.
        if event.get("type") != "assistant" or event.get("parent_tool_use_id"):
            continue
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
        # The CLI labels its own error text "<synthetic>"; no model answered.
        if not isinstance(model, str) or not model or model.startswith("<"):
            continue
        # One answer is streamed as several events that share a message ID.
        message_id = message.get("id")
        same_answer = message_id is not None and message_id == last_id
        last_id = message_id
        if not stretches or stretches[-1]["model"] != model:
            stretches.append({"model": model, "turns": 1})
        elif not same_answer:
            stretches[-1]["turns"] += 1
    return stretches


def raw_from_ledger(ledger, dispatch_id):
    """Raw stream that claude_usage.py kept for this dispatch's last invocation."""
    invocation = None
    for record in records(ledger):
        if record.get("dispatch_id") == dispatch_id and isinstance(record.get("invocation_id"), str):
            invocation = record["invocation_id"]
    return f"{ledger}.{invocation}.raw.jsonl" if invocation else None


def unknown(reason):
    return {"observed_model": "unknown", "observed_effort": "unknown",
            "observed_source": "unavailable", "observed_reason": reason,
            "observed_model_matches_requested": None, "mixed_models": None,
            "provider_fallback": None, "model_mismatch": False}


def observe(path, requested, policy):
    turns = served_turns(path)
    # Each model once, ordered by its latest answer.
    models = list(dict.fromkeys(t["model"] for t in reversed(turns)))[::-1]
    if not models:
        return unknown("no assistant message names a model")
    catalog = model_catalog.load_catalog(policy)
    wanted = requested
    if requested:
        try:
            wanted = catalog.claude_launch_model(requested)
        except ValueError:
            pass  # An ID that the catalog refuses can only match itself.
    same = model_catalog.same_model
    other = [m for m in models if not same(m, wanted)]
    unlisted = [m for m in other if not catalog.is_provider_fallback(wanted, m)]
    fallback = other[-1] if requested and other and not unlisted else None
    return {"observed_model": models[-1], "observed_models": models,
            "observed_model_turns": turns[:MAX_STRETCHES],
            "observed_model_stretches": len(turns),
            "observed_effort": "unknown", "observed_source": "claude-stream",
            "observed_model_matches_requested": not other if requested else None,
            "mixed_models": len(models) > 1,
            "provider_fallback": {"requested": wanted, "served": fallback} if fallback else None,
            "model_mismatch": bool(requested and unlisted)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("events", nargs="?", default="")
    parser.add_argument("--ledger", default="")
    parser.add_argument("--dispatch-id", default="")
    parser.add_argument("--requested-model", default="")
    parser.add_argument("--policy", default=None)
    args = parser.parse_args()
    try:
        path = raw_from_ledger(args.ledger, args.dispatch_id) if args.ledger else args.events
        result = observe(path, args.requested_model, args.policy) if path else unknown("no event stream")
    except (OSError, ValueError) as exc:
        result = unknown(type(exc).__name__)
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
