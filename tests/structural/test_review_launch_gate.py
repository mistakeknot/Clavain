"""Review-round limit on T3 delegate_task reviews (mk-ua8z8); dummy evidence only."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "review-launch-gate.py"
HEAD = "a" * 40


def environment(tmp_path, job_models=None):
    return dict(os.environ, CLAVAIN_REVIEW_RECEIPT_DIR=str(tmp_path / "reviews"),
                CLAVAIN_DISPATCH_RECEIPT_FILE=str(tmp_path / "runs.jsonl"),
                CLAVAIN_JOB_MODELS=str(job_models or (tmp_path / "absent-job-models.json")))


def raw(tmp_path, payload, job_models=None, hook=HOOK):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    result = subprocess.run([str(hook)], input=text, env=environment(tmp_path, job_models),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else None


def header(bead="test-1", round=1, cls="live", extra="", authors=None):
    """The header line and, with `authors`, the line below it."""
    line = f"Review: bead={bead} round={round} class={cls}" + (f" {extra}" if extra else "")
    return line if authors is None else f"{line}\nAuthors: {authors}"


def own_provider(target):
    name = str(target.get("model"))
    provider = next((p for part, p in (("gpt", "codex"), ("gemini", "antigravity"), ("opus", "claudeAgent"),
                                       ("sonnet", "claudeAgent")) if part in name), "another-provider")
    return {} if "driverKind" in target else {"providerInstanceId": provider}


def arguments(line=None, request="req-1", role="review", target=None, model=None, **head):
    line = header(**head) if line is None else line
    args = dict(role=role, task=f"{line}\n\nReview the change.")
    if request is not None:
        args["clientRequestId"] = request
    if target is not None:
        # Every review names its provider. A test that is about something else gets the model's own one.
        args["target"] = {**own_provider(target), **target} if isinstance(target, dict) else target
    if model is not None:
        args["model"] = model
    return args


def launch(tmp_path, line=None, request="req-1", job_models=None, hook=HOOK, **head):
    """Claude/Codex shape. Returns None when allowed, else the refusal reason."""
    out = raw(tmp_path, {"tool_name": "mcp__t3-code__delegate_task",
                         "tool_input": arguments(line, request, **head)},
              job_models=job_models, hook=hook)
    if out is None:
        return None
    decision = out["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    return decision["permissionDecisionReason"]


def records(tmp_path):
    folder = tmp_path / "reviews" / "delegate-launches"
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]


def run_receipt(attempt, verdict="PASS", role="cross-lab-review", bead="test-1"):
    return dict(schema_version=1, kind="dispatch-run-receipt", role=role, bead_id=bead,
                verdict_class=verdict, attempt_id=attempt, dispatch_id="d")


def ledger(tmp_path, *rows):
    (tmp_path / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def pr_receipt(tmp_path, paths, attempt="a", bead="test-1", verdict="PASS", **more):
    folder = tmp_path / "reviews" / "dummy__repo"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"1-{HEAD}.json").write_text(json.dumps(dict(
        schema_version=1, kind="cross-lab-review-receipt", role="cross-lab-review", bead_id=bead,
        verdict=verdict, attempt_id=attempt, dispatch_id="d", pr=1, head_sha=HEAD,
        changed_paths=paths, findings=[], findings_total=0, **more)))


def assert_three_choices(reason):
    for choice in ("ship as is", "park", "one more round"):
        assert choice in reason


def test_first_review_passes_and_is_recorded(tmp_path):
    assert launch(tmp_path, cls="prototype") is None
    [row] = records(tmp_path)
    assert row["kind"] == "delegate-launch" and row["bead"] == "test-1"
    assert row["class"] == "prototype" and row["stage"] == "code"
    assert row["client_request_id"] == "req-1"
    assert "schema_version" not in row and "dispatch_id" not in row


def test_second_prototype_review_is_refused(tmp_path):
    assert launch(tmp_path, cls="prototype") is None
    reason = launch(tmp_path, cls="prototype", request="req-2")
    assert_three_choices(reason)
    assert len(records(tmp_path)) == 1


def test_third_live_review_is_refused(tmp_path):
    assert launch(tmp_path) is None
    assert launch(tmp_path, round=2, request="req-2") is None
    assert_three_choices(launch(tmp_path, round=2, request="req-3"))


def test_declared_round_past_the_limit_is_refused_without_history(tmp_path):
    assert launch(tmp_path, cls="prototype", round=2) is not None
    assert launch(tmp_path, cls="live", round=3) is not None


def test_protected_change_is_unaffected(tmp_path):
    for n in range(1, 6):
        assert launch(tmp_path, cls="protected", round=n, request=f"req-{n}") is None


def test_protected_path_on_record_overrides_the_label(tmp_path):
    pr_receipt(tmp_path, ["hooks/session-start.sh"])
    ledger(tmp_path, run_receipt("b"))
    for n in (3, 4):
        assert launch(tmp_path, cls="prototype", round=n, request=f"req-{n}") is None


@pytest.mark.parametrize("paths,more", [
    (["tests/test_parser.py"], {}),
    (["src/runner.py"], {"changed_paths_protected_modes": True}),
    (["src/runner.py"], {"changed_paths_truncated": True})])
def test_the_existing_keep_class_on_record_is_protected(tmp_path, paths, more):
    pr_receipt(tmp_path, paths, **more)
    assert launch(tmp_path, cls="prototype", round=2) is None


# Receipts on record mostly carry no mode flag; a missing one is not evidence.
@pytest.mark.parametrize("more", [{}, {"changed_paths_protected_modes": False}])
def test_routine_paths_on_record_keep_the_limit(tmp_path, more):
    pr_receipt(tmp_path, ["src/runner.py"], **more)
    assert_three_choices(launch(tmp_path, cls="prototype"))


@pytest.mark.parametrize("cls", ["prototype", "live", "protected"])
def test_existing_failure_cap_covers_every_class_and_approval(tmp_path, cls):
    ledger(tmp_path, *[run_receipt(str(i), "FAIL", "validation") for i in range(3)])
    reason = launch(tmp_path, cls=cls, extra='approved="card 7"')
    assert "3 failed review rounds" in reason
    assert_three_choices(reason)


def test_dispatch_review_rounds_count_only_with_a_verdict(tmp_path):
    ledger(tmp_path, run_receipt("u", "UNKNOWN"), run_receipt("n", "NONE"),
           run_receipt("p", "PASS", "validation"), run_receipt("o", bead="other-1"))
    assert launch(tmp_path, cls="prototype") is None
    ledger(tmp_path, run_receipt("v", "PASS_WITH_NOTES"))
    assert launch(tmp_path, cls="prototype", request="req-2") is not None


def test_plan_reviews_count_separately(tmp_path):
    ledger(tmp_path, run_receipt("v"))
    plan = dict(cls="prototype", extra="stage=plan")
    assert launch(tmp_path, **plan) is None
    assert launch(tmp_path, request="req-2", **plan) is not None
    assert launch(tmp_path, cls="live", request="req-3") is None


def test_dispatched_plan_reviews_count_against_the_plan_stage(tmp_path):
    ledger(tmp_path, run_receipt("p", "PASS", "plan-review"))
    assert launch(tmp_path, cls="prototype", extra="stage=plan") is not None
    assert launch(tmp_path, cls="prototype", request="req-2") is None


def test_beads_count_separately(tmp_path):
    assert launch(tmp_path, cls="prototype") is None
    assert launch(tmp_path, cls="prototype", bead="test-2") is None


def test_retry_of_the_same_request_is_allowed_once_recorded(tmp_path):
    assert launch(tmp_path, cls="prototype") is None
    assert launch(tmp_path, cls="prototype") is None
    assert len(records(tmp_path)) == 1
    assert launch(tmp_path, cls="prototype", bead="test-2") is None


def test_missing_request_id_is_never_treated_as_a_retry(tmp_path):
    assert launch(tmp_path, cls="prototype", request=None) is None
    assert launch(tmp_path, cls="prototype", request=None) is not None


def copies(tmp_path, args, calls, job_models=None):
    """Run this hook at the same moment for each (session, tool call) in calls. Returns how many refused."""
    running = [subprocess.Popen([str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                env=environment(tmp_path, job_models)) for _ in calls]
    for process, (session, call) in zip(running, calls):
        process.stdin.write(json.dumps({"tool_name": "mcp__t3-code__delegate_task", "tool_input": args,
                                        "session_id": session, "tool_use_id": call}))
        process.stdin.close()
    outputs = [process.stdout.read() for process in running]
    assert [process.wait(timeout=30) for process in running] == [0] * len(running)
    return sum(bool(out.strip()) for out in outputs)


SAME = [("s", "toolu_1")] * 2  # a session can have this hook twice: from the plugin and from its own settings


@pytest.mark.parametrize("cls", ["prototype", "live", "protected"])
@pytest.mark.parametrize("request_id", [None, "req-1"])
def test_one_launch_seen_by_two_copies_counts_once(tmp_path, cls, request_id):
    assert copies(tmp_path, arguments(cls=cls, request=request_id), SAME) == 0
    assert len(records(tmp_path)) == 1


def test_the_fix_check_of_an_unnamed_live_review_is_still_available(tmp_path):
    assert copies(tmp_path, arguments(request=None), SAME) == 0
    assert copies(tmp_path, arguments(round=2, request=None), [("s", "toolu_2")] * 2) == 0
    assert copies(tmp_path, arguments(round=2, request=None), [("s", "toolu_3")] * 2) == 2
    assert len(records(tmp_path)) == 2


def test_two_copies_spend_one_choice_and_one_replacement(tmp_path):
    assert copies(tmp_path, arguments(cls="prototype", request=None), SAME) == 0
    again = arguments(cls="prototype", request=None, extra="replaces=@1")
    assert copies(tmp_path, again, [("s", "toolu_2")] * 2) == 0
    assert copies(tmp_path, again, [("s", "toolu_3")] * 2) == 2
    chosen = arguments(cls="prototype", round=2, request=None, extra='approved="mk, card 7"')
    assert copies(tmp_path, chosen, [("s", "toolu_4")] * 2) == 0
    assert copies(tmp_path, chosen, [("s", "toolu_5")] * 2) == 2
    assert len(records(tmp_path)) == 3


@pytest.mark.parametrize("calls", [
    [("s", "toolu_1"), ("s", "toolu_2")], [("s", "toolu_1"), ("other", "toolu_1")],
    [("s", None), ("s", None)], [(None, "toolu_1"), (None, "toolu_1")], [("s", ""), ("s", "")], [("s", 1), ("s", 1)]])
def test_only_the_same_call_of_the_same_session_counts_once(tmp_path, calls):
    assert copies(tmp_path, arguments(cls="prototype", request=None), calls) == 1
    assert len(records(tmp_path)) == 1


@pytest.mark.parametrize("other", [dict(cls="live"), dict(round=2), dict(extra='replaces=@1'), dict(request="req-2")])
def test_another_launch_under_the_same_call_is_counted(tmp_path, other):
    first = dict(cls="protected", request=None)
    assert copies(tmp_path, arguments(**first), SAME[:1]) == 0
    copies(tmp_path, arguments(**{**first, **other}), SAME[:1])
    assert len(records(tmp_path)) == 2


def test_a_damaged_call_field_refuses(tmp_path):
    assert launch(tmp_path) is None
    path = tmp_path / "reviews" / "delegate-launches" / "test-1@1.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "tool_call": 1}))
    assert "test-1@1.json" in launch(tmp_path, request="req-2")


def test_each_recorded_choice_buys_one_round(tmp_path):
    assert launch(tmp_path, cls="prototype") is None
    more = dict(cls="prototype", round=2, extra='approved="mk chose in card 7"')
    assert launch(tmp_path, request="req-2", **more) is None
    assert "already used" in launch(tmp_path, request="req-3", **more)
    other = dict(cls="prototype", round=3, extra='approved="mk chose in card 9"')
    assert launch(tmp_path, request="req-4", **other) is None
    assert [r["approved"] for r in records(tmp_path)] == [None, "mk chose in card 7", "mk chose in card 9"]


def test_choice_inside_the_limit_is_not_spent(tmp_path):
    assert launch(tmp_path, cls="prototype", extra='approved="card 7"') is None
    assert records(tmp_path)[0]["approved"] is None


def test_one_replacement_for_a_review_that_does_not_count(tmp_path):
    assert launch(tmp_path, cls="prototype") is None
    assert launch(tmp_path, cls="prototype", request="req-2", extra="replaces=req-1") is None
    assert records(tmp_path)[-1]["replaces"] == "req-1"
    assert launch(tmp_path, cls="prototype", request="req-3", extra="replaces=req-1") is not None
    assert launch(tmp_path, cls="prototype", request="req-4", extra="replaces=req-2") is not None
    assert launch(tmp_path, cls="prototype", request="req-5") is not None


def test_a_launch_without_a_request_id_can_be_replaced(tmp_path):
    assert launch(tmp_path, cls="prototype", request=None) is None
    assert "@1" in launch(tmp_path, cls="prototype", request="req-2")
    assert launch(tmp_path, cls="prototype", request="req-2", extra="replaces=@1") is None
    assert launch(tmp_path, cls="prototype", request="req-3", extra="replaces=@1") is not None
    assert launch(tmp_path, cls="prototype", request="req-4", extra="replaces=@2") is not None


@pytest.mark.parametrize("extra", ["", "replaces=@1"])
def test_a_request_id_cannot_pose_as_an_unnamed_launch(tmp_path, extra):
    assert launch(tmp_path, cls="prototype", request=None) is None
    assert "reserved" in launch(tmp_path, cls="prototype", request="@1", extra=extra)
    assert len(records(tmp_path)) == 1


def test_the_declared_round_is_recorded(tmp_path):
    assert launch(tmp_path, cls="protected", round=9) is None
    assert records(tmp_path)[0]["declared_round"] == 9


@pytest.mark.parametrize("extra,bead", [("replaces=absent", "test-1"), ("replaces=req-1", "test-2"),
                                        ("stage=plan replaces=req-1", "test-1")])
def test_replacement_must_name_a_recorded_review_of_the_same_work(tmp_path, extra, bead):
    assert launch(tmp_path, cls="prototype") is None
    assert launch(tmp_path, cls="prototype", bead=bead, request="req-2", extra=extra) is not None
    assert len(records(tmp_path)) == 1


@pytest.mark.parametrize("line", [
    "Please review this.", "Review: round=1 class=live", "Review: bead=test-1 class=live",
    "Review: bead=test-1 round=1", "Review: bead=../x round=1 class=live",
    "Review: bead=test-1 round=0 class=live", "Review: bead=test-1 round=one class=live",
    "Review: bead=test-1 round=1 class=draft", "Review: bead=test-1 round=1 class=live colour=red",
    "Review: bead=test-1 round=1 class=live bead=test-2", "Review: bead=test-1 round=1 class=live stage=diff",
    'Review: bead=test-1 round=1 class=live approved=""', "Review: bead=test-1 round=1 class=live trailing",
    "Intro line\nReview: bead=test-1 round=1 class=live"])
def test_missing_or_wrong_header_is_refused_with_the_format(tmp_path, line):
    reason = launch(tmp_path, line)
    assert "Review: bead=<id> round=<n> class=prototype|live|protected" in reason
    assert not (tmp_path / "reviews").exists()


def test_blank_lines_before_the_header_are_ignored(tmp_path):
    assert launch(tmp_path, "\n  \n" + header()) is None


@pytest.mark.parametrize("payload", [
    {"tool_name": "mcp__t3-code__delegate_task", "tool_input": {"role": "implementation", "task": "build"}},
    {"tool_name": "mcp__t3-code__delegate_task", "tool_input": {"task": "no role"}},
    {"tool_name": "Bash", "tool_input": {"command": "ls", "role": "review"}},
    "not json"])
def test_other_calls_are_left_alone(tmp_path, payload):
    assert raw(tmp_path, payload) is None
    assert not (tmp_path / "reviews").exists()


def antigravity(args, lazy=False):
    if lazy:
        return {"toolCall": {"name": "call_mcp_tool", "args": {
            "ServerName": "t3-code", "ToolName": "delegate_task", "Arguments": args}}}
    return {"toolCall": {"name": "delegate_task", "args": args}}


@pytest.mark.parametrize("lazy", [False, True])
def test_antigravity_shapes(tmp_path, lazy):
    first = antigravity(arguments(cls="prototype"), lazy)
    assert raw(tmp_path, first) == {"decision": "allow"}
    out = raw(tmp_path, antigravity(arguments(cls="prototype", request="req-2"), lazy))
    assert out["decision"] == "deny"
    assert_three_choices(out["reason"])
    assert raw(tmp_path, antigravity({"role": "test", "task": "x"}, lazy)) == {"decision": "allow"}


def test_unreadable_history_refuses(tmp_path):
    (tmp_path / "runs.jsonl").symlink_to(tmp_path / "absent")
    assert "cannot check" in launch(tmp_path)


def test_corrupt_launch_record_refuses(tmp_path):
    folder = tmp_path / "reviews" / "delegate-launches"
    folder.mkdir(parents=True)
    (folder / "test-1@1.json").write_text("{")
    reason = launch(tmp_path)
    assert "test-1@1.json" in reason


def test_launch_records_do_not_disturb_the_existing_limiter(tmp_path):
    assert launch(tmp_path) is None
    result = subprocess.run(
        ["python3", "-B", str(ROOT / "scripts/review-round-limit.py"), "test-1",
         str(tmp_path / "runs.jsonl"), str(tmp_path / "reviews"), "--role", "cross-lab-review"],
        capture_output=True, text=True, env=environment(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "malformed" not in result.stderr


def test_concurrent_launches_cannot_both_pass(tmp_path):
    payloads = [json.dumps({"tool_name": "mcp__t3-code__delegate_task",
                            "tool_input": arguments(cls="prototype", request=f"req-{n}")}) for n in range(6)]
    running = [subprocess.Popen([str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, env=environment(tmp_path)) for _ in payloads]
    for process, payload in zip(running, payloads):  # every hook has its input before any is awaited
        process.stdin.write(payload)
        process.stdin.close()
    outputs = [process.stdout.read() for process in running]
    assert [process.wait(timeout=30) for process in running] == [0] * len(running)
    assert sum(not out.strip() for out in outputs) == 1
    assert len(records(tmp_path)) == 1


def test_hook_is_registered_for_delegate_task(hooks_json):
    [group] = [g for g in hooks_json["hooks"]["PreToolUse"]
               if any("review-launch-gate.py" in h["command"] for h in g["hooks"])]
    assert group["matcher"] == "mcp__t3-code__delegate_task"
    assert group["hooks"][0]["timeout"] == 10
    assert os.access(HOOK, os.X_OK)


JOB_MODELS = {
    "version": 1,
    "jobs": {
        "routine":  {"claude": ["claude-opus-5-6/low"],      "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high"]},
        "small":    {"claude": ["claude-sonnet-5-6/medium"], "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high"]},
        "hard":     {"claude": ["claude-opus-5-6/high"],     "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high"]},
        "security": {"claude": ["claude-opus-5-6/high"],     "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high"]},
        "decision": {"claude": ["claude-opus-5-6/high"],     "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high"]},
        "review":   {"claude": ["claude-opus-5-6/high"],     "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high", "gemini-4-neon/xhigh"]},
    },
}


def write_job_models(tmp_path, data=JOB_MODELS):
    path = tmp_path / "job-models.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


@pytest.mark.parametrize("target,by,top_model", [
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "codex", None),
    ({"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}}, "claude,neon", None),
    ({"model": "gemini-4-neon", "options": {"thought_level": "high"}}, "claude", None),
    ({"model": "gemini-4-neon", "options": [{"id": "thought_level", "value": "xhigh"}, {"id": "fast", "value": True}]}, "claude,codex", None),
    ({"model": "claude-opus-5-6", "options": [{"id": "effort", "value": "high"}]}, "neon", "claude-opus-5-6"),
    ({"model": "gpt-6.3-astra", "driverKind": "codex", "options": {"reasoningEffort": "high"}}, "claude", None),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "work", "driverKind": "codex", "options": {"reasoningEffort": "high"}}, "claude", None),
])
def test_job_models_allowed_cases_and_records(tmp_path, target, by, top_model):
    jm = write_job_models(tmp_path)
    assert launch(tmp_path, authors=by, target=target, model=top_model, job_models=jm) is None
    [row] = records(tmp_path)
    assert row["by"] == by and row["named"] is None


@pytest.mark.parametrize("target,authors,want_named", [
    ({"model": "claude-opus-5-6", "options": {"effort": "low"}}, 'codex named="owner asked for low"', "owner asked for low"),
    ({"model": "claude-sonnet-5-6"}, 'codex named="owner asked for sonnet"', "owner asked for sonnet"),
    ({"model": "claude-opus-5-5", "providerInstanceId": "antigravity"}, 'neon named="owner asked for 5.5"', "owner asked for 5.5"),
    ({"model": "other-lab-model"}, 'claude,codex named="owner asked for other"', "owner asked for other"),
    ({"model": "other-lab-model", "providerInstanceId": "work"}, 'claude,codex named="owner asked for work"', "owner asked for work"),
])
def test_job_models_named_allows_setting_override_and_records_fields(tmp_path, target, authors, want_named):
    jm = write_job_models(tmp_path)
    assert launch(tmp_path, authors=authors, target=target, job_models=jm) is None
    [row] = records(tmp_path)
    assert row["named"] == want_named and row["by"] is not None


@pytest.mark.parametrize("target,authors,top_model,needle", [
    (None, "claude", None, "target.model"),
    ({}, "claude", "gpt-6.3-astra", "target.model"),
    ({"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}}, "claude", "claude-opus-5-6", "disagree"),
    ({"model": "gpt-6.3-astra"}, 'claude named="owner"', "claude-opus-5-6", "disagree"),
    ({"model": "gpt-6.3-astra"}, "claude", None, "effort option"),
    ({"model": "gpt-6.3-astra", "options": []}, "claude", None, "effort option"),
    ({"model": "gpt-6.3-astra", "options": [{"id": "fast", "value": True}]}, "claude", None, "effort option"),
    ({"model": "gpt-6.3-astra", "options": "high"}, "claude", None, "target.options"),
    ({"model": "gpt-6.3-astra", "options": {"reasoningEffort": ""}}, "claude", None, "non-empty string"),
    ({"model": "gpt-6.3-astra", "options": {"effort": "high"}}, "claude", None, "reads the option reasoningEffort"),
    ({"model": "claude-opus-5-6", "options": {"thought_level": "high"}}, "codex", None, "reads the option effort"),
    ({"model": "gemini-4-neon", "options": [{"id": "effort", "value": "high"}]}, "claude", None, "reads the option thought_level"),
    ({"model": "claude-opus-5-6", "options": {"reasoningEffort": "low"}}, 'codex named="owner"', None, "reads the option effort"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high", "reasoningEffort": "high"}}, "codex", None, "only one effort option"),
    ({"model": "x/claude-opus-5-6:gpt-6.3-astra"}, 'claude named="owner"', None, "another lab"),
    ({"model": "claude-opus-5-5"}, 'claude named="owner"', None, "another lab"),
    ({"model": "opus"}, 'claude named="owner"', None, "another lab"),
    ({"model": "gpt-6.1-sol"}, 'codex named="owner"', None, "another lab"),
    ({"model": "gemini-5"}, 'neon named="owner"', None, "another lab"),
    ({"model": "default", "providerInstanceId": "myclaude"}, 'claude named="owner"', None, "another lab"),
    ({"model": "claude-opus-5-6", "providerInstanceId": "antigravity", "options": {"effort": "high"}}, "codex", None, "reads the option thought_level"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "balvedaclaude", "options": {"reasoningEffort": "high"}}, "claude", None, "runs only claude models"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": None, "options": {"reasoningEffort": "high"}}, "claude", None, "set target.providerInstanceId"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": " "}, 'claude named="owner"', None, "set target.providerInstanceId"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": ["codex"], "options": {"reasoningEffort": "high"}}, "claude", None, "set target.providerInstanceId"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "work", "options": {"reasoningEffort": "high"}}, "claude", None, "doesn't show which plan"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "codex", "driverKind": "claudeAgent", "options": {"reasoningEffort": "high"}}, "claude", None, "doesn't show which plan"),
    ({"model": "claude-opus-5-5", "providerInstanceId": "codex", "driverKind": "claudeAgent"}, 'codex named="owner"', None, "doesn't show which plan"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "balvedaclaude", "driverKind": "codex"}, 'claude named="owner"', None, "doesn't show which plan"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "claude-codex"}, 'claude named="owner"', None, "doesn't show which plan"),
    ({"model": "claude-opus-5-6", "providerInstanceId": "antigravity", "options": {"thought_level": "high"}}, "codex", None, "not an exact match"),
    ({"model": "gpt-6.3-astra", "providerInstanceId": "balvedaclaude"}, 'claude named="owner"', None, "runs only claude models"),
    ({"model": "claude-opus-5-6", "driverKind": "codex", "options": {"effort": "high"}}, "codex", None, "runs only codex models"),
    ({"model": "claude-opus-5-6", "providerInstanceId": "work", "driverKind": "codex", "options": {"effort": "high"}}, "codex", None, "runs only codex models"),
    ({"model": "gemini-4-neon", "providerInstanceId": "codex", "options": {"thought_level": "high"}}, "codex", None, "runs only codex models"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "codex\nAuthors: neon", None, "Authors: <plan>"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "codex by hand", None, "Authors: <plan>"),
    ({"model": "gpt-6.3-astra", "options": {"effort": "high", "reasoningEffort": "low"}}, "claude", None, "only one effort option"),
    ({"model": "gpt-6.3-astra", "options": [{"id": "effort", "value": "high"}, {"id": "thought_level", "value": "xhigh"}]}, "claude", None, "only one effort option"),
    ({"model": "gpt-6.3-astra", "options": [{"id": "effort", "value": "high"}, {"id": "effort", "value": "low"}]}, "claude", None, "only one effort option"),
    ({"model": "claude-opus-5-6", "options": {"effort": "low"}}, "codex", None, "not an exact match"),
    ({"model": "gpt-6.3-astra", "options": {"reasoningEffort": "medium"}}, "claude", None, "not an exact match"),
    ({"model": "anthropic/claude-opus-5-6", "options": {"effort": "high"}}, "codex", None, "not an exact match"),
    ({"model": "claude-opus-5-6-20260101", "options": {"effort": "high"}}, "codex", None, "not an exact match"),
    ({"model": "claude-opus-5-6[1m]", "options": {"effort": "high"}}, "codex", None, "not an exact match"),
    ({"model": " claude-opus-5-6 ", "options": {"effort": "high"}}, "codex", None, "not an exact match"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "", None, "<plan>"),
    ({"model": "claude-opus-5-6", "options": {"effort": "low"}}, 'named="owner"', None, "<plan>"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "unknown", None, "unknown plan"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "codex,", None, "unknown plan"),
    ({"model": "claude-opus-5-6", "options": {"effort": "high"}}, "claude", None, "another lab"),
    ({"model": "gemini-4-neon", "options": [{"id": "thought_level", "value": "xhigh"}]}, "claude,neon", None, "another lab"),
    ({"model": "claude-opus-5-6", "options": {"effort": "low"}}, 'claude named="owner"', None, "another lab"),
    ({"model": "claude-sonnet-5-6"}, 'claude named="owner"', None, "another lab"),
    ({"model": "anthropic/claude-opus-5-6"}, 'claude named="owner"', None, "another lab"),
])
def test_job_models_refusals_record_nothing(tmp_path, target, authors, top_model, needle):
    jm = write_job_models(tmp_path)
    reason = launch(tmp_path, cls="prototype", authors=authors, target=target, model=top_model, job_models=jm)
    assert reason is not None and needle in reason
    assert not (tmp_path / "reviews").exists()
    # Refusal did not consume round 1: a valid launch still succeeds.
    assert launch(tmp_path, cls="prototype", authors="codex",
                  target={"model": "claude-opus-5-6", "options": {"effort": "high"}}, job_models=jm) is None
    assert len(records(tmp_path)) == 1


@pytest.mark.parametrize("authors, refused", [("claude", True), ("neon", True), ("codex", False)])
def test_job_models_other_labs_model_listed_under_a_plan(tmp_path, authors, refused):
    """Antigravity also offers Claude models; such a reviewer still belongs to Claude's lab."""
    models = json.loads(json.dumps(JOB_MODELS))
    models["jobs"]["review"]["neon"] = ["claude-opus-5-5/high"]
    target = {"model": "claude-opus-5-5", "providerInstanceId": "antigravity", "options": {"thought_level": "high"}}
    reason = launch(tmp_path, authors=authors, target=target, job_models=write_job_models(tmp_path, models))
    assert ("another lab must review" in (reason or "")) == refused
    assert (reason is None) != refused


def test_the_header_line_stays_as_older_copies_of_the_hook_know_it(tmp_path):
    """An old and a new copy can both check one launch, so nothing new may stand in the header."""
    for field in ("by=claude", 'named="owner"'):
        assert "first line" in launch(tmp_path, extra=field)


def test_the_authors_line_may_follow_another_line_but_not_the_brief(tmp_path):
    jm = write_job_models(tmp_path)
    target = {"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}}
    near = header() + "\nLaunch: v1 x=y\n\nAuthors: claude"
    assert launch(tmp_path, near, target=target, job_models=jm) is None
    far = header(round=2) + "\nx" * 5 + "\nAuthors: claude"
    assert "Authors: <plan>" in launch(tmp_path, far, request="req-2", target=target, job_models=jm)


def test_no_job_models_file_accepts_any_authors_line_unchecked(tmp_path):
    assert launch(tmp_path, authors='anything named="owner"') is None
    [row] = records(tmp_path)
    assert row["by"] == "anything" and row["named"] == "owner"


@pytest.mark.parametrize("kind", [
    "dangling", "fifo", "dir", "huge", "bad_json", "bad_version", "bool_version",
    "extra_key", "no_review", "non_list_settings", "no_slash", "two_plans",
    "deep", "no_plans", "suffix", "upper", "comma",
])
def test_broken_job_models_file_refuses_reviews_only(tmp_path, kind):
    path = tmp_path / "broken.json"
    if kind == "dangling":
        path.symlink_to(tmp_path / "nowhere")
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "dir":
        path.mkdir()
    elif kind == "huge":
        path.write_text(" " * (64 * 1024 + 1))
    elif kind == "bad_json":
        path.write_text("{")
    elif kind == "deep":
        path.write_text("[" * 60000)
    elif kind == "no_plans":
        path.write_text('{"version": 1, "jobs": {"review": {}}}')
    elif kind in ("suffix", "upper", "comma"):
        name = {"suffix": "claude-opus-5-6[1m]", "upper": "Claude", "comma": "a,b"}[kind]
        path.write_text(json.dumps({"version": 1, "jobs": {"review": {"claude": [f"{name}/high"]}}}))
    elif kind == "bad_version":
        path.write_text(json.dumps({**JOB_MODELS, "version": 2}))
    elif kind == "bool_version":
        path.write_text(json.dumps({**JOB_MODELS, "version": True}))
    elif kind == "extra_key":
        path.write_text(json.dumps({**JOB_MODELS, "order": ["neon"]}))
    elif kind == "no_review":
        path.write_text(json.dumps({"version": 1, "jobs": {"routine": JOB_MODELS["jobs"]["routine"]}}))
    elif kind == "non_list_settings":
        path.write_text(json.dumps({"version": 1, "jobs": {"review": {"claude": "claude-opus-5-6/high"}}}))
    elif kind == "no_slash":
        path.write_text(json.dumps({"version": 1, "jobs": {"review": {"claude": ["claude-opus-5-6"]}}}))
    elif kind == "two_plans":
        path.write_text(json.dumps({"version": 1, "jobs": {"review": {
            "claude": ["shared-model/high"], "codex": ["shared-model/high"]}}}))
    valid_target = {"model": "claude-opus-5-6", "options": {"effort": "high"}}
    reason = launch(tmp_path, authors="codex", target=valid_target, job_models=path)
    assert reason is not None and "job-models file" in reason
    assert not (tmp_path / "reviews").exists()
    # Non-review calls are unaffected.
    assert raw(tmp_path, {"tool_name": "mcp__t3-code__delegate_task",
                          "tool_input": {"role": "implementation", "task": "build"}}, job_models=path) is None
    # Forbidden-model check still runs first.
    forbidden = launch(tmp_path, authors="codex", target={"model": "gpt-6.2-sol"}, job_models=path)
    assert forbidden.startswith("Dispatch refused: model 'gpt-6.2-sol' is forbidden")


@pytest.mark.parametrize("review, target, authors, needle", [
    # The file alone says whose model it is: Claude's provider would let Claude answer for Codex.
    ({"codex": ["o3/high"]}, {"model": "o3", "providerInstanceId": "claudeAgent", "options": {"effort": "high"}}, "claude", "runs only claude models"),
    ({"codex": ["o3/high"]}, {"model": "o3", "providerInstanceId": "claudeAgent"}, 'claude named="owner"', "runs only claude models"),
    ({"codex": ["o3/high"]}, {"model": "o3", "providerInstanceId": "codex", "options": {"reasoningEffort": "high"}}, "claude", None),
    ({"codex": ["o3/high"]}, {"model": "o3", "providerInstanceId": "codex", "options": {"reasoningEffort": "high"}}, "codex", "another lab"),
    # Listed for Antigravity only, so Claude's own plan doesn't get it.
    ({"claude": [], "neon": ["claude-opus-5-5/high"]}, {"model": "claude-opus-5-5", "providerInstanceId": "claudeAgent", "options": {"effort": "high"}}, "codex", "plan 'claude' may not do reviews"),
    ({"claude": ["claude-opus-5-6/high"], "neon": ["claude-opus-5-5/high"]}, {"model": "claude-opus-5-5", "providerInstanceId": "claudeAgent", "options": {"effort": "high"}}, "codex", "not an exact match"),
    # A plan of another lab.
    ({"kimi": ["k3/high"]}, {"model": "k3", "providerInstanceId": "kimi-code", "options": {"effort": "high"}}, "claude", None),
    ({"kimi": ["k3/high"]}, {"model": "k3", "providerInstanceId": "kimi-code", "options": {"effort": "high"}}, "kimi", "another lab"),
    # An author whose plan isn't in the file at all.
    ({"codex": ["gpt-6.3-astra/high"]}, {"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}}, "neon", None),
])
def test_only_the_plan_that_would_run_it_counts(tmp_path, review, target, authors, needle):
    jm = write_job_models(tmp_path, {"version": 1, "jobs": {"review": review}})
    reason = launch(tmp_path, authors=authors, target=target, job_models=jm)
    assert (reason is None) if needle is None else (reason is not None and needle in reason)


def test_plan_missing_or_empty_in_review_job_refuses_reviewer_but_allows_author_and_named(tmp_path):
    partial = write_job_models(tmp_path, {
        "version": 1,
        "jobs": {
            "routine": {"claude": ["claude-opus-5-6/low"], "codex": ["gpt-6.3-astra/high"], "neon": ["gemini-4-neon/high"]},
            "review": {"claude": [], "codex": ["gpt-6.3-astra/high"]},
        },
    })
    # Missing (neon) and empty (claude) plans may not do reviews, and nothing is recorded.
    for plan, target in (
        ("claude", {"model": "claude-opus-5-6", "options": {"effort": "low"}}),
        ("neon", {"model": "gemini-4-neon", "options": {"thought_level": "high"}}),
    ):
        reason = launch(tmp_path, authors="codex", target=target, job_models=partial)
        assert reason is not None and f"plan '{plan}' may not do reviews" in reason
        assert not (tmp_path / "reviews").exists()
    # Both plans remain valid authors for an allowed reviewer.
    ok_target = {"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}}
    assert launch(tmp_path, bead="b-1", authors="claude,neon", target=ok_target, job_models=partial) is None
    # named= still allows those plans to review another lab's work, but never their own.
    assert launch(tmp_path, bead="b-2", authors='codex named="owner"',
                  target={"model": "claude-opus-5-6", "options": {"effort": "low"}}, job_models=partial) is None
    assert launch(tmp_path, bead="b-3", authors='codex named="owner"',
                  target={"model": "gemini-4-neon", "options": {"thought_level": "high"}}, job_models=partial) is None
    for plan, target in (
        ("claude", {"model": "claude-opus-5-6", "options": {"effort": "low"}}),
        ("neon", {"model": "gemini-4-neon", "options": {"thought_level": "high"}}),
    ):
        reason = launch(tmp_path, bead="b-4", authors=f'{plan} named="owner"', target=target, job_models=partial)
        assert reason is not None and "another lab" in reason


def test_job_models_leaves_experiments_and_non_reviews_unaffected(tmp_path):
    jm = write_job_models(tmp_path)
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    assert raw(tmp_path, {"tool_name": "mcp__t3-code__delegate_task",
                          "tool_input": {"role": "implementation", "task": "build"}}, job_models=jm) is None
    exp_dir = tmp_path / "experiments"
    exp_dir.mkdir()
    task = "Compare two files."
    import hashlib
    reg = {"kind": "review-experiment", "experiment": "trial-1", "bead": "test-1", "registered_at": 1700000000,
           "launches": {"exp-1": hashlib.sha256(task.encode()).hexdigest(),
                        "exp-2": hashlib.sha256(task.encode()).hexdigest()}}
    (exp_dir / "trial-1.json").write_text(json.dumps(reg))
    for req, file_path in (("exp-1", jm), ("exp-2", broken)):
        env = dict(environment(tmp_path, file_path), CLAVAIN_REVIEW_EXPERIMENT_DIR=str(exp_dir))
        res = subprocess.run([str(HOOK)], input=json.dumps({
            "tool_name": "mcp__t3-code__delegate_task",
            "tool_input": {"role": "review", "clientRequestId": req, "task": task}}),
            env=env, capture_output=True, text=True, timeout=20)
        assert res.returncode == 0 and not res.stdout.strip()


def test_job_models_two_copies_of_hook_for_one_call(tmp_path):
    jm = write_job_models(tmp_path)
    args = arguments(cls="prototype", request=None, authors='codex named="owner"',
                     target={"model": "claude-opus-5-6", "options": {"effort": "low"}})
    assert copies(tmp_path, args, SAME, job_models=jm) == 0
    [row] = records(tmp_path)
    assert row["by"] == "codex" and row["named"] == "owner"
    # Antigravity shapes with job-models file.
    ok_args = arguments(bead="test-ag", cls="prototype", request="ag-1", authors="claude",
                        target={"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}})
    assert raw(tmp_path, antigravity(ok_args, lazy=True), job_models=jm) == {"decision": "allow"}
    bad_args = arguments(bead="test-ag2", cls="prototype", request="ag-2", authors="codex",
                         target={"model": "gpt-6.3-astra", "options": {"reasoningEffort": "high"}})
    assert raw(tmp_path, antigravity(bad_args, lazy=False), job_models=jm)["decision"] == "deny"


def test_setting_and_author_checks_fail_when_removed(tmp_path):
    """Mutation control: removing either check makes its refusal case pass instead of deny."""
    jm = write_job_models(tmp_path)
    src = HOOK.read_text()
    (tmp_path / "scripts").symlink_to(ROOT / "scripts")
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()

    no_setting = src.replace('if f"{model}/{effort}" not in review_plans[plan]:', "if False:", 1)
    assert no_setting != src
    m1 = hooks_dir / "no-setting.py"
    m1.write_text(no_setting)
    m1.chmod(0o755)
    bad_setting = dict(authors="codex", target={"model": "claude-opus-5-6", "options": {"effort": "low"}})
    assert launch(tmp_path, job_models=jm, **bad_setting) is not None
    assert launch(tmp_path, job_models=jm, hook=m1, **bad_setting) is None

    no_author = src.replace("for plan in sorted(reviewers & set(authors)):", "for plan in ():", 1)
    assert no_author != src
    m2 = hooks_dir / "no-author.py"
    m2.write_text(no_author)
    m2.chmod(0o755)
    bad_author = dict(authors="claude", target={"model": "claude-opus-5-6", "options": {"effort": "high"}})
    assert launch(tmp_path, request="req-2", job_models=jm, **bad_author) is not None
    assert launch(tmp_path, request="req-3", job_models=jm, hook=m2, **bad_author) is None
