"""Effort that a finished Claude session recorded for each answer.

`claude -p` reports the served model in its output but not the effort. The CLI
writes the effort of every answer to the session transcript, so that file is
the evidence. The requested effort is not: settings can change what runs.

A required Claude review counts only when every main-loop answer ran at the
required effort. Anything this cannot prove is "unknown", with a reason.
"""
from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import re
import stat

SESSION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
EFFORT = re.compile(r"[a-z]{1,16}")


def transcript(session_id: str, env=None) -> Path | None:
    """The one regular file that holds this session, or None."""
    env = os.environ if env is None else env
    if not isinstance(session_id, str) or not SESSION.fullmatch(session_id):
        return None
    root = env.get("CLAUDE_CONFIG_DIR") or str(Path(env.get("HOME") or "/nonexistent") / ".claude")
    found = glob.glob(f"{glob.escape(root)}/projects/*/{session_id}.jsonl")
    if len(found) != 1 or not stat.S_ISREG(os.lstat(found[0]).st_mode):
        return None
    return Path(found[0])


def session_answers(session_id: str, env=None) -> tuple[dict, str]:
    """({message id: (model, effort)}, "") for the main loop, or ({}, reason)."""
    try:
        path = transcript(session_id, env)
    except OSError:
        path = None
    if path is None:
        return {}, "no single session transcript was found"
    return file_answers(path, session_id)


def file_answers(path, session_id: str) -> tuple[dict, str]:
    """session_answers for a transcript whose path is already known."""
    answers: dict = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    return {}, "the session transcript could not be read"
                # A sidechain is a subagent. "<synthetic>" is the CLI's own text.
                if entry.get("type") != "assistant" or entry.get("isSidechain"):
                    continue
                message = entry.get("message")
                message = message if isinstance(message, dict) else {}
                model, answer = message.get("model"), message.get("id")
                if isinstance(model, str) and model.startswith("<"):
                    continue
                effort, turn = entry.get("effort"), entry.get("perTurnEffort")
                if entry.get("sessionId") != session_id or not all(
                        isinstance(v, str) and v.strip() for v in (model, answer)):
                    return {}, "the session transcript has an answer without a session, model or ID"
                if not isinstance(effort, str) or not EFFORT.fullmatch(effort):
                    return {}, "the session transcript has an answer without an effort"
                if turn is not None and turn != effort or answers.get(answer, (model, effort)) != (model, effort):
                    return {}, "the session transcript records conflicting efforts or models for one answer"
                answers[answer] = (model, effort)
    except (OSError, ValueError, RecursionError):
        return {}, "the session transcript could not be read"
    return (answers, "") if answers else ({}, "the session transcript has no answer")


def session_effort(session_id: str, expected=None, env=None) -> tuple[str, str]:
    """(effort, "") when every answer ran at one effort, else ("mixed" or "unknown", reason).

    `expected` maps each answer ID in the retained output to its model. The
    transcript must hold exactly those answers.
    """
    answers, reason = session_answers(session_id, env)
    if reason:
        return "unknown", reason
    if expected is not None and {k: v[0] for k, v in answers.items()} != expected:
        return "unknown", "the session transcript and the retained output differ"
    efforts = sorted({effort for _, effort in answers.values()})
    if len(efforts) > 1:
        return "mixed", "the session ran at more than one effort: " + ", ".join(efforts)
    return efforts[0], ""
