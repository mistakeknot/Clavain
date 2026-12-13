"""The design-author role is GPT-6.3 Astra at xhigh, direct, with no fallback.

Bead mk-cm1up.2.1. The governed design-author role resolves only gpt-6.3-astra
at xhigh with the caller's decision context, and refuses (never substitutes)
when that model or effort is unavailable. Ordinary roles are untouched: the
role-resolution and dispatch goldens carry every other role's rows, and this
module checks that no other role can reach the design-author seat.

Resolution under a floored reasoning context (foundational-invariants,
difficult-verification, capability-failure) needs an `ic` whose effort ladder
knows GPT-6.3. An older `ic` refuses there; these tests accept only the exact
seat or a refusal, so either build proves the role never falls back. Only
dry runs: no model service is invoked.
"""
import json
import os
from pathlib import Path

import pytest
import yaml

import orchlib as o

pytestmark = pytest.mark.requires_ic

ROLE = "design-author"
TIER = "design-author-astra"
MODEL = "gpt-6.3-astra"
EFFORT = "xhigh"
POLICY = o.ROOT / "config" / "routing.yaml"
FLOORED = ("foundational-invariants", "difficult-verification", "capability-failure")


def _cfg():
    return yaml.safe_load(POLICY.read_text())


def _resolve(home, reasons=(), **context):
    ctx = Path(home) / "ctx.json"
    ctx.write_text(json.dumps({"reasons": list(reasons), "rationale": "design-author check", **context}))
    r = o.run([o.real_ic(), "--json", "route", "dispatch", f"--policy={POLICY}",
               f"--role={ROLE}", f"--context-file={ctx}"], env=o.hermetic_env(Path(home)))
    return r.returncode, (json.loads(r.stdout) if r.returncode == 0 else None), r.stderr


def _assert_exact_seat(out):
    assert out is not None
    assert out["profile_ref"] == TIER
    p = out["profile"]
    assert (p["backend"], p["model"], p["reasoning_effort"]) == ("codex", MODEL, EFFORT)
    assert out["fallback_chain"] == []


def test_policy_maps_the_role_to_one_seat_with_no_fallback():
    cfg = _cfg()
    d = cfg["dispatch"]
    assert d["roles"][ROLE] == TIER
    tier = d["tiers"][TIER]
    assert tier["role"] == ROLE
    assert (tier["backend"], tier["model"], tier["reasoning_effort"]) == ("codex", MODEL, EFFORT)
    assert tier["fallbacks"] == []
    assert MODEL in cfg["reasoning"]["frontier_models"]
    holders = sorted(n for n, t in d["tiers"].items() if t.get("model") == MODEL)
    assert holders == [TIER], f"{MODEL} must hold the design-author seat only: {holders}"


def test_no_other_role_reaches_the_design_author_seat():
    d = _cfg()["dispatch"]
    tiers = d["tiers"]
    for role, head in d["roles"].items():
        if role == ROLE:
            continue
        seen, todo = set(), [head]
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo += tiers[n].get("fallbacks", [])
        assert TIER not in seen, f"{role} reaches {TIER}"


def test_unelevated_context_resolves_the_exact_seat(tmp_path):
    rc, out, err = _resolve(tmp_path)
    assert rc == 0, err
    _assert_exact_seat(out)
    assert out is not None and out["decision_context"]["reasons"] == []


@pytest.mark.parametrize("reasons", [(r,) for r in o.REASONS] + [tuple(o.REASONS)],
                         ids=lambda rs: ",".join(rs))
def test_elevated_context_resolves_the_exact_seat_or_refuses(tmp_path, reasons):
    rc, out, err = _resolve(tmp_path, reasons)
    if rc == 0:
        _assert_exact_seat(out)
        assert out is not None and out["decision_context"]["reasons"] == list(reasons)
    else:
        # Only an ic without the GPT-6.3 effort ladder refuses, and only where a
        # floor applies; it must refuse outright rather than pick another seat.
        assert set(reasons) & set(FLOORED), err
        assert "no eligible model satisfies reasoning contract" in err


@pytest.mark.parametrize("reasons", [(), ("foundational-invariants",)], ids=["none", "floored"])
def test_unavailable_model_refuses_instead_of_substituting(tmp_path, reasons):
    rc, out, err = _resolve(tmp_path, reasons, available_models=["gpt-6.2-astra", "claude-opus-5-5"])
    assert rc != 0 and out is None
    assert ROLE in err


# dispatch.role_effort_minimums holds design-author at xhigh. An ic built with
# role_effort_minimums support refuses a lower effort_override; an older ic
# ignores the key (installed builds without the GPT-6.3 ladder still refuse any
# design-author override as unsupported, but an ic with the ladder and without
# the key accepts it). Set ORCHCOMPAT_IC_ROLE_MINIMUMS=1 when the ic under test
# has the support, so a regression fails instead of skipping. dispatch.sh
# refuses on its own whatever ic returns: see test_design_author_guard.py.
IC_HAS_ROLE_MINIMUMS = os.environ.get("ORCHCOMPAT_IC_ROLE_MINIMUMS") == "1"
MINIMUM_REFUSAL = f"is below the role's minimum effort \"{EFFORT}\""


@pytest.mark.parametrize("reasons", [(), ("foundational-invariants",)], ids=["none", "floored"])
@pytest.mark.parametrize("override", ["low", "medium", "high"])
def test_direct_resolution_refuses_an_override_below_the_minimum(tmp_path, override, reasons):
    rc, out, err = _resolve(tmp_path, reasons, effort_override=override)
    if rc == 0 and not IC_HAS_ROLE_MINIMUMS:
        pytest.skip("this ic ignores dispatch.role_effort_minimums; dispatch.sh refuses on its own")
    assert rc != 0 and out is None
    if IC_HAS_ROLE_MINIMUMS:
        assert MINIMUM_REFUSAL in err, err
    else:
        assert MINIMUM_REFUSAL in err or "no eligible model satisfies reasoning contract" in err, err


@pytest.mark.parametrize("reasons", [(), ("foundational-invariants",)], ids=["none", "floored"])
def test_direct_resolution_accepts_an_override_at_the_minimum(tmp_path, reasons):
    rc, out, err = _resolve(tmp_path, reasons, effort_override=EFFORT)
    if rc != 0 and not IC_HAS_ROLE_MINIMUMS:
        assert "no eligible model satisfies reasoning contract" in err, err
        return
    assert rc == 0, err
    _assert_exact_seat(out)


def _dry(tmp_path, *extra, reasons=(), codex_version="9.9.9", **context):
    rig = o.Rig(tmp_path / "rig", real_ic_path=o.real_ic(), codex_version=codex_version)
    rig.ctx.write_text(json.dumps({"reasons": list(reasons), "rationale": "design-author check", **context}))
    return rig.dispatch("--role", ROLE, *rig.base_args(), "--dry-run", *extra,
                        CLAVAIN_ROUTING_POLICY=POLICY, CLAVAIN_DECISION_CONTEXT=rig.ctx)


def test_dispatch_dry_run_launches_astra_at_xhigh(tmp_path):
    r = _dry(tmp_path)
    assert r.returncode == 0, r.stderr
    cmd = r.stdout.splitlines()[0]
    assert cmd.startswith("codex exec ")
    assert f"-m {MODEL} " in cmd and f"model_reasoning_effort={EFFORT} " in cmd


def test_dispatch_refuses_a_codex_below_the_minimum(tmp_path):
    r = _dry(tmp_path, codex_version="0.177.0")
    assert r.returncode != 0
    assert r.stdout == "", "no command may be emitted for a substitute seat"
    assert "requires Codex >= 0.177.1" in r.stderr


@pytest.mark.parametrize("extra", [
    ("--model", "gpt-6.2-astra"), ("--reasoning-effort", "high"),
    ("--tier", "planning-astra"), ("--service-tier", "fast"),
], ids=lambda e: e[0])
def test_dispatch_rejects_seat_overrides(tmp_path, extra):
    r = _dry(tmp_path, *extra)
    assert r.returncode != 0 and r.stdout == ""
    assert "--role cannot be combined" in r.stderr


@pytest.mark.parametrize("reasons", [(), ("foundational-invariants",)], ids=["none", "floored"])
@pytest.mark.parametrize("override", ["low", "medium", "high"])
def test_dispatch_dry_run_refuses_an_override_below_the_minimum(tmp_path, override, reasons):
    # Refused by ic when it has role_effort_minimums support, by dispatch.sh
    # otherwise; either way no command is emitted.
    r = _dry(tmp_path, reasons=reasons, effort_override=override)
    assert r.returncode != 0 and r.stdout == ""
    assert ROLE in r.stderr


def test_dispatch_refuses_the_neon_code_slice(tmp_path):
    r = _dry(tmp_path, "--neon-code-slice")
    assert r.returncode != 0 and r.stdout == ""
    assert "--neon-code-slice requires an authoring or planning role" in r.stderr


def test_dispatch_refuses_a_bb_seat(tmp_path):
    r = _dry(tmp_path, "--via", "bb")
    assert r.returncode != 0 and r.stdout == ""
    assert "unsupported BB seat role 'design-author'" in r.stderr
