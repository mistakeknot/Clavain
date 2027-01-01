"""Serialized prompt-prefix stability comparators for Claude and Codex wire requests.

Preserves exact JSON object key order (`sort_keys=False`) because reordering keys
changes the serialized wire bytes and can invalidate provider prompt caches.

Used by offline structural tests (with fixtures and Clavain startup renders) and
by the zero-API-cost loopback CLI smoke verifier (tests/smoke/test_prompt_prefix_wire.py).
"""

from __future__ import annotations

import json
from typing import Any


def preserve_order_json(obj: Any) -> str:
    """Serialize to compact UTF-8 JSON while preserving exact object key order."""
    return json.dumps(obj, sort_keys=False, ensure_ascii=False, separators=(",", ":"))


def _normalize_claude_content(content: Any) -> Any:
    if not isinstance(content, list):
        return content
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
        return cleaned[0]["text"]
    return cleaned


def normalize_claude_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Normalize only Anthropic's rolling `cache_control` cursor on a prior message.

    Preserves top-level and nested key order. When Anthropic's rolling prompt-cache
    breakpoint advances from an earlier message to a later message, Claude Code
    drops `cache_control` from the earlier block and may collapse a single-text-block
    list `[{"type": "text", "text": "..."}]` to its equivalent plain string `"..."`.
    Any change to key order, role, text, block count, block order, tool ids/inputs,
    or non-`cache_control` fields remains visible and causes a mismatch.
    """
    return {
        k: (_normalize_claude_content(v) if k == "content" else v)
        for k, v in msg.items()
    }


def compare_claude_prefix(prev_body: dict[str, Any], curr_body: dict[str, Any]) -> list[str]:
    """Compare the shared prompt opening of two consecutive Claude Messages API requests.

    Returns an empty list when the opening is steady, or a list of human-readable
    violation descriptions naming each changed prefix component.
    """
    diffs: list[str] = []

    if prev_body.get("model") != curr_body.get("model"):
        diffs.append(f"model changed: {prev_body.get('model')!r} -> {curr_body.get('model')!r}")

    # 1. System blocks must stay byte-identical (including key order).
    if preserve_order_json(prev_body.get("system", [])) != preserve_order_json(curr_body.get("system", [])):
        diffs.append("system changed between consecutive turns")

    # 2. Tools: non-deferred tools must stay byte-identical in order (including key order);
    #    already-declared deferred tools must remain deferred, unmodified, and in relative
    #    order; newly inserted `defer_loading: true` tools (ToolSearch) are cache-preserving.
    prev_tools = prev_body.get("tools", [])
    curr_tools = curr_body.get("tools", [])
    prev_non_defer = [t for t in prev_tools if not (isinstance(t, dict) and t.get("defer_loading"))]
    curr_non_defer = [t for t in curr_tools if not (isinstance(t, dict) and t.get("defer_loading"))]
    if preserve_order_json(prev_non_defer) != preserve_order_json(curr_non_defer):
        prev_names = [t.get("name") for t in prev_non_defer if isinstance(t, dict)]
        curr_names = [t.get("name") for t in curr_non_defer if isinstance(t, dict)]
        diffs.append(
            f"tools (non-deferred) changed: prev={prev_names} curr={curr_names}"
        )

    prev_defer_list = [t for t in prev_tools if isinstance(t, dict) and t.get("defer_loading")]
    curr_defer_list = [t for t in curr_tools if isinstance(t, dict) and t.get("defer_loading")]
    prev_defer = {t.get("name"): t for t in prev_defer_list}
    curr_defer = {t.get("name"): t for t in curr_defer_list}
    for name, prev_tool in prev_defer.items():
        if name not in curr_defer:
            diffs.append(f"tools (deferred) removed or un-deferred: {name}")
        elif preserve_order_json(prev_tool) != preserve_order_json(curr_defer[name]):
            diffs.append(f"tools (deferred) schema changed: {name}")
    prev_defer_order = [t.get("name") for t in prev_defer_list]
    curr_existing_defer_order = [t.get("name") for t in curr_defer_list if t.get("name") in prev_defer]
    if len(curr_existing_defer_order) == len(prev_defer_order) and curr_existing_defer_order != prev_defer_order:
        diffs.append(f"tools (deferred) order changed: prev={prev_defer_order} curr={curr_existing_defer_order}")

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
        if preserve_order_json(norm_prev) != preserve_order_json(norm_curr):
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

    Preserves exact object key order on all prompt-affecting fields and prior input
    items. Out-of-band telemetry fields (e.g. `client_metadata.turn_id`) are ignored.
    Returns an empty list when the opening is steady, or a list of violation strings.
    """
    diffs: list[str] = []

    for key in CODEX_PREFIX_SCALAR_KEYS:
        if preserve_order_json(prev_body.get(key)) != preserve_order_json(curr_body.get(key)):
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
        if preserve_order_json(prev_input[idx]) != preserve_order_json(curr_input[idx]):
            item_type = prev_input[idx].get("type", "?") if isinstance(prev_input[idx], dict) else "?"
            role = prev_input[idx].get("role", "-") if isinstance(prev_input[idx], dict) else "-"
            diffs.append(f"input[{idx}] ({item_type}/{role}) mutated between consecutive turns")

    return diffs
