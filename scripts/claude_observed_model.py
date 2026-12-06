#!/usr/bin/env python3
"""Recover observed Claude model identities from this attempt's request messages."""

import argparse
import json
from pathlib import Path
import re

MAX_REQUESTS = 128
MESSAGE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
DATED_ID = re.compile(r"-[0-9]{8}$")


def roster_models():
    import yaml
    roster = Path(__file__).resolve().parents[1] / "config" / "roster-families.yaml"
    models = yaml.safe_load(roster.read_text(encoding="utf-8"))["models"]
    return {name for name, entry in models.items() if entry.get("lab") == "anthropic"}


def observe(path, requested, supported, *, finished=False):
    requests = {}
    sessions = set()
    missing_id = False
    finished_result = False
    damaged = False
    for line in path.open(encoding="utf-8", errors="replace"):
        if not line.endswith("\n"):
            damaged = True
            break  # an interrupted writer has not committed the last frame
        try:
            event = json.loads(line)
        except ValueError:
            damaged = True
            continue
        if not isinstance(event, dict) or event.get("parent_tool_use_id") is not None:
            continue
        if event.get("type") == "result":
            finished_result = event.get("subtype") == "success" and event.get("is_error") is False
        if event.get("type") == "assistant" and not event.get("error"):
            message = event.get("message")
        elif event.get("type") == "stream_event":
            partial = event.get("event")
            if not isinstance(partial, dict) or partial.get("type") != "message_start":
                continue
            message = partial.get("message")
        else:
            continue
        if not isinstance(message, dict) or message.get("model") == "<synthetic>":
            continue
        key, model = message.get("id"), message.get("model")
        if not isinstance(key, str) or not MESSAGE_ID.fullmatch(key):
            missing_id = True
            continue
        session = event.get("session_id")
        if isinstance(session, str) and session:
            sessions.add(session)
        if isinstance(model, str) and model:
            canonical = DATED_ID.sub("", model)
            requests.setdefault(key, set()).add(canonical if canonical in supported else "unknown")
        else:
            requests.setdefault(key, set())

    evidence = []
    for key, candidates in requests.items():
        model = next(iter(candidates)) if len(candidates) == 1 else "unknown"
        evidence.append({"message_id": key, "model": model})
    observed = sorted({entry["model"] for entry in evidence} - {"unknown"})
    reason = None
    if len(sessions) > 1:
        evidence, observed = [], []
        reason = "provider stream contains multiple sessions"
    elif missing_id or not evidence or any(entry["model"] == "unknown" for entry in evidence):
        reason = "missing, conflicting or unsupported request model evidence"
    elif len(observed) > 1:
        reason = "multiple observed request models"
    model = observed[0] if reason is None else "unknown"
    requested_identity = DATED_ID.sub("", requested)
    return {"observed_model": model, "observed_models": observed,
            "observed_requests": evidence[:MAX_REQUESTS],
            "observed_request_count": len(evidence),
            "observed_request_evidence_complete": finished and finished_result and not damaged and reason is None,
            "observed_effort": "unknown",
            "observed_source": "claude-request-messages" if evidence else "unavailable",
            "observed_reason": reason,
            "observed_model_matches_requested": (
                model == requested_identity if model != "unknown" and requested_identity in supported else None)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--requested-model", default="")
    parser.add_argument("--finished", action="store_true")
    args = parser.parse_args()
    try:
        models = roster_models()
    except (ImportError, OSError, KeyError, ValueError, TypeError):
        models = set()
    print(json.dumps(observe(args.events, args.requested_model, models, finished=args.finished),
                     separators=(",", ":")))


if __name__ == "__main__":
    main()
