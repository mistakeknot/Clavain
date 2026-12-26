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


def test_cross_lab_review_is_headed_by_astra_high(project_root):
    dispatch, catalog = _dispatch_and_catalog(project_root)
    head = dispatch["tiers"][dispatch["roles"]["cross-lab-review"]]
    assert (head["model"], head["reasoning_effort"]) == ("openai_frontier", "high")
    assert catalog.resolve_slot(head["model"]) == "gpt-6.3-astra"
    assert "crosslab-sol" in head.get("fallbacks", [])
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
    # Opus 5.6 plans first; the Sol seat stays as a fallback and ends on routine-sonnet
    # (Sonnet 5.6 medium) so planning never reaches an Opus-low routine seat.
    assert dispatch["roles"]["planning"] == "planning-opus"
    assert "planning-sol" in dispatch["tiers"]["planning-opus"]["fallbacks"]
    seat = dispatch["tiers"]["planning-sol"]
    assert seat["role"] == "planning"
    assert seat.get("fallbacks") == ["routine-sonnet"]


def test_execution_roles_default_to_sol_high_with_claude_fallback(project_root):
    """routine-execution and deep-execution resolve to openai_fast (gpt-6.1-sol)
    at high first; routine-execution falls back to Opus 5.6 at low and
    deep-execution falls back to Sonnet 5.6 at medium (before deep-astra)."""
    dispatch, catalog = _dispatch_and_catalog(project_root)
    tiers = dispatch["tiers"]
    sol_model = catalog.resolve_slot("openai_fast")
    expected_claude = {
        "routine-execution": (catalog.resolve_slot("anthropic_frontier"), "low"),
        "deep-execution": (catalog.resolve_slot("anthropic_fast"), "medium"),
    }
    for role, head_name in (("routine-execution", "routine-exec-sol"), ("deep-execution", "deep-exec-sol")):
        assert dispatch["roles"][role] == head_name
        head = tiers[head_name]
        assert (head["backend"], catalog.resolve_slot(head["model"]), head["reasoning_effort"], head["service_tier"]) == (
            "codex", sol_model, "high", "standard"), role
        assert head["role"] == role
        first_fb = tiers[head["fallbacks"][0]]
        assert first_fb["backend"] == "claude", role
        assert (catalog.resolve_slot(first_fb["model"]), first_fb["reasoning_effort"]) == expected_claude[role], role
