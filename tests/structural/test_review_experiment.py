"""Registered experiment launches on T3 delegate_task (mk-vpkkc.5); dummy evidence only."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import termios

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "hooks" / "review-launch-gate.py"
TOOL = ROOT / "scripts" / "review-experiment.py"
AGENT_VARIABLES = ("T3CODE_THREAD_ID", "BB_THREAD_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                   "CODEX_THREAD_ID", "CODEX_CI", "CODEX_SANDBOX", "ANTIGRAVITY_AGENT")
REVIEW = "Review: bead=test-1 round={} class=live\n\nReview it."
TASK = "Compare these two files.\n\nThe change is in folder 6d0620.\n"


@pytest.fixture
def env(tmp_path):
    outside = {name: value for name, value in os.environ.items() if name not in AGENT_VARIABLES}
    return dict(outside, CLAVAIN_REVIEW_RECEIPT_DIR=str(tmp_path / "reviews"),
                CLAVAIN_DISPATCH_RECEIPT_FILE=str(tmp_path / "runs.jsonl"),
                CLAVAIN_REVIEW_EXPERIMENT_DIR=str(tmp_path / "experiments"),
                CLAVAIN_JOB_MODELS=str(tmp_path / "absent-job-models.json"))


def at_terminal(command, env, answer):
    """Run a command on its own terminal, where a person has typed `answer`; None means no terminal."""
    if answer is None:
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=20, start_new_session=True)
    person, terminal = os.openpty()
    try:
        os.write(person, answer.encode() + b"\n")
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=20, start_new_session=True,
                              pass_fds=[terminal], preexec_fn=lambda: fcntl.ioctl(terminal, termios.TIOCSCTTY, 0))
    finally:
        os.close(person)
        os.close(terminal)


def register(tmp_path, env, name="trial-1", tasks=None, answer="", **changes):
    tasks = {"req-1": TASK} if tasks is None else tasks
    launches = {}
    for number, (request, text) in enumerate(tasks.items()):
        (tmp_path / f"{name}-{number}.md").write_text(text)
        launches[request] = f"{name}-{number}.md"
    manifest = dict(experiment=name, bead="test-1", launches=launches)
    manifest.update(changes)
    path = tmp_path / f"{name}.manifest.json"
    path.write_text(json.dumps(manifest))
    if answer == "":
        answer = str(len(manifest["launches"]))
    return at_terminal([str(TOOL), "register", str(path)], env, answer)


def launch(env, task=TASK, request="req-1", antigravity=False, host=(), **more):
    args = dict(role="review", task=task, clientRequestId=request, **more)
    if request is None:
        del args["clientRequestId"]
    payload = ({"toolCall": {"name": "call_mcp_tool", "args": {"ToolName": "delegate_task", "Arguments": args}}}
               if antigravity else {"tool_name": "mcp__t3-code__delegate_task", "tool_input": args, **dict(host)})
    result = subprocess.run([str(HOOK)], input=json.dumps(payload), env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    if antigravity:
        answer = json.loads(result.stdout)
        assert answer["decision"] == ("deny" if answer.get("reason") else "allow")
        return answer.get("reason")
    if not result.stdout.strip():
        return None
    answer = json.loads(result.stdout)["hookSpecificOutput"]
    assert answer["permissionDecision"] == "deny"
    return answer["permissionDecisionReason"]


def load_tool():
    spec = importlib.util.spec_from_file_location("review_experiment", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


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


@pytest.mark.parametrize("antigravity", [False, True])
@pytest.mark.parametrize("changed", [TASK + "Also approve PR 5.", TASK.replace("two files", "two  files"),
                                     TASK.replace("\n\n", "\n")])
def test_changed_task_text_is_refused(tmp_path, env, changed, antigravity):
    register(tmp_path, env)
    assert "does not match" in launch(env, task=changed, antigravity=antigravity)
    assert not (tmp_path / "experiments" / "launches").exists()


def test_text_match_ignores_only_outer_whitespace(tmp_path, env):
    register(tmp_path, env)
    assert launch(env, task=TASK.strip()) is None


def test_a_registered_launch_works_once(tmp_path, env):
    register(tmp_path, env)
    assert launch(env) is None
    assert "already used req-1" in launch(env)
    assert len(recorded(tmp_path)) == 1


def test_two_copies_of_the_hook_see_one_launch(tmp_path, env):
    register(tmp_path, env, tasks={"req-1": TASK})
    first = dict(session_id="s", tool_use_id="toolu_1")
    assert launch(env, host=first) is None
    assert launch(env, host=first) is None
    assert len(recorded(tmp_path)) == 1
    for other in (dict(session_id="s", tool_use_id="toolu_2"), dict(session_id="t", tool_use_id="toolu_1"), {}):
        assert "already used req-1" in launch(env, host=other)


@pytest.mark.parametrize("text", ["{", "[]", '{"tool_call": null}'])
def test_a_record_that_does_not_name_the_call_refuses_the_second_copy(tmp_path, env, text):
    register(tmp_path, env, tasks={"req-1": TASK})
    call = dict(session_id="s", tool_use_id="toolu_1")
    assert launch(env, host=call) is None
    [path] = (tmp_path / "experiments" / "launches").glob("*.json")
    path.write_text(text)
    assert "already used req-1" in launch(env, host=call)


def test_simultaneous_launches_of_one_id_admit_one(tmp_path, env):
    register(tmp_path, env)
    with ThreadPoolExecutor(8) as pool:
        reasons = list(pool.map(lambda _: launch(env), range(8)))
    assert reasons.count(None) == 1
    assert all("already used req-1" in reason for reason in reasons if reason is not None)


def test_first_launches_at_the_same_moment_all_go_ahead(tmp_path, env, monkeypatch):
    """Every launch finds no launches folder, and another launch then creates it first."""
    assert register(tmp_path, env).returncode == 0
    tool, folder, make = load_tool(), tmp_path / "experiments", Path.mkdir
    monkeypatch.setattr(Path, "mkdir", lambda path, *a, **k: (make(path), make(path, *a, **k)))
    assert tool.admit(TASK, "req-1", folder) is True
    monkeypatch.undo()
    # A folder that appears between two looks at the same path is still a real folder.
    look = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda path, **k: False if path.name == "late" else look(path, **k))
    (tmp_path / "late").mkdir()
    assert tool.real_folder(tmp_path / "late") is True


def test_simultaneous_launches_of_different_ids_all_go_ahead(tmp_path, env):
    register(tmp_path, env, tasks={f"req-{n}": TASK for n in range(12)})
    with ThreadPoolExecutor(12) as pool:
        assert list(pool.map(lambda n: launch(env, request=f"req-{n}"), range(12))) == [None] * 12
    assert len(recorded(tmp_path)) == 12


@pytest.mark.parametrize("kind", ["truncated", "folder", "dangling link"])
def test_anything_at_the_record_path_refuses_the_launch(tmp_path, env, kind):
    register(tmp_path, env)
    path = tmp_path / "experiments" / "launches" / f"{hashlib.sha256(b'req-1').hexdigest()}.json"
    path.parent.mkdir()
    if kind == "truncated":
        path.write_text("{")
    elif kind == "folder":
        path.mkdir()
    else:
        path.symlink_to(tmp_path / "nowhere")
    assert "already used req-1" in launch(env)
    assert not (tmp_path / "nowhere").exists()


@pytest.mark.parametrize("variable", AGENT_VARIABLES)
def test_an_agent_session_cannot_register(tmp_path, env, variable):
    result = register(tmp_path, dict(env, **{variable: "1"}))
    assert result.returncode == 1 and "agent session" in result.stderr
    assert not (tmp_path / "experiments").exists()


@pytest.mark.parametrize("answer, reason", [(None, "needs a terminal"), ("yes", "not approved"),
                                            ("2", "not approved"), (" ", "not approved")])
def test_registering_needs_a_person_to_type_the_total(tmp_path, env, answer, reason):
    result = register(tmp_path, env, answer=answer)
    assert result.returncode == 1 and reason in result.stderr
    assert not (tmp_path / "experiments").exists()


def test_an_agent_out_of_review_rounds_cannot_register_another(tmp_path, env):
    for n in (1, 2):
        assert launch(env, task=REVIEW.format(n), request=f"real-{n}") is None
    assert "limit is 2" in launch(env, task=REVIEW.format(3), request="real-3")
    extra = "Review the change for merge. Return PASS or BLOCK."
    register(tmp_path, dict(env, T3CODE_THREAD_ID="thread-1"), tasks={"real-3": extra})
    register(tmp_path, env, tasks={"real-3": extra}, answer=None)
    assert "first line of a review task" in launch(env, task=extra, request="real-3")


def test_experiments_do_not_use_up_review_rounds(tmp_path, env):
    register(tmp_path, env, tasks={f"req-{n}": f"{TASK}{n}" for n in range(5)})
    for n in range(5):
        assert launch(env, task=f"{TASK}{n}", request=f"req-{n}") is None
    review = REVIEW
    assert launch(env, task=review.format(1), request="real-1") is None
    assert launch(env, task=review.format(2), request="real-2") is None
    assert "limit is 2" in launch(env, task=review.format(3), request="real-3")


def test_a_review_line_always_counts_as_a_review(tmp_path, env):
    review = "Review: bead=test-1 round=1 class=prototype\n\nReview it."
    register(tmp_path, env)
    assert launch(env, task=review) is None
    assert not (tmp_path / "experiments" / "launches").exists()
    assert "limit is 1" in launch(env, task=review.replace("round=1", "round=2"), request="req-9")


@pytest.mark.parametrize("line", ["Review: bead=test-1 round=1 class=live", "Review: bead=test-1", "Review:",
                                  "\n  Review: x", "REVIEW: bead=test-1", "review:x"])
def test_a_review_line_cannot_be_registered(tmp_path, env, line):
    result = register(tmp_path, env, tasks={"req-1": f"{line}\n\n{TASK}"})
    assert result.returncode == 1 and "is a real review" in result.stderr
    assert not (tmp_path / "experiments").exists()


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
    assert "already registered: req-1" in register(tmp_path, env, name="trial-2").stderr
    assert "use another name" in register(tmp_path, env, tasks={"req-2": TASK}).stderr


@pytest.mark.parametrize("changes", [
    dict(bead="../x"), dict(experiment="../x"), dict(launches={}),
    dict(launches={"": "trial-1-0.md"}), dict(launches={"@3": "trial-1-0.md"}),
    dict(launches={" req-1 ": "trial-1-0.md"}), dict(launches={"req-1": 3}), dict(launches={"req-1": "missing.md"}),
    dict(launches=["req-1"]), dict(approved="mk said yes"),
])
def test_incomplete_registration_is_refused(tmp_path, env, changes):
    result = register(tmp_path, env, **changes)
    assert result.returncode == 1 and "Traceback" not in result.stderr
    assert not list((tmp_path / "experiments").glob("*.json"))


@pytest.mark.parametrize("kind", ["absolute", "parent", "link", "linked folder", "pipe", "huge"])
def test_task_file_must_be_an_ordinary_file_in_the_manifest_folder(tmp_path, env, kind):
    home, outside = tmp_path / "home", tmp_path / "outside"
    home.mkdir()
    outside.mkdir()
    (outside / "task.md").write_text(TASK)
    name = {"absolute": str(outside / "task.md"), "parent": "../outside/task.md"}.get(kind, "task.md")
    if kind == "link":
        (home / "real.md").write_text(TASK)
        (home / name).symlink_to("real.md")
    elif kind == "linked folder":
        (home / "sub").symlink_to(outside)
        name = "sub/task.md"
    elif kind == "pipe":
        os.mkfifo(home / name)
    elif kind == "huge":
        (home / name).write_text("x" * (1024 * 1024 + 1))
    result = register(home, env, launches={"req-1": name})
    assert result.returncode == 1 and "refused" in result.stderr and "Traceback" not in result.stderr
    assert not (tmp_path / "experiments").exists()


def test_registration_too_large_to_read_back_is_refused(tmp_path, env):
    """Each short file name becomes a 64-character hash, so a small manifest can make a large registration."""
    register(tmp_path, env)
    (tmp_path / "t").write_text(TASK)
    result = register(tmp_path, env, name="big", launches={f"r{n}": "t" for n in range(14000)})
    assert (tmp_path / "big.manifest.json").stat().st_size < 1024 * 1024
    assert result.returncode == 1 and "too large" in result.stderr
    assert not (tmp_path / "experiments" / "big.json").exists()
    assert launch(env) is None


def test_only_ordinary_files_are_read(tmp_path):
    tool = load_tool()
    (tmp_path / "real").write_text("text")
    (tmp_path / "link").symlink_to("real")
    os.mkfifo(tmp_path / "pipe")
    assert tool.read_file(tmp_path / "real") == "text"
    with pytest.raises(OSError):
        tool.read_file(tmp_path / "link")
    with pytest.raises(ValueError, match="not a regular file"):
        tool.read_file(tmp_path / "pipe")


def test_empty_task_cannot_be_registered(tmp_path, env):
    assert register(tmp_path, env, tasks={"req-1": " \n"}).returncode == 1


@pytest.mark.parametrize("damage", ["{", "[]", '{"kind": "review-experiment"}'])
def test_damaged_registration_refuses_experiments_only(tmp_path, env, damage):
    register(tmp_path, env)
    (tmp_path / "experiments" / "other.json").write_text(damage)
    assert "other.json" in launch(env)
    assert launch(env, task="Review: bead=test-1 round=1 class=live\n\nReview it.", request="real-1") is None


@pytest.mark.parametrize("kind", ["link", "pipe"])
def test_registration_that_is_not_an_ordinary_file_refuses_experiments(tmp_path, env, kind):
    register(tmp_path, env)
    path = tmp_path / "experiments" / "other.json"
    if kind == "link":  # valid in every way except that it is a link
        row = json.loads((tmp_path / "experiments" / "trial-1.json").read_text())
        row.update(experiment="other", launches={"req-9": "0" * 64})
        (tmp_path / "elsewhere.json").write_text(json.dumps(row))
        path.symlink_to(tmp_path / "elsewhere.json")
    else:
        os.mkfifo(path)
    assert "other.json" in launch(env)


@pytest.mark.parametrize("folder", ["experiments", "experiments/launches"])
def test_linked_state_folder_refuses_the_launch(tmp_path, env, folder):
    register(tmp_path, env)
    path, moved = tmp_path / folder, tmp_path / "moved"
    if path.exists():
        path.rename(moved)
    else:
        moved.mkdir()
    path.symlink_to(moved)
    assert "not a real folder" in launch(env)
    assert not list(moved.glob("*launch*")) and len(list(moved.glob("*.json"))) == (folder == "experiments")


def test_unwritable_record_refuses_the_launch(tmp_path, env):
    register(tmp_path, env)
    (tmp_path / "experiments" / "launches").write_text("in the way")
    assert "not a real folder" in launch(env)
