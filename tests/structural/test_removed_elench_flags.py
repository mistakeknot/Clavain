"""The Elench launch options are gone: refuse them, but keep reading old records."""
import copy
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("task_delivery_removed", ROOT / "scripts/task-delivery.py")
delivery = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(delivery)

CASES = [
    ["--elench-decision", "d.json", "hello"],
    ["--elench-decision=d.json", "hello"],
    ["--elench-lane", "shadow", "hello"],
    ["--neon-scan-receipt", "r.json", "hello"],
    ["--neon-scan-receipt=r.json", "hello"],
    ["hello", "--elench-decision", "d.json"],
    ["--", "--elench-decision"],
    ["--name", "--elench-decision", "hello"],
    ["--name=--elench-decision=d.json", "hello"],
]


@pytest.mark.parametrize("args", CASES)
def test_dispatch_refuses_removed_flags_before_launch(args, tmp_path):
    marker = tmp_path / "launched"
    for name in ("codex", "claude", "kimi"):
        fake = tmp_path / name
        fake.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    run = subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), "-C", str(tmp_path), *args],
                         env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 2, run.stderr
    assert "removed_launch_flag" in run.stderr
    assert not marker.exists()


def test_dispatch_allows_text_that_only_mentions_a_removed_flag(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path)}
    run = subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), "--dry-run", "-C", str(tmp_path),
                          "Explain what --elench-decision did"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert "removed_launch_flag" not in run.stderr


@pytest.mark.parametrize("args", CASES)
def test_enrolled_dispatch_refuses_removed_flags(args, monkeypatch):
    monkeypatch.setattr(delivery, "dispatch_environment", dict)
    with pytest.raises(ValueError, match="removed launch flag"):
        delivery.prepare_dispatch([], "made-up", "routine-execution", args)


@pytest.mark.parametrize("kind", ["dispatch-request", "binding", "execution"])
def test_old_records_with_elench_fields_still_validate(kind):
    delivery.validate_elench_metadata(kind, {"elench_decision_digest": "a" * 64, "elench_lane": "primary"})


def test_old_records_keep_their_blinding_check():
    with pytest.raises(ValueError, match="blinding"):
        delivery.validate_elench_metadata("acceptance", {"funes_injection_digest": "a" * 64})


@pytest.mark.parametrize("name,value", [("DIGEST", "a" * 64), ("LANE", "primary"), ("SCAN_RECEIPT", "/tmp/r.json")])
@pytest.mark.parametrize("child", ["role-resolved", "auto"])
def test_child_refuses_an_inherited_binding(child, name, value, tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), f"CLAVAIN_ELENCH_PARENT_{name}": value}
    args = ["--role-resolved"] if child == "role-resolved" else ["--to", "codex"]
    if child == "auto":
        env["CLAVAIN_AUTO_DISPATCH"] = "1"
    run = subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), *args, "--dry-run", "-C", str(tmp_path), "hello"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 2, run.stderr
    assert "inherited an Elench binding" in run.stderr


INHERITED = {
    "CLAVAIN_ELENCH_PARENT_DIGEST": "a" * 64,
    "CLAVAIN_ELENCH_PARENT_LANE": "primary",
    "CLAVAIN_ELENCH_PARENT_SCAN_RECEIPT": "/tmp/r.json",
}


def _dispatch_with_inherited_binding(tmp_path, *args):
    env = {**os.environ, **INHERITED, "HOME": str(tmp_path)}
    env.pop("CLAVAIN_AUTO_DISPATCH", None)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return subprocess.run(["bash", str(ROOT / "scripts/dispatch.sh"), "--dry-run", "-C", str(tmp_path), *args],
                          env=env, capture_output=True, text=True, timeout=60)


def test_child_option_after_a_swallowed_separator_is_still_refused(tmp_path):
    run = _dispatch_with_inherited_binding(tmp_path, "--name", "--", "--role-resolved", "hello")
    assert run.returncode == 2, run.stderr
    assert "inherited an Elench binding" in run.stderr


@pytest.mark.parametrize("args", [["hello"], ["--name", "--role-resolved", "hello"], ["hello", "--role-resolved"]])
def test_outer_launch_ignores_a_stale_binding(args, tmp_path):
    run = _dispatch_with_inherited_binding(tmp_path, *args)
    assert run.returncode == 0, run.stderr
    assert "inherited an Elench binding" not in run.stderr


def test_a_stale_binding_never_reaches_the_launched_process(tmp_path):
    env = {**os.environ, **INHERITED, "HOME": str(tmp_path)}
    # Run only the lines that read and clear the variables, then list what a launched process would get.
    source = (ROOT / "scripts/dispatch.sh").read_text(encoding="utf-8")
    start = source.index('INHERITED_ELENCH_BINDING="')
    end = source.index("\n\n", start)
    run = subprocess.run(["bash", "-c", source[start:end] + '\nenv; echo "saved=$INHERITED_ELENCH_BINDING"'],
                         env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0
    assert "CLAVAIN_ELENCH_PARENT_" not in run.stdout
    for value in INHERITED.values():
        assert value in run.stdout.split("saved=", 1)[1]


@pytest.fixture
def enrolled_record():
    enr = dict(
        schema_version=1,
        cohort_id="c-launch",
        cohort_kind="internal-tooling",
        enrollment_id="e-launch",
        bead_id="b-launch",
        objective="Launch binding verification",
        enrolled_at="2026-12-20T01:00:00Z",
        manifest_sha256="a" * 64,
        role="main-integrator",
        model="claude-opus-5-5",
        parent_session_id="parent-l1",
        implementation_dispatched=False,
        evidence_kind="prospective_manual_enrollment",
        execution_status="enrolled",
        independent_acceptance="pending",
    )
    enr_dec = dict(
        id=1,
        rule_matched="measured-delivery-enrollment",
        context_json=json.dumps(enr),
        selected_model="claude-opus-5-5",
        agent="main-integrator",
        session_id="parent-l1",
        bead_id="b-launch",
        decided_at=1797728400,
    )
    return enr_dec


@pytest.mark.parametrize("args", [["--", "-i--elench-notes"], ["--name", "-i--elench-notes", "hello"]])
def test_enrolled_dispatch_allows_text_that_looks_like_an_attached_value(args, enrolled_record, monkeypatch):
    monkeypatch.setattr(delivery, "dispatch_environment", dict)
    command, _, _ = delivery.prepare_dispatch([enrolled_record], "e-launch", "routine-execution", args)
    assert command[-len(args):] == args


def test_saved_lessons_stay_public_only():
    lessons = json.loads((ROOT / "config/elench-funes-lessons.json").read_text(encoding="utf-8"))
    text = json.dumps(lessons)
    assert "sanitized_interop" not in text and "gensysven" not in text


def test_task_delivery_old_records_blinding_and_smuggling_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enrolled_record
):
    for key in list(os.environ):
        if key.startswith(("CODEX_", "OPENAI_", "ANTHROPIC_", "CLAUDE_", "CLAVAIN_", "KIMI_", "INTERSPECT_", "INTERFERE_")):
            monkeypatch.delenv(key, raising=False)
    td = delivery
    enr_dec = enrolled_record

    # Valid shadow dispatch-request with budget, scorecard join keys, and funes_injection_digest
    shadow_req = dict(
        cohort_id="c-launch",
        enrollment_id="e-launch",
        dispatch_id="d-shadow-1",
        role="routine-execution",
        elench_decision_digest="b" * 64,
        elench_lane="shadow",
        funes_injection_digest="c" * 64,
        budget={"time_budget_s": 180, "token_budget": 4096, "quota_floor_pct": 25.0},
        repo_id=1151593132,
        pr_number=318,
        head_sha="d" * 40,
        work_key="work-key-1",
        review_round=1,
    )
    assert td.validate_record("dispatch-request", shadow_req, [enr_dec]) == shadow_req

    # Invalid elench_lane rejected on records
    bad_lane_rec = copy.deepcopy(shadow_req)
    bad_lane_rec["elench_lane"] = "bogus"
    with pytest.raises(ValueError, match="elench_lane"):
        td.validate_record("dispatch-request", bad_lane_rec, [enr_dec])

    # Blinding violation: funes_injection_digest on tier1_review, primary, None, or acceptance rejected
    for bad_lane in ("tier1_review", "primary", None):
        bad = copy.deepcopy(shadow_req)
        bad["elench_lane"] = bad_lane
        with pytest.raises(ValueError, match="blinding violation"):
            td.validate_record("dispatch-request", bad, [enr_dec])

    rev_binding = dict(
        enrollment_id="e-launch",
        cohort_id="c-launch",
        manifest_sha256="a" * 64,
        provider="codex",
        session_id="rev-s1",
        thread_id="rev-s1",
        attempt_id="att-1",
        role="cross-lab-review",
        model="gpt-6.3-astra",
        configuration_sha256="1" * 64,
        executable="/bin/codex",
        executable_sha256="2" * 64,
        evidence_path="/evidence/rev.jsonl",
    )
    rev_dec = dict(
        id=2,
        rule_matched="measured-delivery-binding",
        context_json=json.dumps(rev_binding),
        selected_model="gpt-6.3-astra",
        agent="cross-lab-review",
        session_id="rev-s1",
        bead_id="b-launch",
        decided_at=1797728500,
    )
    acc_with_funes = dict(
        enrollment_id="e-launch",
        cohort_id="c-launch",
        status="accepted",
        reviewer_identity="rev-s1",
        producer_identity="parent-l1",
        reviewer_model="gpt-6.3-astra",
        producer_model="claude-opus-5-5",
        reviewer_binding_decision_id=2,
        evidence_refs=["review.json"],
        elench_lane="shadow",
        funes_injection_digest="c" * 64,
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("acceptance", acc_with_funes, [enr_dec, rev_dec], verify_native=False)

    # Blinding violation on tier1_review lane even for routine-execution role, and on plan-review
    bad_manifest_t1 = dict(
        cohort_id="c-launch",
        enrollment_id="e-launch",
        dispatch_id="d-t1-1",
        role="routine-execution",
        elench_decision_digest="b" * 64,
        elench_lane="tier1_review",
        input_manifest=["/work/diff.patch", "/shadow/case-01.prediction.json"],
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("dispatch-request", bad_manifest_t1, [enr_dec])

    bad_plan_shadow = dict(
        cohort_id="c-launch",
        enrollment_id="e-launch",
        dispatch_id="d-plan-1",
        role="plan-review",
        elench_lane="shadow",
    )
    with pytest.raises(ValueError, match="blinding violation"):
        td.validate_record("dispatch-request", bad_plan_shadow, [enr_dec])

    # Non-finite or negative budget rejected fail-closed
    bad_budget = copy.deepcopy(shadow_req)
    bad_budget["budget"]["time_budget_s"] = -5
    with pytest.raises(ValueError, match="budget.time_budget_s"):
        td.validate_record("dispatch-request", bad_budget, [enr_dec])

    # prepare_dispatch: reject all smuggled routing overrides (including attached and '=' forms)
    for smuggled in (
        ["--name", "--", "--role-resolved"],
        ["--name", "--", "--role", "routine-execution"],
        ["--name", "--", "--model", "other-model"],
        ["--name", "--prompt-file", "--role-resolved"],
        ["--model=other-model"],
        ["--role=routine-execution"],
        ["-mother-model"],
        ["-cmodel_reasoning_effort=low"],
        ["-pcustom"],
    ):
        with pytest.raises(ValueError, match="routing overrides are prohibited"):
            td.prepare_dispatch([enr_dec], "e-launch", "cross-lab-review", smuggled)

    # prepare_dispatch: refuse removed flags after prompt, after '--', or as any option's value
    dec_file = tmp_path / "dec.json"
    dec_file.write_text("{}", encoding="utf-8")
    for misplaced in (
        ["do the task", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64],
        ["--name", "--elench-decision", "hi"],
        ["--name", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64, "hi"],
        ["--", "--elench-decision", str(dec_file), "--elench-digest", "e" * 64],
        ["--policy", "--elench-decision", "hi"],
        ["--policy=--elench-decision=" + str(dec_file), "hi"],
        ["--custom-flag=--elench-decision=" + str(dec_file), "hi"],
        ["do the task", "--custom-flag=--elench-decision"],
        ["--", "--custom-flag=--neon-scan-receipt=/tmp/r.json"],
        ["-C", str(tmp_path), "--validator-relationship", "--elench-decision=" + str(dec_file), "--capacity-substitute", "--elench-digest=" + "e" * 64, "hi"],
        ["--producer-identity", "--elench-lane=tier1_review", "hi"],
        ["-i--elench-decision", "hi"],
    ):
        with pytest.raises(ValueError, match="removed launch flag"):
            td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", misplaced)

    # prepare_dispatch refuses role-owned or path flag names consumed as values of other flags (R4-1)
    for smuggled_val in (
        ["--name", "--producer-identity", "hi"],
        ["--name=--producer-identity", "hi"],
        ["--phase", "--prompt-file", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--name", "--validator-relationship", "hi"],
        ["--name", "--capacity-substitute", "hi"],
    ):
        with pytest.raises(ValueError, match="misplaced flag"):
            td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", smuggled_val)

    # Inline prompt prose mentioning 'pre-reveal' is NOT falsely blocked on review roles (R2-4)
    cmd_prose, _, _ = td.prepare_dispatch(
        [enr_dec],
        "e-launch",
        "cross-lab-review",
        ["Please audit the pre-reveal checklist documentation"],
    )
    assert "Please audit the pre-reveal checklist documentation" in cmd_prose

    # Blinding: pre-reveal paths are refused on review roles, however the path is passed
    for bad_input_args in (
        ["--prompt-file", str(tmp_path / "case-01.sealed.json")],
        ["--review-input", str(tmp_path / "case-01.prediction.json")],
        ["--review-packet", str(tmp_path / "pre-reveal-notes.md")],
        ["--template", str(tmp_path / "pre_reveal_tpl.md")],
        ["--plan", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--add-dir", str(tmp_path / "pre_reveal_dir") + "/"],
        ["--submit-held", str(tmp_path / "case-01.prediction.json")],
        ["--hold-prompt", str(tmp_path / "case-01.sealed.json")],
        ["--output-schema", str(tmp_path / "pre-reveal" / "schema.json")],
        ["--output-schema=" + str(tmp_path / "case-01.prediction.json")],
        ["-i" + str(tmp_path / "pre-reveal" / "plan.md")],
        ["-C" + str(tmp_path / "pre-reveal")],
        ["--producer-identity", "openai", "--prompt-file", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--producer-identity", "openai", "--plan", str(tmp_path / "pre-reveal" / "plan.md")],
        ["--producer-identity", "openai", "--add-dir", str(tmp_path / "pre_reveal_dir") + "/"],
        ["--producer-identity", "openai", "--context-file", str(tmp_path / "case-01.prediction.json")],
        ["--name", "--", "--review-input", str(tmp_path / "case-01.sealed.json")],
    ):
        with pytest.raises(ValueError, match="blinding violation"):
            td.prepare_dispatch([enr_dec], "e-launch", "cross-lab-review", bad_input_args)
    for opt_val_flag in ("--review-input", "--review-packet", "--template"):
        with pytest.raises(ValueError, match="non-option value"):
            td.prepare_dispatch([enr_dec], "e-launch", "routine-execution", [opt_val_flag, "--dry-run"])


def test_task_delivery_value_flag_parity_with_dispatch_sh():
    """Every value-taking flag parsed by scripts/dispatch.sh is classified in task-delivery.py."""
    td = delivery
    src = (ROOT / "scripts/dispatch.sh").read_text(encoding="utf-8")
    match = re.search(r"while \[\[ \$# -gt 0 \]\]; do\n(.*?)\ndone", src, re.S)
    assert match is not None
    arms = re.findall(r"^\s{4}(-[^\n\)]+)\)\n(.*?);;", match.group(1), re.M | re.S)
    dispatch_val_flags: set[str] = set()
    for pat, body in arms:
        if pat in ("--", "-*"):
            continue
        is_val = ("require_arg" in body) or ("shift 2" in body)
        if not is_val:
            continue
        for tok in pat.split("|"):
            tok = tok.strip()
            if not tok.endswith("=*"):
                dispatch_val_flags.add(tok)
    classified = (
        td.PROHIBITED_ROUTING_FLAGS
        | td.PATH_VALUE_FLAGS
        | td.OTHER_DISPATCH_VALUE_FLAGS
    )
    missing = sorted(dispatch_val_flags - classified)
    assert not missing, f"Unclassified dispatch.sh value flags in task-delivery.py: {missing}"
