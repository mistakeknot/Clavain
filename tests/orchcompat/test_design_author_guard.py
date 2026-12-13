"""dispatch.sh keeps design-author on its exact seat whatever `ic` returns.

Bead mk-cm1up.2.1. The fake `ic` here plays an older Intercore that ignores
dispatch.role_effort_minimums and returns a lowered effort with rc 0, so these
tests show the governed path refusing on its own. They also show that no flag
can change the model or effort Codex runs after the resolved `-m` and
`-c model_reasoning_effort=`, and that a refused dispatch launches nothing and
writes no receipt claiming a seat that never ran. No real `ic` and no model
service: the model CLIs are fakes that log their argv.
"""
import importlib.util
import json

import pytest

import orchlib as o

ROLE = "design-author"
MODEL = "gpt-6.3-astra"
EFFORT = "xhigh"
POLICY = o.ROOT / "config" / "routing.yaml"
READER = o.ROOT / "scripts" / "role-effort-minimum.py"
BELOW = ("low", "medium", "high")
FLOORED = ("foundational-invariants",)


def _rig(tmp_path, effort=EFFORT, reasons=(), **context):
    rig = o.Rig(tmp_path / "rig")
    rig.use_route(ROLE)
    route_file = rig.t / "route.json"
    route = json.loads(route_file.read_text())
    route["profile"]["reasoning_effort"] = effort
    route["decision_context"].update({"reasons": list(reasons), **context})
    route["classification_reasons"] = list(reasons)
    route_file.write_text(json.dumps(route))
    rig.ctx.write_text(json.dumps({"reasons": list(reasons), "rationale": "design-author guard", **context}))
    return rig


def _run(rig, *extra):
    return rig.dispatch("--role", ROLE, *rig.base_args(), *extra, CLAVAIN_DECISION_CONTEXT=rig.ctx)


def _assert_nothing_ran(rig, r):
    assert r.returncode != 0, r.stderr
    assert rig.calls() == [], "no model CLI may start"
    assert rig.receipts() == [], "no receipt may report a run that did not happen"


def _pairs(argv):
    return [argv[i:i + 2] for i in range(len(argv) - 1)]


def test_exact_seat_runs_and_the_receipt_reports_it(tmp_path):
    rig = _rig(tmp_path)
    r = _run(rig)
    assert r.returncode == 0, r.stderr
    (call,) = rig.calls()
    assert call["cli"] == "codex"
    argv = call["argv"]
    pairs = _pairs(argv)
    assert ["-m", MODEL] in pairs and ["-c", f"model_reasoning_effort={EFFORT}"] in pairs
    # Nothing after the resolved seat can override it.
    models = [p[1] for p in pairs if p[0] in ("-m", "--model")]
    efforts = [p[1] for p in pairs if p[0] in ("-c", "--config") and "reasoning_effort" in p[1]]
    assert models == [MODEL] and efforts == [f"model_reasoning_effort={EFFORT}"], argv
    assert not any(a in ("-p", "--profile", "--oss", "--local-provider") for a in argv), argv
    (rec,) = rig.receipts()
    assert (rec["role"], rec["backend"], rec["model"], rec["effort"], rec["outcome"]) == (
        ROLE, "codex", MODEL, EFFORT, "completed")


@pytest.mark.parametrize("reasons", [(), FLOORED], ids=["none", "floored"])
@pytest.mark.parametrize("effort", BELOW)
def test_a_lowered_effort_from_an_older_ic_is_refused(tmp_path, effort, reasons):
    rig = _rig(tmp_path, effort=effort, reasons=reasons, effort_override=effort)
    r = _run(rig)
    _assert_nothing_ran(rig, r)
    assert f"effort_override '{effort}' is below the role's minimum effort '{EFFORT}'" in r.stderr


@pytest.mark.parametrize("effort", BELOW)
def test_a_lowered_seat_is_excluded_even_without_an_override(tmp_path, effort):
    rig = _rig(tmp_path, effort=effort)
    r = _run(rig)
    _assert_nothing_ran(rig, r)
    assert f"effort '{effort}' is below role '{ROLE}' minimum '{EFFORT}'; excluded" in r.stderr


@pytest.mark.parametrize("override", BELOW)
def test_an_override_below_the_minimum_is_refused_even_if_ic_returns_xhigh(tmp_path, override):
    rig = _rig(tmp_path, effort=EFFORT, effort_override=override)
    r = _run(rig)
    _assert_nothing_ran(rig, r)
    assert "below the role's minimum effort" in r.stderr


def test_an_override_at_the_minimum_runs_the_exact_seat(tmp_path):
    rig = _rig(tmp_path, effort=EFFORT, effort_override=EFFORT)
    r = _run(rig)
    assert r.returncode == 0, r.stderr
    (rec,) = rig.receipts()
    assert (rec["model"], rec["effort"]) == (MODEL, EFFORT)


SEAT_CHANGING_FLAGS = [
    ("-c", "model=gpt-6.2-astra"), ("-cmodel_reasoning_effort=low",),
    ("--config", "model_reasoning_effort=low"), ("--config=model=gpt-6.2-astra",),
    ("-p", "fast"), ("-pfast",), ("--profile", "fast"), ("--profile=fast",),
    ("--oss",), ("--local-provider", "ollama"), ("--local-provider=ollama",),
    ("-mgpt-6.2-astra",), ("--model=gpt-6.2-astra",), ("--reasoning-effort=low",),
    ("--tier=planning-astra",), ("--service-tier=fast",), ("--to=claude",), ("--engine=claude",),
]


@pytest.mark.parametrize("extra", SEAT_CHANGING_FLAGS, ids=lambda e: " ".join(e))
def test_flags_that_could_change_the_seat_are_refused(tmp_path, extra):
    rig = _rig(tmp_path)
    r = _run(rig, *extra)
    _assert_nothing_ran(rig, r)
    assert "could change the model or effort that runs and is refused" in r.stderr
    assert rig.ic_calls() == [], "refused before routing"


def test_ordinary_roles_keep_their_passthrough(tmp_path):
    rig = o.Rig(tmp_path / "rig")
    rig.use_route("scout")
    r = rig.dispatch("--role", "scout", *rig.base_args(), "-c", "foo=bar",
                     CLAVAIN_DECISION_CONTEXT=rig.ctx)
    assert r.returncode == 0, r.stderr
    (call,) = rig.calls()
    assert ["-c", "foo=bar"] in _pairs(call["argv"])


def test_ordinary_roles_have_no_minimum(tmp_path):
    rig = o.Rig(tmp_path / "rig")
    rig.use_route("scout")
    rig.ctx.write_text(json.dumps({"reasons": [], "rationale": "x", "effort_override": "low"}))
    r = rig.dispatch("--role", "scout", *rig.base_args(), CLAVAIN_DECISION_CONTEXT=rig.ctx)
    assert r.returncode == 0, r.stderr
    assert "minimum" not in r.stderr


# --- the policy reader -----------------------------------------------------

def _reader():
    spec = importlib.util.spec_from_file_location("role_effort_minimum", READER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read(tmp_path, text, *roles):
    p = tmp_path / "policy.yaml"
    p.write_text(text)
    return o.run([o.py(), READER, p, *roles], env=o.hermetic_env(tmp_path))


def test_reader_finds_the_design_author_minimum_in_the_policy(tmp_path):
    r = o.run([o.py(), READER, POLICY, ROLE], env=o.hermetic_env(tmp_path))
    assert (r.returncode, r.stdout.strip()) == (0, EFFORT), r.stderr
    r = o.run([o.py(), READER, POLICY, "scout", "routine-execution"], env=o.hermetic_env(tmp_path))
    assert (r.returncode, r.stdout) == (0, ""), r.stderr


def test_reader_without_pyyaml_agrees_with_pyyaml():
    mod = _reader()
    text = POLICY.read_text()
    assert mod._load_block(text) == mod._load_yaml(text) == {ROLE: EFFORT}


def test_reader_takes_the_stricter_of_two_roles(tmp_path):
    r = _read(tmp_path, "dispatch:\n  role_effort_minimums:\n    a: medium\n    b: xhigh\n", "a", "b")
    assert (r.returncode, r.stdout.strip()) == (0, "xhigh")


@pytest.mark.parametrize("text", [
    "dispatch:\n  role_effort_minimums:\n    design-author: max\n",
    "dispatch:\n  role_effort_minimums: [design-author]\n",
    "dispatch: [1]\n",
], ids=["unknown-effort", "not-a-mapping", "dispatch-not-a-mapping"])
def test_reader_fails_closed_on_a_shape_it_cannot_trust(tmp_path, text):
    r = _read(tmp_path, text, ROLE)
    assert r.returncode == 2 and r.stdout == ""


@pytest.mark.parametrize("text", [
    "dispatch:\n  role_effort_minimums: {design-author: xhigh}\n",
    "dispatch:\n  role_effort_minimums:\n    design-author: [xhigh]\n",
    "dispatch:\n  role_effort_minimums:\n    a: high\n  role_effort_minimums:\n    b: low\n",
], ids=["flow-style", "nested-value", "declared-twice"])
def test_block_reader_fails_closed_on_layouts_it_does_not_parse(text):
    mod = _reader()
    with pytest.raises(mod.PolicyShapeError):
        mod._load_block(text)


def test_dispatch_refuses_when_the_minimum_cannot_be_read(tmp_path):
    rig = _rig(tmp_path)
    bad = tmp_path / "routing.yaml"
    bad.write_text(POLICY.read_text().replace("    design-author: xhigh\n", "    design-author: max\n", 1))
    r = rig.dispatch("--role", ROLE, *rig.base_args(), CLAVAIN_DECISION_CONTEXT=rig.ctx,
                     CLAVAIN_ROUTING_POLICY=bad)
    _assert_nothing_ran(rig, r)
    assert "could not read dispatch.role_effort_minimums" in r.stderr
