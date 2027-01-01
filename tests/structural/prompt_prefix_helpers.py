"""Serialized prompt-prefix stability comparators for Claude and Codex wire requests.

Used by offline structural tests (with fixtures and Clavain startup renders) and
by the zero-API-cost loopback CLI smoke verifier (tests/smoke/test_prompt_prefix_wire.py).
"""

from __future__ import annotations

import json
from typing import Any


def canonical_json(obj: Any) -> str:
    """Deterministic UTF-8 JSON representation for byte-level comparisons."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def normalize_claude_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Normalize only Anthropic's rolling `cache_control` cursor on a prior message.

    When Anthropic's rolling prompt-cache breakpoint advances from an earlier
    message to a later message, Claude Code drops `cache_control` from the
    earlier block and may collapse a single-text-block list
    `[{"type": "text", "text": "..."}]` to its equivalent plain string `"..."`.
    Any change to role, text, block count, block order, tool ids/inputs, or
    non-`cache_control` fields remains visible and causes a mismatch.
    """
    out = {k: v for k, v in msg.items() if k != "content"}
    content = msg.get("content")
    if isinstance(content, list):
        cleaned = []
        for blk in content:
            if isinstance(blk, dict):
                cleaned.append({k: v for k, v in blk.items() if k != "cache_control"})
            else:
                cleaned.append(blk)
        if (
            len(cleaned) == 1
            and isinstance(cleaned[0], dict)
            and cleaned[0].get("type") == "text"
            and set(cleaned[0].keys()) == {"type", "text"}
            and isinstance(cleaned[0]["text"], str)
        ):
            out["content"] = cleaned[0]["text"]
        else:
            out["content"] = cleaned
    else:
        out["content"] = content
    return out


def compare_claude_prefix(prev_body: dict[str, Any], curr_body: dict[str, Any]) -> list[str]:
    """Compare the shared prompt opening of two consecutive Claude Messages API requests.

    Returns an empty list when the opening is steady, or a list of human-readable
    violation descriptions naming each changed prefix component.
    """
    diffs: list[str] = []

    if prev_body.get("model") != curr_body.get("model"):
        diffs.append(f"model changed: {prev_body.get('model')!r} -> {curr_body.get('model')!r}")

    # 1. System blocks must stay byte-identical.
    if canonical_json(prev_body.get("system", [])) != canonical_json(curr_body.get("system", [])):
        diffs.append("system changed between consecutive turns")

    # 2. Tools: non-deferred tools must stay byte-identical in order; already-declared
    #    deferred tools must remain deferred and unmodified; newly appended
    #    `defer_loading: true` tools (ToolSearch) are cache-preserving.
    prev_tools = prev_body.get("tools", [])
    curr_tools = curr_body.get("tools", [])
    prev_non_defer = [t for t in prev_tools if not (isinstance(t, dict) and t.get("defer_loading"))]
    curr_non_defer = [t for t in curr_tools if not (isinstance(t, dict) and t.get("defer_loading"))]
    if canonical_json(prev_non_defer) != canonical_json(curr_non_defer):
        prev_names = [t.get("name") for t in prev_non_defer if isinstance(t, dict)]
        curr_names = [t.get("name") for t in curr_non_defer if isinstance(t, dict)]
        diffs.append(
            f"tools (non-deferred) changed: prev={prev_names} curr={curr_names}"
        )

    prev_defer = {
        t.get("name"): t
        for t in prev_tools
        if isinstance(t, dict) and t.get("defer_loading")
    }
    curr_defer = {
        t.get("name"): t
        for t in curr_tools
        if isinstance(t, dict) and t.get("defer_loading")
    }
    for name, prev_tool in sorted(prev_defer.items()):
        if name not in curr_defer:
            diffs.append(f"tools (deferred) removed or un-deferred: {name}")
        elif canonical_json(prev_tool) != canonical_json(curr_defer[name]):
            diffs.append(f"tools (deferred) schema changed: {name}")

    # 3. Prior messages must be append-only and byte-identical (ignoring rolling cache_control).
    prev_msgs = prev_body.get("messages", [])
    curr_msgs = curr_body.get("messages", [])
    if not prev_msgs:
        diffs.append("prev messages is empty")
        return diffs
    if len(curr_msgs) < len(prev_msgs):
        diffs.append(f"messages shrunk: {len(prev_msgs)} -> {len(curr_msgs)}")
        return diffs

    for idx in range(len(prev_msgs)):
        norm_prev = normalize_claude_message(prev_msgs[idx])
        norm_curr = normalize_claude_message(curr_msgs[idx])
        if canonical_json(norm_prev) != canonical_json(norm_curr):
            role = prev_msgs[idx].get("role", "?")
            diffs.append(f"messages[{idx}] ({role}) mutated between consecutive turns")

    return diffs


CODEX_PREFIX_SCALAR_KEYS = (
    "instructions",
    "model",
    "prompt_cache_key",
    "reasoning",
    "parallel_tool_calls",
    "tool_choice",
    "tools",
    "text",
    "include",
    "store",
)


def compare_codex_prefix(prev_body: dict[str, Any], curr_body: dict[str, Any]) -> list[str]:
    """Compare the shared prompt opening of two consecutive Codex Responses API requests.

    Out-of-band telemetry fields (e.g. `client_metadata.turn_id`) are ignored.
    Returns an empty list when the opening is steady, or a list of violation strings.
    """
    diffs: list[str] = []

    for key in CODEX_PREFIX_SCALAR_KEYS:
        if canonical_json(prev_body.get(key)) != canonical_json(curr_body.get(key)):
            diffs.append(f"{key} changed between consecutive turns")

    prev_input = prev_body.get("input", [])
    curr_input = curr_body.get("input", [])
    if not prev_input:
        diffs.append("prev input is empty")
        return diffs
    if len(curr_input) < len(prev_input):
        diffs.append(f"input shrunk: {len(prev_input)} -> {len(curr_input)}")
        return diffs

    for idx in range(len(prev_input)):
        if canonical_json(prev_input[idx]) != canonical_json(curr_input[idx]):
            item_type = prev_input[idx].get("type", "?") if isinstance(prev_input[idx], dict) else "?"
            role = prev_input[idx].get("role", "-") if isinstance(prev_input[idx], dict) else "-"
            diffs.append(f"input[{idx}] ({item_type}/{role}) mutated between consecutive turns")

    return diffs
