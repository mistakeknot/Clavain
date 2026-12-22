import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "scripts/clavain_selector/b5_shadow.py"
POLICY = ROOT / "config/routing.yaml"


def run(*rows, flags=("--shadow",)):
    assert TOOL.exists(), "B5 needs a metadata-only task shadow entry point"
    data = "".join(json.dumps(r) + "\n" for r in rows)
    return subprocess.run([sys.executable, str(TOOL), *flags], input=data, text=True, capture_output=True)


def test_policy_and_replay():
    cfg = yaml.safe_load(POLICY.read_text())["local_models"]
    assert "task_shadow" in cfg and cfg["mode"] == "off"
    result = run(*[{"task_class": c, "complexity": "C2", "role": "routine-execution", "privacy": "public", "pinned": False, "available": True}
                   for c in ("tagging", "summarization", "coding", "brainstorming", "design", "preliminary-review")])
    assert result.returncode == 0
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r["effort"] for r in rows] == ["none", "low", "minimal", "medium", "medium", "medium"]
    assert all(r["applied"] == "native" and r["reason"] == "candidate" for r in rows)


@pytest.mark.parametrize("override", [
    {"role": "cross-lab-review"}, {"role": "planning"}, {"role": "security"},
    {"agent": "interflux:review:fd-safety"}, {"agent": "fd-correctness"},
    {"complexity": "C3"}, {"complexity": "C5"}, {"privacy": "sensitive"},
    {"task_class": "unknown"}, {"role": None}, {"prompt": "NEVER_PRINT"},
    {"available": False}, {"pinned": True}, {"budget_ms": 100}, {"agent": []},
])
def test_exclusions(override):
    r = run(dict({"task_class": "coding", "complexity": "C1", "role": "routine-execution", "privacy": "public", "pinned": False, "available": True}, **override))
    assert r.returncode == 0 and "NEVER_PRINT" not in r.stdout+r.stderr
    d = json.loads(r.stdout)
    assert d["applied"] == "native" and d["model"] is None and d["reason"] != "candidate"


def test_shadow_only():
    assert run({}, flags=()).returncode != 0
    assert run({}, flags=("--enforce",)).returncode != 0
    assert json.loads(run({}).stdout)["model"] is None


def test_missing_permissions_and_health_abstain():
    row = dict(task_class="tagging", role="scout", complexity="C1")
    out = run(row, dict(row, privacy="public", pinned=False))
    assert all(json.loads(line)["model"] is None for line in out.stdout.splitlines())


def test_latency_filter_and_invalid_json():
    row = dict(task_class="coding", role="scout", complexity="C1",
               privacy="public", pinned=False, available=True, budget_ms=12210)
    out = run(row, dict(row, budget_ms=12209), dict(row, task_class="tagging"),
              dict(row, budget_ms=True))
    assert [json.loads(line)["reason"] for line in out.stdout.splitlines()] == [
        "candidate", "latency", "latency", "invalid"]
    result = subprocess.run([sys.executable, str(TOOL), "--shadow"], input="bad\n[]\n",
                            text=True, capture_output=True, check=True)
    assert [json.loads(line)["reason"] for line in result.stdout.splitlines()] == ["invalid"] * 2


def test_receipt_replay_uses_actual_role_and_rejects_missing_attestations():
    task = dict(task_class="coding", complexity="C2", privacy="public",
                pinned=False, available=True, budget_ms=15000)
    row = dict(kind="dispatch-run-receipt", role="routine-execution",
               task_class="coding", b5_task=task, thread_id="NEVER_PRINT")
    out = run(row, dict(row, role="cross-lab-review"),
              dict(row, b5_task=dict(task, budget_ms=1000)),
              dict(row, b5_task={"task_class": "coding"}),
              dict(row, b5_task=dict(task, role="scout")),
              dict(row, task_class="design"), {}, flags=("--shadow", "--receipts"))
    assert out.returncode == 0 and "NEVER_PRINT" not in out.stdout + out.stderr
    results = [json.loads(line) for line in out.stdout.splitlines()]
    assert [v["reason"] for v in results] == [
        "candidate", "protected-role", "latency", "restricted", "invalid", "invalid", "invalid"]
    assert all(v["applied"] == "native" for v in results)


@pytest.mark.parametrize("raw", [
    '{"task_class":"coding","role":"scout"}',
    '{"task_class":"coding","prompt":"NEVER_PRINT"}',
    '{"task_class":"NEVER_PRINT"}',
    '{"task_class":"coding","task_class":"design"}',
    '{"task_class":"coding","pinned":0}',
    '{"task_class":"coding","available":"true"}',
    '{"task_class":"coding","budget_ms":true}',
    '{"task_class":"coding","privacy":"public","agent":"NEVER_PRINT"}',
    '[]', '{}', 'not-json',
])
def test_bad_caller_input_never_reaches_a_provider(raw):
    p = subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), "--b5-task", raw,
                        "--help"], capture_output=True, text=True, timeout=20)
    assert p.returncode == 2 and "Invalid --b5-task" in p.stderr
    assert "NEVER_PRINT" not in p.stdout + p.stderr


def test_receipts_ignore_experiment_starts_but_keep_terminal_retries():
    task = dict(task_class="coding", complexity="C2", privacy="public",
                pinned=False, available=True)
    row = dict(kind="dispatch-run-receipt", role="routine-execution",
               task_class="coding", b5_task=task, dispatch_id="d")
    records = [dict(row, attempt_id=attempt, outcome=outcome)
               for attempt, outcome in (("a", "started"), ("a", "failed"),
                                        ("b", "started"), ("b", "completed"))]
    result = run(*records, flags=("--shadow", "--receipts"))
    assert result.returncode == 0
    assert [json.loads(line)["reason"] for line in result.stdout.splitlines()] == [
        "candidate", "candidate"]
