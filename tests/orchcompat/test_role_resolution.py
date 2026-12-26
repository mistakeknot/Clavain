"""Role x reason semantic verification through the real `ic route dispatch`.

For each of the 17 dispatch roles, each decision-context reason set (none, the
five single reasons, all five) and each producer identity (none, Anthropic,
OpenAI), the real `ic route dispatch` resolves the role from the policy passed
explicitly.

Unlike the retired SHA-256 byte-pinned golden/role_resolution.json, these tests
assert policy semantics directly against config/routing.yaml and
scripts/model_catalog.py, while continuing to verify `ic`'s exact `policy_hash`
provenance on every resolved decision. Comment edits and slot upgrades no longer
require regenerating a 1.4 MB byte-pinned table.
"""
import json
import sys
from pathlib import Path

import pytest
import yaml

import orchlib as o

sys.path.insert(0, str(o.ROOT / "scripts"))
import model_catalog  # noqa: E402

pytestmark = pytest.mark.requires_ic

REVIEW_ROLES = {"validation", "cross-lab-review", "plan-review"}
EFFORT_RANKS = ("low", "medium", "high", "xhigh", "persistent")


def _load_policy_and_catalog():
    pol = o.policy_under_test()
    cfg = yaml.safe_load(pol.read_text(encoding="utf-8"))
    cat = model_catalog.ModelCatalog.from_dict(cfg, policy_path=pol)
    return cfg, cat


def _expand_dfs(tiers, head):
    seen, out = set(), []

    def visit(ref):
        if ref in seen:
            return
        seen.add(ref)
        out.append(ref)
        for fb in (tiers[ref].get("fallbacks") or []):
            visit(fb)

    visit(head)
    return out


@pytest.fixture(scope="module")
def actual_table(tmp_path_factory):
    return o.role_table(o.real_ic(), o.policy_under_test(), tmp_path_factory.mktemp("home"))


def test_table_covers_every_role_and_reason(actual_table):
    for role in o.ROLES:
        for reasons in o.REASON_SETS:
            for producer in o.PRODUCERS:
                assert o.case_key(role, reasons, producer) in actual_table


def test_every_case_satisfies_semantic_contract(actual_table):
    cfg, catalog = _load_policy_and_catalog()
    dispatch = cfg["dispatch"]
    tiers = dispatch["tiers"]
    roles = dispatch["roles"]
    floors = dispatch.get("effort_floors") or {}
    exemptions = dispatch.get("effort_floor_exemptions") or {}
    forbidden = catalog.forbidden_models()

    for role in o.ROLES:
        for reasons in o.REASON_SETS:
            for producer in o.PRODUCERS:
                key = o.case_key(role, reasons, producer)
                got = actual_table[key]
                active_floors = [
                    floors[r] for r in reasons
                    if r in floors and r not in exemptions.get(role, [])
                ]

                if role in REVIEW_ROLES and producer is None:
                    assert got["rc"] == 1 and "requires --producer-identity" in got["error"], key
                    continue

                if active_floors:
                    min_rank = max(EFFORT_RANKS.index(f) for f in active_floors)
                    canonical_prod = catalog.resolve_slot(producer) if producer is not None else None
                    # routine-execution redirects to deep-execution when elevated; check the effective chain.
                    effective_role = "deep-execution" if (role == "routine-execution" and reasons) else role
                    chain_refs = _expand_dfs(tiers, roles[effective_role])
                    has_eligible = any(
                        tiers[ref]["backend"] != "main"
                        and catalog.resolve_slot(tiers[ref]["model"]) != canonical_prod
                        and any(
                            e in EFFORT_RANKS and EFFORT_RANKS.index(e) >= min_rank
                            for e in catalog.efforts(catalog.resolve_slot(tiers[ref]["model"]))
                        )
                        for ref in chain_refs
                    )
                    if not has_eligible:
                        # No non-producer seat can represent the floor (e.g. backend: main or Sonnet 5.6 medium cap).
                        assert got["rc"] != 0, key
                        continue

                assert got["rc"] == 0, f"{key}: unexpected failure: {got}"
                seats = [{"profile_ref": got["profile_ref"], "backend": got["backend"],
                          "model": got["model"], "effort": got["effort"],
                          "service_tier": got["service_tier"]}] + list(got["fallbacks"])
                assert seats, key

                for seat in seats:
                    ref = seat["profile_ref"]
                    assert ref in tiers, (key, ref)
                    tier = tiers[ref]
                    expected_model = catalog.resolve_slot(tier["model"])
                    assert seat["model"] == expected_model, (key, ref, seat)
                    assert seat["model"] not in forbidden, (key, ref, seat)
                    assert seat["backend"] == tier["backend"], (key, ref, seat)
                    assert seat["service_tier"] == tier["service_tier"], (key, ref, seat)
                    if active_floors:
                        min_rank = max(EFFORT_RANKS.index(f) for f in active_floors)
                        assert EFFORT_RANKS.index(seat["effort"]) >= min_rank, (key, ref, seat)
                    else:
                        assert seat["effort"] == tier["reasoning_effort"], (key, ref, seat)

                if producer is not None:
                    canonical_producer = catalog.resolve_slot(producer)
                    assert all(s["model"] != canonical_producer for s in seats), (key, seats)

    # Pin main-integrator unfloored chain effort (catches pilot-opus effort mutation).
    mi = actual_table[o.case_key("main-integrator", (), None)]
    assert mi["rc"] == 0
    pilot = next((fb for fb in mi["fallbacks"] if fb["profile_ref"] == "pilot-opus"), None)
    assert pilot is not None and pilot["effort"] == "high", mi


def test_comment_edit_preserves_role_resolution_and_updates_policy_hash(home, tmp_path):
    """Adding a comment updates ic's policy_hash provenance without altering decisions."""
    orig = o.policy_under_test()
    copy_pol = tmp_path / "routing-with-comment.yaml"
    copy_pol.write_bytes(orig.read_bytes() + b"\n# harmless comment for semantic resilience test\n")
    assert o.policy_sha256(copy_pol) != o.policy_sha256(orig)

    ic = o.real_ic()
    for role, reasons, producer in (
        ("planning", (), None),
        ("routine-execution", (), None),
        ("cross-lab-review", ("difficult-verification",), "claude-opus-5-5"),
        ("plan-review", ("foundational-invariants",), "claude-opus-5-5"),
        ("main-integrator", (), None),
    ):
        before = o.resolve_role(ic, orig, role, reasons, producer, home)
        after = o.resolve_role(ic, copy_pol, role, reasons, producer, home)
        assert before == after, (role, reasons, producer)


def test_policy_roles_are_the_pinned_role_list():
    roles = yaml.safe_load(o.policy_under_test().read_text())["dispatch"]["roles"]
    assert sorted(roles) == sorted(o.ROLES), "a role was added or removed: extend orchlib.ROLES"


@pytest.mark.parametrize("role", ["validation", "cross-lab-review", "plan-review"])
def test_review_roles_refuse_without_producer(role, home):
    got = o.resolve_role(o.real_ic(), o.policy_under_test(), role, (), None, home)
    assert got["rc"] == 1 and "requires --producer-identity" in got["error"]


def test_unknown_role_and_unknown_reason_are_refused(home):
    ic, pol = o.real_ic(), o.policy_under_test()
    assert o.resolve_role(ic, pol, "no-such-role", (), None, home) == {
        "rc": 1, "error": 'role "no-such-role": no dispatch profile found'}
    got = o.resolve_role(ic, pol, "planning", ("bogus",), None, home)
    assert got == {"rc": 1, "error": 'unknown classification reason "bogus"'}


def test_missing_policy_file_is_refused(home, tmp_path):
    got = o.resolve_role(o.real_ic(), tmp_path / "absent.yaml", "planning", (), None, home)
    assert got["rc"] != 0
