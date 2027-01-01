"""Prompt-prefix stability tests for Claude and Codex consecutive turns.

Verifies two invariants:
1. Clavain's own SessionStart / UserPromptSubmit hooks and skill catalog
   frontmatter produce deterministic, byte-identical output across repeated runs
   and wall-clock ticks.
2. Serialized wire-prefix comparators for Claude Messages API and Codex
   Responses API accept legitimate append-only turn progression (including
   Anthropic's rolling `cache_control` cursor and `defer_loading: true` tool
   loads) and fail loudly on any mutation to the opening (`system`, non-deferred
   `tools`, `instructions`, `additional_tools`, `prompt_cache_key`, or earlier
   messages/input items).
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from prompt_prefix_helpers import (
    canonical_json,
    compare_claude_prefix,
    compare_codex_prefix,
)

ROOT = Path(__file__).resolve().parents[2]
STARTUP_SCRIPT = ROOT / "scripts" / "startup.py"
SESSION_START_HOOK = ROOT / "hooks" / "session-start.sh"
CONTEXT_GATEWAY_HOOK = ROOT / "hooks" / "context-gateway.sh"
SKILLS_DIR = ROOT / "skills"

ALLOWED_ENV = ("PATH", "LANG", "LC_ALL")


def _scrub_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: os.environ[k] for k in ALLOWED_ENV if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("LC_ALL", "C.UTF-8")
    env["HOME"] = str(home)
    env["TMPDIR"] = str(home)
    if extra:
        env.update(extra)
    return env


def _make_git_project(tmp_path: Path) -> Path:
    proj = tmp_path / "project"
    proj.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        cwd=str(proj),
        check=True,
        capture_output=True,
    )
    (proj / "README.md").write_text("# sample\n", encoding="utf-8")
    return proj


def _claude_turn1_body(session_start_ctx: str) -> dict:
    return {
        "model": "claude-opus-5-6",
        "system": [
            {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1.358;"},
            {
                "type": "text",
                "text": "You are a Claude agent.",
                "cache_control": {"type": "ephemeral", "ttl": "1h"},
            },
            {
                "type": "text",
                "text": "Harness rules block.",
                "cache_control": {"type": "ephemeral", "ttl": "1h"},
            },
        ],
        "tools": [
            {
                "name": "Read",
                "description": "Read a file from disk.",
                "input_schema": {"type": "object", "properties": {"file_path": {"type": "string"}}},
            },
            {
                "name": "ToolSearch",
                "description": "Search deferred tools.",
                "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
            {
                "name": "DeferredToolPlaceholder",
                "description": "Keeps deferred loading active.",
                "input_schema": {"type": "object", "properties": {}},
                "defer_loading": True,
            },
        ],
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "<system-reminder>\nUser instructions.\n</system-reminder>"},
                    {"type": "text", "text": "Read note.txt and reply ok."},
                ],
            },
            {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": f"SessionStart hook additional context: {session_start_ctx}",
                        "cache_control": {"type": "ephemeral", "ttl": "1h"},
                    }
                ],
            },
        ],
    }


def _claude_turn2_steady(turn1: dict) -> dict:
    body = copy.deepcopy(turn1)
    # Anthropic rolling cache_control advances off messages[1] onto the newest turn.
    body["messages"][1]["content"] = turn1["messages"][1]["content"][0]["text"]
    # ToolSearch may insert a new deferred tool without busting the cache.
    body["tools"].insert(
        2,
        {
            "name": "WebFetch",
            "description": "Fetch a URL.",
            "input_schema": {"type": "object", "properties": {"url": {"type": "string"}}},
            "defer_loading": True,
        },
    )
    body["messages"].extend(
        [
            {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
            {"role": "user", "content": "Now reply ok again."},
            {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": "UserPromptSubmit hook additional context: turn=2",
                        "cache_control": {"type": "ephemeral", "ttl": "1h"},
                    }
                ],
            },
        ]
    )
    return body


def _codex_turn1_body() -> dict:
    return {
        "model": "gpt-6.3-astra",
        "instructions": "",
        "tools": [],
        "prompt_cache_key": "session-cache-1",
        "reasoning": {"effort": "high"},
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "client_metadata": {
            "turn_id": "turn-001",
            "root_turn_id": "turn-001",
            "x-codex-turn-metadata": '{"turn_started_at_unix_ms":1798803955000}',
        },
        "input": [
            {
                "id": "at_001",
                "role": "developer",
                "type": "additional_tools",
                "tools": [
                    {
                        "type": "namespace",
                        "name": "functions",
                        "tools": [{"type": "function", "name": "list_agent_models", "parameters": {}}],
                    }
                ],
            },
            {
                "id": "msg_sys_1",
                "role": "developer",
                "type": "message",
                "content": [{"type": "input_text", "text": "You are Codex."}],
            },
            {
                "id": "msg_skills_1",
                "role": "developer",
                "type": "message",
                "content": [{"type": "input_text", "text": "<skills_instructions>\n- alpha\n</skills_instructions>"}],
            },
            {
                "id": "msg_agents_1",
                "role": "user",
                "type": "message",
                "content": [{"type": "input_text", "text": "# AGENTS.md instructions\nKeep prefix steady."}],
            },
            {
                "id": "msg_user_1",
                "role": "user",
                "type": "message",
                "content": [{"type": "input_text", "text": "Read note.txt and reply ok."}],
            },
        ],
    }


def _codex_turn2_steady(turn1: dict) -> dict:
    body = copy.deepcopy(turn1)
    body["client_metadata"]["turn_id"] = "turn-002"
    body["client_metadata"]["root_turn_id"] = "turn-002"
    body["client_metadata"]["x-codex-turn-metadata"] = '{"turn_started_at_unix_ms":1798803958000}'
    body["input"].extend(
        [
            {
                "id": "msg_asst_1",
                "role": "assistant",
                "type": "message",
                "content": [{"type": "output_text", "text": "ok"}],
            },
            {
                "id": "msg_user_2",
                "role": "user",
                "type": "message",
                "content": [{"type": "input_text", "text": "Now reply ok again."}],
            },
        ]
    )
    return body


# ---------------------------------------------------------------------------
# 1. Real Clavain startup hooks & skill catalog determinism
# ---------------------------------------------------------------------------


def test_startup_render_is_byte_identical_across_wall_clock_tick(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    proj = _make_git_project(tmp_path)
    env = _scrub_env(home)

    r1 = subprocess.run(
        [sys.executable, "-B", str(STARTUP_SCRIPT), "render", "--project", str(proj), "--telemetry"],
        cwd=str(proj),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r1.returncode == 0, r1.stderr
    time.sleep(1.1)
    r2 = subprocess.run(
        [sys.executable, "-B", str(STARTUP_SCRIPT), "render", "--project", str(proj), "--telemetry"],
        cwd=str(proj),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r2.returncode == 0, r2.stderr
    assert r1.stdout == r2.stdout, "startup.py render changed across consecutive invocations"

    p1 = json.loads(r1.stdout)
    ctx = p1["hookSpecificOutput"]["additionalContext"]
    assert isinstance(ctx, str) and len(ctx) > 0

    t1 = _claude_turn1_body(ctx)
    t2 = _claude_turn2_steady(t1)
    assert compare_claude_prefix(t1, t2) == []

    # Planted-mutation control: injecting a timestamp into Turn 2's copy of the opening MUST fail.
    mutated = copy.deepcopy(t2)
    mutated["messages"][1]["content"] = mutated["messages"][1]["content"] + " ts=1798804000"
    diffs = compare_claude_prefix(t1, mutated)
    assert any("messages[1]" in d for d in diffs), diffs


def test_session_start_hook_is_byte_identical_across_invocations(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    proj = _make_git_project(tmp_path)
    env = _scrub_env(home, {"CLAUDE_PROJECT_DIR": str(proj)})

    r1 = subprocess.run(
        ["bash", str(SESSION_START_HOOK)],
        cwd=str(proj),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    r2 = subprocess.run(
        ["bash", str(SESSION_START_HOOK)],
        cwd=str(proj),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stdout == r2.stdout
    parsed = json.loads(r1.stdout)
    assert parsed["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert parsed["hookSpecificOutput"]["additionalContext"]


def test_context_gateway_hook_is_silent_by_default(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = _scrub_env(home)
    for _ in range(2):
        res = subprocess.run(
            ["bash", str(CONTEXT_GATEWAY_HOOK)],
            input='{"prompt":"check status"}',
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res.returncode == 0
        assert res.stdout == ""


def test_skill_catalog_serialization_is_deterministic():
    def read_catalog() -> str:
        entries = []
        for skill_md in sorted(SKILLS_DIR.glob("*/SKILL.md")):
            text = skill_md.read_text(encoding="utf-8")
            lines = text.splitlines()
            assert lines and lines[0].strip() == "---", f"missing frontmatter in {skill_md}"
            end = lines.index("---", 1)
            entries.append((skill_md.parent.name, "\n".join(lines[1:end])))
        return canonical_json(entries)

    first = read_catalog()
    second = read_catalog()
    assert first == second
    assert len(json.loads(first)) > 0


# ---------------------------------------------------------------------------
# 2. Claude serialized prefix comparator + planted-mutation controls
# ---------------------------------------------------------------------------


def test_claude_steady_prefix_passes():
    t1 = _claude_turn1_body("Clavain startup is context only.")
    t2 = _claude_turn2_steady(t1)
    assert compare_claude_prefix(t1, t2) == []


def test_claude_detects_system_mutation():
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    t2["system"][2]["text"] += "\n- new-worktree (Git repository): /tmp/wt"
    diffs = compare_claude_prefix(t1, t2)
    assert any("system" in d for d in diffs), diffs


def test_claude_detects_non_deferred_tool_schema_mutation():
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    t2["tools"][0]["description"] = "Read a file (updated description)."
    diffs = compare_claude_prefix(t1, t2)
    assert any("tools (non-deferred)" in d for d in diffs), diffs


def test_claude_detects_non_deferred_tool_addition_and_removal():
    t1 = _claude_turn1_body("ctx")
    t2_add = _claude_turn2_steady(t1)
    t2_add["tools"].append({"name": "ExtraTool", "description": "x", "input_schema": {}})
    assert any("tools (non-deferred)" in d for d in compare_claude_prefix(t1, t2_add))

    t2_rem = _claude_turn2_steady(t1)
    t2_rem["tools"] = [t for t in t2_rem["tools"] if t["name"] != "Read"]
    assert any("tools (non-deferred)" in d for d in compare_claude_prefix(t1, t2_rem))


def test_claude_detects_tool_search_fallback_defer_loading_flip():
    """Simulates a retry fallback that drops ToolSearch and materializes deferred tools."""
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    t2["tools"] = [t for t in t2["tools"] if t["name"] not in ("ToolSearch", "DeferredToolPlaceholder")]
    for tool in t2["tools"]:
        tool.pop("defer_loading", None)
    diffs = compare_claude_prefix(t1, t2)
    assert any("tools (non-deferred)" in d for d in diffs), diffs
    assert any("tools (deferred)" in d for d in diffs), diffs


def test_claude_detects_existing_deferred_tool_mutation():
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    for tool in t2["tools"]:
        if tool["name"] == "DeferredToolPlaceholder":
            tool["description"] = "altered"
    diffs = compare_claude_prefix(t1, t2)
    assert any("tools (deferred) schema changed: DeferredToolPlaceholder" in d for d in diffs), diffs


@pytest.mark.parametrize("msg_index", [0, 1])
def test_claude_detects_opening_message_mutation(msg_index):
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    if msg_index == 0:
        t2["messages"][0]["content"][0]["text"] += " edited"
    else:
        t2["messages"][1]["content"] += " edited"
    diffs = compare_claude_prefix(t1, t2)
    assert any(f"messages[{msg_index}]" in d for d in diffs), diffs


def test_claude_detects_message_shrink():
    t1 = _claude_turn1_body("ctx")
    t2 = copy.deepcopy(t1)
    t2["messages"] = t2["messages"][:1]
    diffs = compare_claude_prefix(t1, t2)
    assert any("messages shrunk" in d for d in diffs), diffs


# ---------------------------------------------------------------------------
# 3. Codex serialized prefix comparator + planted-mutation controls
# ---------------------------------------------------------------------------


def test_codex_steady_prefix_passes():
    t1 = _codex_turn1_body()
    t2 = _codex_turn2_steady(t1)
    assert compare_codex_prefix(t1, t2) == []


def test_codex_detects_instructions_mutation():
    t1 = _codex_turn1_body()
    t2 = _codex_turn2_steady(t1)
    t2["instructions"] = "extra system prompt"
    diffs = compare_codex_prefix(t1, t2)
    assert any("instructions" in d for d in diffs), diffs


def test_codex_detects_prompt_cache_key_mutation():
    t1 = _codex_turn1_body()
    t2 = _codex_turn2_steady(t1)
    t2["prompt_cache_key"] = "different-session-key"
    diffs = compare_codex_prefix(t1, t2)
    assert any("prompt_cache_key" in d for d in diffs), diffs


def test_codex_detects_top_level_tools_mutation():
    t1 = _codex_turn1_body()
    t2 = _codex_turn2_steady(t1)
    t2["tools"] = [{"type": "function", "name": "extra"}]
    diffs = compare_codex_prefix(t1, t2)
    assert any("tools" in d for d in diffs), diffs


@pytest.mark.parametrize(
    ("idx", "label"),
    [
        (0, "additional_tools"),
        (2, "skills_instructions"),
        (3, "AGENTS.md"),
    ],
)
def test_codex_detects_opening_input_mutation(idx, label):
    t1 = _codex_turn1_body()
    t2 = _codex_turn2_steady(t1)
    if idx == 0:
        t2["input"][0]["tools"][0]["tools"][0]["name"] = "renamed_tool"
    else:
        t2["input"][idx]["content"][0]["text"] += f" mutated-{label}"
    diffs = compare_codex_prefix(t1, t2)
    assert any(f"input[{idx}]" in d for d in diffs), diffs


def test_codex_detects_input_shrink():
    t1 = _codex_turn1_body()
    t2 = copy.deepcopy(t1)
    t2["input"] = t2["input"][:2]
    diffs = compare_codex_prefix(t1, t2)
    assert any("input shrunk" in d for d in diffs), diffs


def test_empty_prev_payloads_are_rejected():
    assert any("prev messages is empty" in d for d in compare_claude_prefix({}, {}))
    assert any("prev input is empty" in d for d in compare_codex_prefix({}, {}))
