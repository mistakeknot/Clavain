"""Guard tests: the delegate_task hook refuses gpt-6.2 models."""
import json
import os
from pathlib import Path
import subprocess
import time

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


def _launch(model, role="implementation", task="Build feature"):
    return {"tool_name": "mcp__t3-code__delegate_task", "tool_input": {
        "role": role, "task": task, "target": {"model": model}}}


def _reason(out):
    """The refusal reason; fails unless the hook really denied the launch."""
    assert out is not None, "launch was not refused"
    decision = out["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    return decision["permissionDecisionReason"]


def _assert_forbidden(out, model):
    assert _reason(out).startswith(f"Dispatch refused: model '{model}' is forbidden")


@pytest.mark.parametrize("model", [
    "codex/gpt-6.2-astra", "openai:gpt-6.2-sol", "gpt6.2", "gpt_6.2", "GPT-6.2-Sol",
    "openrouter/openai/gpt-6.2-sol", "codex:gpt-6.2-sol[high]", "gpt-6.2-sol-2026-01-01"])
def test_every_gpt62_spelling_is_refused_in_all_shapes(tmp_path, model):
    payload = _launch(model)
    _assert_forbidden(_run_hook(tmp_path, payload), model)
    args = payload["tool_input"]
    for call in ({"name": "delegate_task", "args": args},
                 {"name": "call_mcp_tool", "args": {"ToolName": "delegate_task", "Arguments": args}}):
        assert _run_hook(tmp_path, {"toolCall": call})["decision"] == "deny"


@pytest.mark.parametrize("model", ["gpt-6.20", "gpt-6.20-sol", "codex/gpt-6.3-astra", "gpt-5.6.2"])
def test_neighbouring_versions_are_allowed(tmp_path, model):
    assert _run_hook(tmp_path, _launch(model)) is None


POLICY = """dispatch:
  models:  # registry
    old-model: {status: forbidden}
    older-model:
      "status": forbidden
    good-model: {status: active} # previously status: forbidden
"""


def test_policy_forbidden_model_is_refused_and_others_are_not(tmp_path):
    policy = tmp_path / "routing.yaml"
    policy.write_text(POLICY)
    env = {"CLAVAIN_ROUTING_POLICY": str(policy)}
    for model in ("old-model", "older-model", "codex/old-model", "openai:older-model",
                  "old-model-20260101", "old-model-2026-01-01"):
        _assert_forbidden(_run_hook(tmp_path, _launch(model), **env), model)
    for model in ("good-model", "good-model-2026-01-01", "very-old-model"):
        assert _run_hook(tmp_path, _launch(model), **env) is None


def _unreadable(tmp_path, kind):
    policy = tmp_path / "routing.yaml"
    if kind == "fifo":
        os.mkfifo(policy)
    elif kind == "undecodable":
        policy.write_bytes(b"\xff\xfe")
    elif kind == "malformed":
        policy.write_text("dispatch: [")
    elif kind == "huge":
        policy.write_text("#" * ((1 << 20) + 1))
    elif kind == "device":
        return "/dev/zero"
    elif kind == "slow":  # under the size cap, but past the deadline to parse
        policy.write_text("dispatch:\n  models:\n" + "".join(
            f"    m{n}: {{status: active, efforts: [{', '.join(['x'] * 200)}]}}\n" for n in range(1500)))
    return str(policy)


@pytest.mark.parametrize("kind", ["fifo", "undecodable", "malformed", "huge", "device", "slow", "missing"])
def test_unreadable_policy_keeps_both_guards(tmp_path, kind):
    env = {"CLAVAIN_ROUTING_POLICY": _unreadable(tmp_path, kind)}
    started = time.monotonic()
    _assert_forbidden(_run_hook(tmp_path, _launch("gpt-6.2-sol"), **env), "gpt-6.2-sol")
    third = "Review: bead=test-1 round=3 class=live\n\nCheck."
    reason = _reason(_run_hook(tmp_path, _launch("gpt-6.3-astra", role="review", task=third), **env))
    assert reason.startswith("Review launch refused")
    assert "first line of a review task" not in reason  # the header is valid; the round is the problem
    assert time.monotonic() - started < 8  # both calls together fit in one hook timeout
    first = third.replace("round=3", "round=1")
    assert _run_hook(tmp_path, _launch("gpt-6.3-astra", role="review", task=first), **env) is None
