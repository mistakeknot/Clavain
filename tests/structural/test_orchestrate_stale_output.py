"""Regression tests for stale artifacts reused across dispatches (mk-meti)."""

import importlib.util
import os
import signal
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def orc(project_root: Path):
    spec = importlib.util.spec_from_file_location(
        "orchestrate", project_root / "scripts" / "orchestrate.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["orchestrate"] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("orchestrate", None)


STUB_PREAMBLE = """#!/bin/bash
while [[ $# -gt 0 ]]; do
  case "$1" in
    --prompt-file) PROMPT="$2"; shift 2;;
    -C) PROJ="$2"; shift 2;;
    -o) OUT="$2"; shift 2;;
    --tier) TIER="$2"; shift 2;;
    -s) SANDBOX="$2"; shift 2;;
    *) shift;;
  esac
done
"""


def _write_stub(path: Path, body: str) -> Path:
    path.write_text(STUB_PREAMBLE + body + "\n")
    path.chmod(0o755)
    return path


def _dispatch_inputs(orc, tmp_path: Path, timeout: int = 1):
    project = tmp_path / "project"
    project.mkdir()
    task = orc.Task(id="task-1", title="stale output", stage="test", files=[],
                    verification={"required": False, "checks": []})
    manifest = orc.Manifest(
        version=1,
        mode="dependency-driven",
        tier="fast",
        max_parallel=1,
        timeout_per_task=timeout,
        stages=[],
        tasks={task.id: task},
    )
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return project, task, manifest, run_dir


@pytest.mark.parametrize(
    "body,expected,retained",
    [
        ("exit 0", "pass", False),
        ("exit 3", "error", False),
        ('echo "STATUS: fail" > "$v"; touch -r "$PROMPT" "$v"', "fail", True),
        ('echo "STATUS: pass" > "$v"; touch -r "$PROMPT" "$v"', "pass", True),
        ('echo "STATUS: pass" > "$v"; touch -t 200001010000 "$v"; exit 3', "error", False),
        ('printf "STATUS: warn\\nSTATUS:\\n" > "$v"; touch -t 200001010000 "$v"', "error", False),
        ('printf "STATUS: pass\\nSTATUS: fail\\n" > "$v"; touch -t 200001010000 "$v"', "error", False),
        ('echo "no decision" > "$v"', "error", False),
        ('ln -s "$PROJ/pass" "$v"', "error", False),
        ('ln -s "$PROJ/pass" "$v"; exit 3', "error", False),
        ('ln "$PROJ/pass" "$v"', "error", False),
        ('mkfifo "$v"', "error", False),
    ],
)
def test_verdict_belongs_to_this_attempt(orc, tmp_path, body, expected, retained):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    (project / "pass").write_text("STATUS: pass\n")
    stub = _write_stub(
        tmp_path / "worker",
        'set -e\nv="$OUT.verdict"\ntouch -r "$PROMPT" "$PROJ/pass"\n' + body,
    )

    # Bound a mistaken blocking read of the FIFO, including on the old code.
    def expired(*_):
        pytest.fail("blocked while reading a nonregular verdict")

    if body.startswith("mkfifo"):
        original = signal.signal(signal.SIGALRM, expired)
        signal.alarm(5)
    try:
        result = orc.dispatch_task(task, manifest, str(project), None, {}, str(stub),
                                   "run", str(run_dir))
    finally:
        if body.startswith("mkfifo"):
            signal.alarm(0)
            signal.signal(signal.SIGALRM, original)
    assert result.status == expected, result.error
    assert (result.verdict_path is not None) == retained


@pytest.mark.parametrize("use_tmux", [False, True])
def test_unconfirmed_cleanup_blocks_launch(orc, tmp_path, monkeypatch, use_tmux):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    folder = run_dir / task.id
    folder.mkdir()
    (folder / "output.md.verdict").write_text("STATUS: pass\n")
    monkeypatch.setattr(orc, "_clear_dispatch_artifacts", lambda *_: None)

    def unexpected_launch(*args, **kwargs):
        pytest.fail("worker launched with an old verdict")

    monkeypatch.setattr(orc, "_dispatch_via_tmux", unexpected_launch)
    monkeypatch.setattr(orc, "run_in_group", unexpected_launch)
    result = orc.dispatch_task(task, manifest, str(project), None, {}, "unused",
                               "run", str(run_dir), use_tmux=use_tmux)
    assert result.status == "error"
    assert result.verdict_path is None


def test_retry_cannot_claim_an_earlier_attempts_work(orc, tmp_path):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    task.files = ["done"]
    for command, expected in [
        ('echo work > "$PROJ/done"; touch -t 203501010000 "$PROJ/done"; exit 3', "warn"),
        ("exit 3", "error"),
    ]:
        worker = _write_stub(tmp_path / "worker", command)
        result = orc.dispatch_task(task, manifest, str(project), None, {}, str(worker),
                                   "run", str(run_dir))
        assert result.status == expected, result.error


@pytest.mark.parametrize("phase", [None, "fix-1"])
def test_dispatch_removes_stale_artifacts_before_stub_runs(
    orc, tmp_path, monkeypatch, phase
):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    task_dir = run_dir / task.id
    task_dir.mkdir()
    stem = f"{phase}." if phase else ""
    output = task_dir / f"{stem}output.md"
    output.write_text("VERDICT: QUESTION stale?\n")
    output.with_suffix(output.suffix + ".verdict").write_text("STATUS: question\n")
    Path(f"{output}.verdict.pre-error").write_text("STATUS: error\n")

    stub = _write_stub(
        tmp_path / "dispatch.sh",
        """if [[ -e "$OUT" || -e "$OUT.verdict" || -e "$OUT.verdict.pre-error" ]]; then
  exit 41
fi
echo fresh > "$OUT"
printf "STATUS: pass\\n" > "$OUT.verdict"
""",
    )
    monkeypatch.setenv("CLAVAIN_DISPATCH_SH", str(stub))

    result = orc.dispatch_task(
        task,
        manifest,
        str(project),
        None,
        {},
        os.environ["CLAVAIN_DISPATCH_SH"],
        "testrun",
        str(run_dir),
        phase=phase,
    )

    assert result.status == "pass", result.error
    assert output.read_text() == "fresh\n"


def test_timeout_without_fresh_output_reports_exactly_that(
    orc, tmp_path, monkeypatch
):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    stub = _write_stub(tmp_path / "dispatch.sh", "sleep 5")
    monkeypatch.setenv("CLAVAIN_DISPATCH_SH", str(stub))

    result = orc.dispatch_task(
        task,
        manifest,
        str(project),
        None,
        {},
        os.environ["CLAVAIN_DISPATCH_SH"],
        "testrun",
        str(run_dir),
    )

    assert result.status == "error"
    assert result.output_path is None
    assert "timed out, no fresh output" in (result.error or "")


def test_fresh_question_output_is_parked_after_timeout(
    orc, tmp_path, monkeypatch
):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    task_dir = run_dir / task.id
    task_dir.mkdir()
    (task_dir / "output.md").write_text("VERDICT: QUESTION stale question?\n")
    stub = _write_stub(
        tmp_path / "dispatch.sh",
        'echo "VERDICT: QUESTION which colour?" > "$OUT"; sleep 5',
    )
    monkeypatch.setenv("CLAVAIN_DISPATCH_SH", str(stub))

    result = orc.run_task_pipeline(
        task,
        manifest,
        str(project),
        None,
        {},
        None,
        {},
        os.environ["CLAVAIN_DISPATCH_SH"],
        "testrun",
        str(run_dir),
    )

    assert result.status == "question"
    assert result.error == "executor asks: which colour?"


def test_backdated_verdict_sidecar_is_treated_as_absent(
    orc, tmp_path, monkeypatch
):
    project, task, manifest, run_dir = _dispatch_inputs(orc, tmp_path)
    stub = _write_stub(
        tmp_path / "dispatch.sh",
        'printf "STATUS: warn\\n" > "$OUT.verdict"; touch -t 200001010000 "$OUT.verdict"',
    )
    monkeypatch.setenv("CLAVAIN_DISPATCH_SH", str(stub))

    result = orc.dispatch_task(
        task,
        manifest,
        str(project),
        None,
        {},
        os.environ["CLAVAIN_DISPATCH_SH"],
        "testrun",
        str(run_dir),
    )

    assert result.status == "pass"
    assert result.verdict_path is None
