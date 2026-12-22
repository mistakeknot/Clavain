"""Current Sol seats preserve their effort and authority classifications."""

from pathlib import Path
import sys

import yaml

AUTHORITY_SEATS = {"main-sol", "release-authority-sol"}
JUDGMENT_SEATS = {"planning-sol"}
DEEP_SEATS = {"deep", "deep-clavain", "deep-sol", "deep-exec-sol"}
# mk-mhuo2.1: the default execution seats are Sol at high (routine included).
EXECUTION_SOL_SEATS = {"routine-exec-sol", "deep-exec-sol"}
HIGH_SEATS = AUTHORITY_SEATS | JUDGMENT_SEATS | DEEP_SEATS | EXECUTION_SOL_SEATS
# Roster Rule 6 classes (scripts/roster/generate.py ROLE_CLASS) barred from Sol-medium.
RULE6_BARRED_ROLES = {"main-integrator", "release-authority", "frontier-planning", "escalation", "planning"}


def _dispatch_and_catalog(project_root: Path):
    sys.path.insert(0, str(project_root / "scripts"))
    import model_catalog
    policy_path = project_root / "config/routing.yaml"
    raw = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    return raw["dispatch"], model_catalog.ModelCatalog.from_dict(raw, policy_path=policy_path)


def test_every_sol_seat_is_openai_fast_sol_at_ruled_effort(project_root):
    dispatch, catalog = _dispatch_and_catalog(project_root)
    tiers = dispatch["tiers"]
    expected_sol = catalog.resolve_slot("openai_fast")
    assert expected_sol == "gpt-6.1-sol"
    sol = {
        name: t
        for name, t in tiers.items()
        if "sol" in catalog.resolve_slot(str(t.get("model", "")))
    }
    assert sol, "no Sol seats found"
    assert HIGH_SEATS <= sol.keys()
    for name, tier in sol.items():
        assert tier["model"] == "openai_fast", name
        assert catalog.resolve_slot(tier["model"]) == expected_sol, name
        expected = "high" if name in HIGH_SEATS else "medium"
        assert tier.get("reasoning_effort") == expected, name


def test_cross_lab_review_is_headed_by_sol_medium(project_root):
    dispatch, catalog = _dispatch_and_catalog(project_root)
    head = dispatch["tiers"][dispatch["roles"]["cross-lab-review"]]
    assert (head["model"], head["reasoning_effort"]) == ("openai_fast", "medium")
    assert catalog.resolve_slot(head["model"]) == "gpt-6.1-sol"
    assert "gpt-5.6-sol" not in dispatch.get("model_aliases", {}).values()
    assert "gpt-6.2-sol" not in dispatch.get("model_aliases", {}).values()


def test_no_rule6_role_is_headed_by_sol_medium(project_root):
    dispatch, catalog = _dispatch_and_catalog(project_root)
    sol_model = catalog.resolve_slot("openai_fast")
    for role in RULE6_BARRED_ROLES:
        head = dispatch["tiers"][dispatch["roles"][role]]
        assert (catalog.resolve_slot(head["model"]), head["reasoning_effort"]) != (sol_model, "medium"), role


def test_planning_has_its_own_sol_seat(project_root):
    dispatch, _ = _dispatch_and_catalog(project_root)
    # Opus 5.5 plans first; the Sol seat stays as the last fallback.
    assert dispatch["roles"]["planning"] == "planning-opus"
    assert "planning-sol" in dispatch["tiers"]["planning-opus"]["fallbacks"]
    seat = dispatch["tiers"]["planning-sol"]
    assert seat["role"] == "planning"
    assert seat.get("fallbacks") == dispatch["tiers"]["routine-sol"].get("fallbacks")


def test_execution_roles_default_to_sol_high_with_sonnet_medium_fallback(project_root):
    """bead mk-mhuo2.1: routine-execution and deep-execution resolve to
    openai_fast (gpt-6.1-sol) at high first, and the ordered fallbacks reach
    a Sonnet 5.6 seat at medium, its highest allowed effort (mk-z0lht.5)."""
    dispatch, catalog = _dispatch_and_catalog(project_root)
    tiers = dispatch["tiers"]
    sol_model = catalog.resolve_slot("openai_fast")
    sonnet_model = catalog.resolve_slot("anthropic_fast")
    for role, head_name in (("routine-execution", "routine-exec-sol"), ("deep-execution", "deep-exec-sol")):
        assert dispatch["roles"][role] == head_name
        head = tiers[head_name]
        assert (head["backend"], catalog.resolve_slot(head["model"]), head["reasoning_effort"], head["service_tier"]) == (
            "codex", sol_model, "high", "standard"), role
        assert head["role"] == role
        # Walk the fallback chain from the head; it must reach Sonnet at medium.
        seen, queue, chain = {head_name}, list(head.get("fallbacks", [])), []
        while queue:
            name = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            chain.append(name)
            queue.extend(tiers[name].get("fallbacks", []))
        sonnet = [n for n in chain if catalog.resolve_slot(tiers[n]["model"]) == sonnet_model]
        assert sonnet, role
        assert tiers[sonnet[0]]["reasoning_effort"] == "medium", role
        assert tiers[sonnet[0]]["backend"] == "claude", role
        # Sonnet is the first fallback behind the Sol head.
        assert chain[0] == sonnet[0], role
