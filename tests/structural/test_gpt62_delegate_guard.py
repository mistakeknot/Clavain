"""Guard tests: the delegate_task hook refuses gpt-6.2 models."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "review-launch-gate.py"


def _run_hook(tmp_path, payload, **extra):
    env = dict(
        os.environ,
        HOME=str(tmp_path / "home"),
        CLAVAIN_REVIEW_RECEIPT_DIR=str(tmp_path / "reviews"),
        CLAVAIN_DISPATCH_RECEIPT_FILE=str(tmp_path / "runs.jsonl"),
        **extra,
    )
    Path(env["HOME"]).mkdir(exist_ok=True)
    res = subprocess.run(
        [str(HOOK)], input=json.dumps(payload), env=env,
        capture_output=True, text=True, timeout=20,
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout) if res.stdout.strip() else None


@pytest.mark.parametrize("role", ["review", "implementation", "research", None])
@pytest.mark.parametrize("model", ["gpt-6.2-sol", "gpt-6.2-astra", "openai/gpt-6.2-sol", "gpt-06.02"])
def test_hook_refuses_gpt62_on_any_delegate_task_claude_shape(tmp_path, role, model):
    args = {"task": "Review: bead=test-1 round=1 class=live\n\nCheck change.",
            "target": {"providerInstanceId": "codex", "model": model}}
    if role is not None:
        args["role"] = role
    out = _run_hook(tmp_path, {"tool_name": "mcp__t3-code__delegate_task", "tool_input": args})
    assert out is not None
    dec = out["hookSpecificOutput"]
    assert dec["permissionDecision"] == "deny"
    assert "forbidden" in dec["permissionDecisionReason"].lower()
    assert "no fallback" in dec["permissionDecisionReason"].lower()
    assert not (tmp_path / "reviews").exists()


@pytest.mark.parametrize("lazy", [False, True])
def test_hook_refuses_gpt62_on_antigravity_shapes(tmp_path, lazy):
    args = {"role": "review", "task": "Review: bead=test-1 round=1 class=live\n\nCheck.",
            "target": {"model": "gpt-6.2-sol"}}
    payload = (
        {"toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "t3-code", "ToolName": "delegate_task", "Arguments": args}}}
        if lazy else {"toolCall": {"name": "delegate_task", "args": args}}
    )
    out = _run_hook(tmp_path, payload)
    assert out["decision"] == "deny"
    assert "forbidden" in out["reason"].lower()


def test_hook_allows_gpt63_on_delegate_task(tmp_path):
    args = {"role": "review", "clientRequestId": "req-63",
            "task": "Review: bead=test-1 round=1 class=live\n\nCheck.",
            "target": {"providerInstanceId": "codex", "model": "gpt-6.3-astra"}}
    assert _run_hook(tmp_path, {"tool_name": "mcp__t3-code__delegate_task", "tool_input": args}) is None
    antigravity_out = _run_hook(tmp_path, {"toolCall": {"name": "delegate_task", "args": {
        "role": "implementation", "task": "Build feature", "target": {"model": "gpt-6.3-astra"}}}})
    assert antigravity_out == {"decision": "allow"}


def _launch(model, role="implementation"):
    return {"tool_name": "mcp__t3-code__delegate_task", "tool_input": {
        "role": role, "task": "Build feature", "target": {"model": model}}}


def test_policy_forbidden_model_is_refused_and_others_are_not(tmp_path):
    policy = tmp_path / "routing.yaml"
    policy.write_text("dispatch:\n  models:\n    old-model: {status: forbidden}\n"
                      "    older-model:\n      status: forbidden\n    good-model: {status: active}\n")
    env = {"CLAVAIN_ROUTING_POLICY": str(policy)}
    for model in ("old-model", "older-model", "old-model-20260101"):
        assert _run_hook(tmp_path, _launch(model), **env) is not None
    assert _run_hook(tmp_path, _launch("good-model"), **env) is None


def test_unreadable_policy_keeps_both_guards(tmp_path):
    policy = tmp_path / "routing.yaml"
    policy.write_bytes(b"\xff\xfe")
    env = {"CLAVAIN_ROUTING_POLICY": str(policy)}
    assert _run_hook(tmp_path, _launch("gpt-6.2-sol"), **env) is not None
    out = _run_hook(tmp_path, _launch("gpt-6.3-astra", role="review"), **env)
    assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("Review launch refused")
