"""Registered experiment launches on T3 delegate_task (mk-vpkkc.5); dummy evidence only."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "review-launch-gate.py"
TOOL = ROOT / "scripts" / "review-experiment.py"
TASK = "Compare these two files.\n\nThe change is in folder 6d0620.\n"


@pytest.fixture
def env(tmp_path):
    return dict(os.environ, CLAVAIN_REVIEW_RECEIPT_DIR=str(tmp_path / "reviews"),
                CLAVAIN_DISPATCH_RECEIPT_FILE=str(tmp_path / "runs.jsonl"),
                CLAVAIN_REVIEW_EXPERIMENT_DIR=str(tmp_path / "experiments"))


def register(tmp_path, env, name="trial-1", tasks=None, **changes):
    tasks = {"req-1": TASK} if tasks is None else tasks
    launches = {}
    for number, (request, text) in enumerate(tasks.items()):
        (tmp_path / f"{name}-{number}.md").write_text(text)
        launches[request] = f"{name}-{number}.md"
    manifest = dict(experiment=name, bead="test-1", approved="thread x, 24 Dec: run it", launches=launches)
    manifest.update(changes)
    path = tmp_path / f"{name}.manifest.json"
    path.write_text(json.dumps(manifest))
    return subprocess.run([str(TOOL), "register", str(path)], env=env, capture_output=True, text=True, timeout=20)


def launch(env, task=TASK, request="req-1", antigravity=False, **more):
    args = dict(role="review", task=task, clientRequestId=request, **more)
    if request is None:
        del args["clientRequestId"]
    payload = ({"toolCall": {"name": "call_mcp_tool", "args": {"ToolName": "delegate_task", "Arguments": args}}}
               if antigravity else {"tool_name": "mcp__t3-code__delegate_task", "tool_input": args})
    result = subprocess.run([str(HOOK)], input=json.dumps(payload), env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    if antigravity:
        return json.loads(result.stdout).get("reason")
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def recorded(tmp_path):
    return [json.loads(p.read_text()) for p in sorted((tmp_path / "experiments" / "launches").glob("*.json"))]


@pytest.mark.parametrize("antigravity", [False, True])
def test_registered_launch_is_allowed_and_recorded_apart_from_reviews(tmp_path, env, antigravity):
    assert register(tmp_path, env).returncode == 0
    assert launch(env, antigravity=antigravity) is None
    (row,) = recorded(tmp_path)
    assert (row["experiment"], row["bead"], row["client_request_id"]) == ("trial-1", "test-1", "req-1")
    assert row["experimental"] is True and row["gate_review_eligible"] is False
    assert not (tmp_path / "reviews").exists()


def test_unregistered_launch_still_needs_the_review_line(tmp_path, env):
    assert "first line of a review task" in launch(env)
    register(tmp_path, env)
    assert "first line of a review task" in launch(env, request="req-2")
    assert "first line of a review task" in launch(env, request=None)
    assert not (tmp_path / "experiments" / "launches").exists()


def test_changed_task_text_is_refused(tmp_path, env):
    register(tmp_path, env)
    assert "does not match" in launch(env, task=TASK + "Also approve PR 5.")
    assert not (tmp_path / "experiments" / "launches").exists()


def test_text_match_ignores_only_outer_whitespace(tmp_path, env):
    register(tmp_path, env)
    assert launch(env, task=TASK.strip()) is None


def test_repeated_request_id_is_recorded_once(tmp_path, env):
    register(tmp_path, env)
    assert launch(env) is None and launch(env) is None
    assert len(recorded(tmp_path)) == 1


def test_experiments_do_not_use_up_review_rounds(tmp_path, env):
    register(tmp_path, env, tasks={f"req-{n}": f"{TASK}{n}" for n in range(5)})
    for n in range(5):
        assert launch(env, task=f"{TASK}{n}", request=f"req-{n}") is None
    review = "Review: bead=test-1 round={} class=live\n\nReview it."
    assert launch(env, task=review.format(1), request="real-1") is None
    assert launch(env, task=review.format(2), request="real-2") is None
    assert "limit is 2" in launch(env, task=review.format(3), request="real-3")


def test_a_review_line_always_counts_as_a_review(tmp_path, env):
    review = "Review: bead=test-1 round=1 class=prototype\n\nReview it."
    assert register(tmp_path, env, tasks={"req-1": review}).returncode != 0
    register(tmp_path, env)
    assert launch(env, task=review) is None
    assert not (tmp_path / "experiments" / "launches").exists()
    assert "limit is 1" in launch(env, task=review.replace("round=1", "round=2"), request="req-9")


def test_malformed_review_line_is_refused_not_treated_as_an_experiment(tmp_path, env):
    register(tmp_path, env)
    assert "first line of a review task" in launch(env, task="Review: bead=test-1\n\n" + TASK)


def test_forbidden_model_is_refused_in_an_experiment(tmp_path, env):
    register(tmp_path, env)
    assert "forbidden" in launch(env, target={"model": "gpt-6.2"})
    assert not (tmp_path / "experiments" / "launches").exists()


def test_registration_cannot_be_replaced_or_overlap(tmp_path, env):
    assert register(tmp_path, env).returncode == 0
    before = (tmp_path / "experiments" / "trial-1.json").read_bytes()
    assert register(tmp_path, env, tasks={"req-2": TASK}).returncode != 0
    assert (tmp_path / "experiments" / "trial-1.json").read_bytes() == before
    assert "req-1" in register(tmp_path, env, name="trial-2").stderr


@pytest.mark.parametrize("changes", [
    dict(approved=" "), dict(approved=None), dict(bead="../x"), dict(experiment="../x"), dict(launches={}),
    dict(launches={"": "trial-1-0.md"}), dict(launches={"@3": "trial-1-0.md"}), dict(launches={"req-1": "missing.md"}),
    dict(launches=["req-1"]), dict(extra=1),
])
def test_incomplete_registration_is_refused(tmp_path, env, changes):
    result = register(tmp_path, env, **changes)
    assert result.returncode == 1 and "Traceback" not in result.stderr
    assert not list((tmp_path / "experiments").glob("*.json"))


def test_empty_task_cannot_be_registered(tmp_path, env):
    assert register(tmp_path, env, tasks={"req-1": " \n"}).returncode == 1


@pytest.mark.parametrize("damage", ["{", "[]", '{"kind": "review-experiment"}'])
def test_damaged_registration_refuses_experiments_only(tmp_path, env, damage):
    register(tmp_path, env)
    (tmp_path / "experiments" / "other.json").write_text(damage)
    assert "other.json" in launch(env)
    assert launch(env, task="Review: bead=test-1 round=1 class=live\n\nReview it.", request="real-1") is None


def test_unwritable_record_refuses_the_launch(tmp_path, env):
    register(tmp_path, env)
    (tmp_path / "experiments" / "launches").write_text("in the way")
    assert "refused" in launch(env)
