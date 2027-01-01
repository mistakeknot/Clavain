"""Prompt-prefix stability tests for Claude and Codex consecutive turns.

Verifies two invariants:
1. Clavain's own SessionStart / UserPromptSubmit hooks produce deterministic,
   byte-identical output across repeated runs, wall-clock ticks, and distinct
   PYTHONHASHSEED values, and shipped SKILL.md frontmatters contain static
   metadata with no shell-expansion markers.
2. Serialized wire-prefix comparators for Claude Messages API and Codex
   Responses API preserve exact JSON object key order (`sort_keys=False`),
   accept legitimate append-only turn progression (including Anthropic's rolling
   `cache_control` cursor and `defer_loading: true` tool loads), and fail loudly
   on any mutation or key reordering in the opening (`system`, non-deferred or
   existing deferred `tools`, `instructions`, `additional_tools`,
   `prompt_cache_key`, or earlier messages/input items).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from prompt_prefix_helpers import (
    compare_claude_prefix,
    compare_codex_prefix,
)

ROOT = Path(__file__).resolve().parents[2]
STARTUP_SCRIPT = ROOT / "scripts" / "startup.py"
GEN_CATALOG_SCRIPT = ROOT / "scripts" / "gen-catalog.py"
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


def _reverse_dict_keys(d: dict) -> dict:
    """Return a shallow copy of `d` with keys in reverse insertion order."""
    items = list(d.items())
    assert len(items) >= 2, "need at least 2 keys to reorder"
    return dict(reversed(items))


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
        "tools": [
            {
                "type": "function",
                "name": "sample_top_tool",
                "parameters": {"type": "object", "properties": {}},
            }
        ],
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
# 1. Real Clavain startup hooks & shipped SKILL.md frontmatter checks
# ---------------------------------------------------------------------------


def test_startup_render_is_byte_identical_across_tick_and_hash_seed(tmp_path):
    """Runs real scripts/startup.py render across a 1.1s tick and distinct PYTHONHASHSEEDs."""
    home = tmp_path / "home"
    home.mkdir()
    proj = _make_git_project(tmp_path)

    r1 = subprocess.run(
        [sys.executable, "-B", str(STARTUP_SCRIPT), "render", "--project", str(proj), "--telemetry"],
        cwd=str(proj),
        env=_scrub_env(home, {"PYTHONHASHSEED": "1"}),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r1.returncode == 0, r1.stderr
    time.sleep(1.1)
    r2 = subprocess.run(
        [sys.executable, "-B", str(STARTUP_SCRIPT), "render", "--project", str(proj), "--telemetry"],
        cwd=str(proj),
        env=_scrub_env(home, {"PYTHONHASHSEED": "2"}),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r2.returncode == 0, r2.stderr
    assert r1.stdout == r2.stdout, "startup.py render changed across tick / hash seed"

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


def test_session_start_hook_is_byte_identical_across_hash_seeds(tmp_path):
    """Runs real hooks/session-start.sh twice with distinct PYTHONHASHSEED values."""
    home = tmp_path / "home"
    home.mkdir()
    proj = _make_git_project(tmp_path)

    r1 = subprocess.run(
        ["bash", str(SESSION_START_HOOK)],
        cwd=str(proj),
        env=_scrub_env(home, {"CLAUDE_PROJECT_DIR": str(proj), "PYTHONHASHSEED": "1"}),
        capture_output=True,
        text=True,
        timeout=15,
    )
    r2 = subprocess.run(
        ["bash", str(SESSION_START_HOOK)],
        cwd=str(proj),
        env=_scrub_env(home, {"CLAUDE_PROJECT_DIR": str(proj), "PYTHONHASHSEED": "2"}),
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


def test_skill_frontmatters_parse_cleanly_and_contain_no_shell_expansion():
    """Exercises scripts/gen-catalog.py's frontmatter parser on every shipped skill.

    Verifies that every skills/*/SKILL.md has static name/description metadata
    without shell command-substitution markers (`$(...)` or backticks in `name`)
    that could vary across turns or environments.
    """
    spec = importlib.util.spec_from_file_location("gen_catalog", GEN_CATALOG_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    skill_files = sorted(SKILLS_DIR.glob("*/SKILL.md"))
    assert skill_files, "expected at least one shipped skill"
    for skill_md in skill_files:
        fm = mod.parse_frontmatter(skill_md)
        name = fm.get("name", "")
        desc = fm.get("description", "")
        assert name, f"missing frontmatter name in {skill_md}"
        assert desc, f"missing frontmatter description in {skill_md}"
        assert "$(" not in name and "`" not in name, f"dynamic marker in skill name: {skill_md}"
        assert "$(" not in desc, f"command substitution marker in skill description: {skill_md}"


# ---------------------------------------------------------------------------
# 2. Claude serialized prefix comparator + planted-mutation & key-reorder controls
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


def test_claude_detects_system_block_key_reorder():
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    t2["system"][0] = _reverse_dict_keys(t2["system"][0])
    diffs = compare_claude_prefix(t1, t2)
    assert any("system" in d for d in diffs), diffs


def test_claude_detects_non_deferred_tool_schema_mutation():
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    t2["tools"][0]["description"] = "Read a file (updated description)."
    diffs = compare_claude_prefix(t1, t2)
    assert any("tools (non-deferred)" in d for d in diffs), diffs


def test_claude_detects_non_deferred_tool_key_reorder():
    t1 = _claude_turn1_body("ctx")
    t2 = _claude_turn2_steady(t1)
    t2["tools"][0] = _reverse_dict_keys(t2["tools"][0])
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


def test_claude_detects_existing_deferred_tool_mutation_and_key_reorder():
    t1 = _claude_turn1_body("ctx")
    t2_mut = _claude_turn2_steady(t1)
    for tool in t2_mut["tools"]:
        if tool["name"] == "DeferredToolPlaceholder":
            tool["description"] = "altered"
    diffs_mut = compare_claude_prefix(t1, t2_mut)
    assert any("tools (deferred) schema changed: DeferredToolPlaceholder" in d for d in diffs_mut), diffs_mut

    t2_reord = _claude_turn2_steady(t1)
    t2_reord["tools"] = [
        _reverse_dict_keys(tool) if tool["name"] == "DeferredToolPlaceholder" else tool
        for tool in t2_reord["tools"]
    ]
    diffs_reord = compare_claude_prefix(t1, t2_reord)
    assert any("tools (deferred) schema changed: DeferredToolPlaceholder" in d for d in diffs_reord), diffs_reord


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


def test_claude_detects_opening_message_key_reorder():
    t1 = _claude_turn1_body("ctx")

    # Top-level message key reorder (role/content swapped)
    t2_top = _claude_turn2_steady(t1)
    t2_top["messages"][0] = _reverse_dict_keys(t2_top["messages"][0])
    diffs_top = compare_claude_prefix(t1, t2_top)
    assert any("messages[0]" in d for d in diffs_top), diffs_top

    # Nested content-block key reorder (type/text swapped)
    t2_blk = _claude_turn2_steady(t1)
    t2_blk["messages"][0]["content"][0] = _reverse_dict_keys(t2_blk["messages"][0]["content"][0])
    diffs_blk = compare_claude_prefix(t1, t2_blk)
    assert any("messages[0]" in d for d in diffs_blk), diffs_blk


def test_claude_detects_message_shrink():
    t1 = _claude_turn1_body("ctx")
    t2 = copy.deepcopy(t1)
    t2["messages"] = t2["messages"][:1]
    diffs = compare_claude_prefix(t1, t2)
    assert any("messages shrunk" in d for d in diffs), diffs


# ---------------------------------------------------------------------------
# 3. Codex serialized prefix comparator + planted-mutation & key-reorder controls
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


def test_codex_detects_top_level_tools_mutation_and_key_reorder():
    t1 = _codex_turn1_body()
    t2_mut = _codex_turn2_steady(t1)
    t2_mut["tools"].append({"type": "function", "name": "extra"})
    assert any("tools" in d for d in compare_codex_prefix(t1, t2_mut))

    t2_reord = _codex_turn2_steady(t1)
    t2_reord["tools"][0] = _reverse_dict_keys(t2_reord["tools"][0])
    assert any("tools" in d for d in compare_codex_prefix(t1, t2_reord))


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


def test_codex_detects_additional_tools_and_input_key_reorder():
    t1 = _codex_turn1_body()

    t2_tool = _codex_turn2_steady(t1)
    sub = t2_tool["input"][0]["tools"][0]["tools"][0]
    t2_tool["input"][0]["tools"][0]["tools"][0] = _reverse_dict_keys(sub)
    assert any("input[0]" in d for d in compare_codex_prefix(t1, t2_tool))

    t2_agents = _codex_turn2_steady(t1)
    t2_agents["input"][3] = _reverse_dict_keys(t2_agents["input"][3])
    assert any("input[3]" in d for d in compare_codex_prefix(t1, t2_agents))


def test_codex_detects_input_shrink():
    t1 = _codex_turn1_body()
    t2 = copy.deepcopy(t1)
    t2["input"] = t2["input"][:2]
    diffs = compare_codex_prefix(t1, t2)
    assert any("input shrunk" in d for d in diffs), diffs


def test_empty_prev_payloads_are_rejected():
    assert any("prev messages is empty" in d for d in compare_claude_prefix({}, {}))
    assert any("prev input is empty" in d for d in compare_codex_prefix({}, {}))


def test_wire_line_reader_honors_deadline_and_multi_line_bursts():
    wire_path = ROOT / "tests" / "smoke" / "test_prompt_prefix_wire.py"
    spec = importlib.util.spec_from_file_location("test_prompt_prefix_wire", wire_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    r_fd, w_fd = os.pipe()
    r_file = os.fdopen(r_fd, "rb", buffering=0)
    try:
        reader = mod._LineReader(r_file)
        # 1. Silent pipe times out cleanly instead of hanging.
        t0 = time.monotonic()
        assert reader.readline(t0 + 0.12) is None
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0, f"readline blocked past deadline: {elapsed:.2f}s"

        # 2. Multi-line burst written at once returns both lines without blocking.
        os.write(w_fd, b'{"a":1}\n{"b":2}\n')
        assert reader.readline(time.monotonic() + 1.0) == '{"a":1}\n'
        assert reader.readline(time.monotonic() + 1.0) == '{"b":2}\n'

        # 3. Closed write end yields EOF ("").
        os.close(w_fd)
        w_fd = -1
        assert reader.readline(time.monotonic() + 1.0) == ""
    finally:
        r_file.close()
        if w_fd != -1:
            os.close(w_fd)
