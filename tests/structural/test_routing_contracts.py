"""Semantic contract tests for Clavain model routing (Option A Step 3).

Replaces brittle SHA-256 byte-pinned routing goldens with behavior and policy
invariant tests that run automatically in structural CI:

  1. Zero seats, fallbacks, aliases, or frontier_models resolve to any forbidden
     model, and dispatch.models forbidden entries match config/fleet-policy.yaml.
  2. Review roles (validation, cross-lab-review, plan-review) never select the
     producer model and reach another frontier lab whenever available.
  3. Every effort floor is satisfied or fails closed with an explicit allowlist
     (including verifying claude-opus-5-6 keeps one-shot-author on floored work
     and claude-sonnet-5-6 is never raised above medium).
  4. All role/profile/fallback references exist; model_aliases and legacy
     fallback maps are acyclic; only the declared validation capacity ring loops.
  5. Every referenced model has a complete catalog entry in dispatch.models,
     every capability slot matches its lab, and every tier backend matches.
  6. Reader parity: --tier (tier-fallback-chain.py + no-PyYAML lib-routing.sh)
     and model_catalog.py expand every tier identically (model + min_cli).
  7. Model-literal lint: zero hardcoded gpt-6.* / claude-* literals in active
     scripts/ and config/ outside a narrow, explicit allowlist.
  8. Slot-based role -> tier ordering snapshot (resilient to comments and slot
     upgrades such as gpt-6.3 -> gpt-6.4, while catching reordering or effort drift).
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROUTING_PATH = ROOT / "config" / "routing.yaml"
FLEET_POLICY_PATH = ROOT / "config" / "fleet-policy.yaml"
EXPERIMENTS_PATH = ROOT / "config" / "experiment-profiles.json"

sys.path.insert(0, str(ROOT / "scripts"))
import model_catalog  # noqa: E402


EFFORT_RANKS = ("low", "medium", "high", "xhigh", "persistent")
REVIEW_ROLES = ("validation", "cross-lab-review", "plan-review")

# Explicitly declared unrepresentable seats under effort floors:
# - backend: main has no effort ladder (main-integrator keeps floor-safe main-opus;
#   release-authority fails closed);
# - claude-sonnet-5-6 is capped at [low, medium] and must never be raised to high.
ALLOWED_UNREPRESENTABLE_FLOOR_SEATS = frozenset({
    ("main-integrator", "pilot-opus"),
    ("release-authority", "release-authority-main"),
    ("release-authority", "release-authority-sol"),
    ("coordination", "coordination-sonnet"),
    ("coordinator-seat", "coordinator-seat-sonnet"),
    ("cross-lab-review", "validation-sonnet"),
    ("deep-execution", "deep-sonnet"),
    ("escalation", "routine-sonnet"),
    ("frontier-planning", "routine-sonnet"),
    ("lane", "main-sonnet"),
    ("main-session", "main-sonnet"),
    ("planning", "routine-sonnet"),
    ("release-preparation", "release-sonnet"),
    ("scout", "scout-sonnet"),
    ("validation", "validation-sonnet"),
})

# Bidirectional capacity ring: default enters at validation-opus, ci-campaign-pilot
# enters at validation-sol, and crosslab-opus falls through to validation-kimi.
VALIDATION_CAPACITY_RING = frozenset({
    "validation-opus",
    "validation-sonnet",
    "validation-sol",
    "validation-kimi",
})

SLOT_EXPECTED_LAB = {
    "openai_frontier": "openai",
    "openai_fast": "openai",
    "anthropic_frontier": "anthropic",
    "anthropic_fast": "anthropic",
    "anthropic_oneshot": "anthropic",
}

# Slot-based role -> ordered (tier, backend, raw_model_slot, reasoning_effort) snapshot.
# Editing comments or retargeting a slot (e.g., openai_frontier 6.3 -> 6.4) keeps this
# snapshot green; changing tier order, backend, slot assignment, or effort breaks it.
EXPECTED_ROLE_SLOT_CHAINS = {
    "coordination": [
        ("coordination-sonnet", "claude", "anthropic_fast", "medium"),
        ("coordination-sol", "codex", "openai_fast", "medium"),
    ],
    "coordinator-seat": [
        ("coordinator-seat-sonnet", "claude", "anthropic_fast", "medium"),
        ("main-session-astra", "codex", "openai_frontier", "medium"),
    ],
    "cross-lab-review": [
        ("crosslab-astra", "codex", "openai_frontier", "high"),
        ("crosslab-sol", "codex", "openai_fast", "medium"),
        ("crosslab-opus", "claude", "anthropic_frontier", "high"),
        ("validation-kimi", "kimi", "kimi-code/k3", "high"),
        ("validation-sol", "codex", "openai_fast", "medium"),
        ("validation-opus", "claude", "anthropic_frontier", "high"),
        ("validation-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "deep-execution": [
        ("deep-exec-sol", "codex", "openai_fast", "high"),
        ("deep-sonnet", "claude", "anthropic_fast", "medium"),
        ("deep-astra", "codex", "openai_frontier", "high"),
        ("deep-sol", "codex", "openai_fast", "high"),
        ("deep-opus", "claude", "anthropic_frontier", "high"),
    ],
    "escalation": [
        ("planning-opus", "claude", "anthropic_frontier", "high"),
        ("planning-astra", "codex", "openai_frontier", "medium"),
        ("planning-sol", "codex", "openai_fast", "high"),
        ("routine-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "frontier-planning": [
        ("planning-opus", "claude", "anthropic_frontier", "high"),
        ("planning-astra", "codex", "openai_frontier", "medium"),
        ("planning-sol", "codex", "openai_fast", "high"),
        ("routine-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "lane": [
        ("lane-status-quo", "claude", "anthropic_frontier", "medium"),
        ("main-sonnet", "claude", "anthropic_fast", "medium"),
        ("main-session-astra", "codex", "openai_frontier", "medium"),
    ],
    "main-integrator": [
        ("main-astra", "codex", "openai_frontier", "xhigh"),
        ("main-sol", "codex", "openai_fast", "high"),
        ("pilot-opus", "main", "anthropic_frontier", "high"),
        ("main-opus", "claude", "anthropic_frontier", "high"),
    ],
    "main-session": [
        ("main-sonnet", "claude", "anthropic_fast", "medium"),
        ("main-session-astra", "codex", "openai_frontier", "medium"),
    ],
    "one-shot-author": [
        ("one-shot-opus", "claude", "anthropic_frontier", "high"),
        ("one-shot-astra", "codex", "openai_frontier", "high"),
    ],
    "plan-review": [
        ("review-opus", "claude", "anthropic_frontier", "high"),
        ("review-astra", "codex", "openai_frontier", "high"),
    ],
    "planning": [
        ("planning-opus", "claude", "anthropic_frontier", "high"),
        ("planning-astra", "codex", "openai_frontier", "medium"),
        ("planning-sol", "codex", "openai_fast", "high"),
        ("routine-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "release-authority": [
        ("release-authority-main", "main", "openai_frontier", "xhigh"),
        ("release-authority-sol", "main", "openai_fast", "high"),
    ],
    "release-preparation": [
        ("release-sol", "codex", "openai_fast", "medium"),
        ("release-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "routine-execution": [
        ("routine-exec-sol", "codex", "openai_fast", "high"),
        ("routine-exec-opus", "claude", "anthropic_frontier", "low"),
    ],
    "scout": [
        ("scout-sol", "codex", "openai_fast", "medium"),
        ("scout-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "validation": [
        ("validation-opus", "claude", "anthropic_frontier", "high"),
        ("validation-sonnet", "claude", "anthropic_fast", "medium"),
        ("validation-sol", "codex", "openai_fast", "medium"),
        ("validation-kimi", "kimi", "kimi-code/k3", "high"),
    ],
}

# Narrow, explicit allowlist for active files under scripts/, config/, and hooks/
# permitted to contain literal model IDs (gpt-6.* or claude-{opus,sonnet,haiku,fable}-*).
MODEL_LITERAL_ALLOWLIST = frozenset({
    "config/routing.yaml",                # Single authoritative model catalog
    "config/fleet-policy.yaml",           # Ratified governance policy
    "config/quota/pick-v1.json",          # Byte-identical Intercore golden contract fixture (SHA-256 pinned in quota_picker.py); not an independent model routing table
    "config/roster-families.yaml",        # Historical model-to-family attribution map
    "config/roster-slugs.yaml",           # Benchmark snapshot row & waiver registry
    "scripts/clavain_review_gate.py",     # Human-owned Hard Invariant #7 enforcer
    "scripts/lib-fleet.sh",               # Legacy 4.x interstat DB query mapping
    "scripts/routing-check.py",           # Legacy retired-model denylist defaults
    "scripts/eval-skill-routing.py",      # Single T3 haiku alias (no dispatch tier)
})

# Line-scoped exceptions for permanent per-model safety rulings (never whole-file).
# Any other model literal in these files is still flagged as a contract violation.
MODEL_LITERAL_SCOPED_ALLOWLIST = {
    "scripts/dispatch.sh": ({"claude-sonnet-5-5", "claude-sonnet-5-6"}, "mk-hpwq"),
    "scripts/model_catalog.py": ({"claude-sonnet-5-5", "claude-sonnet-5-6"}, "mk-hpwq"),
}

MODEL_LITERAL_RE = re.compile(
    r"\b(?:gpt-6\.[0-9][A-Za-z0-9_.-]*|gpt-6-[A-Za-z0-9_.-]+|claude-(?:opus|sonnet|haiku|fable)-[0-9][A-Za-z0-9_.-]*)\b"
)


@pytest.fixture(scope="module")
def routing_cfg() -> dict:
    return yaml.safe_load(ROUTING_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def catalog(routing_cfg: dict) -> model_catalog.ModelCatalog:
    return model_catalog.ModelCatalog.from_dict(routing_cfg, policy_path=ROUTING_PATH)


@pytest.fixture(scope="module")
def fleet_policy() -> dict:
    return yaml.safe_load(FLEET_POLICY_PATH.read_text(encoding="utf-8"))


def _expand_tier_chain_dfs(tiers: dict, head: str) -> list[str]:
    """Depth-first preorder expansion matching intercore internal/routing/resolve.go."""
    seen: set[str] = set()
    order: list[str] = []

    def visit(ref: str) -> None:
        if ref in seen:
            return
        seen.add(ref)
        order.append(ref)
        for fb in (tiers[ref].get("fallbacks") or []):
            visit(fb)

    visit(head)
    return order


def _apply_catalog_floor(
    catalog: model_catalog.ModelCatalog,
    backend: str,
    model: str,
    configured_effort: str,
    floor: str,
) -> tuple[str | None, str | None]:
    """Mirror intercore's applyEffortFloor using dispatch.models ladders."""
    if backend == "main":
        return None, "unsupported_adapter"
    ladder = list(catalog.efforts(model))
    if not ladder or configured_effort not in ladder:
        return None, "unsupported_adapter"
    if floor not in EFFORT_RANKS:
        return None, "unsupported_adapter"
    threshold = EFFORT_RANKS.index(floor)
    target_idx = None
    for idx, eff in enumerate(ladder):
        if eff in EFFORT_RANKS and EFFORT_RANKS.index(eff) >= threshold:
            target_idx = idx
            break
    if target_idx is None:
        return None, "unsupported_adapter"
    current_idx = ladder.index(configured_effort)
    return ladder[max(current_idx, target_idx)], None


# ---------------------------------------------------------------------------
# Invariant 1: Zero forbidden models & parity with config/fleet-policy.yaml
# ---------------------------------------------------------------------------


def test_invariant_1_no_forbidden_models_and_fleet_policy_parity(routing_cfg, catalog, fleet_policy):
    fleet_exec_forbidden = set(
        fleet_policy["execution_routing"]["forbidden_models_primary_and_fallback"]
    )
    fleet_private_forbidden = set(
        fleet_policy["private_builds"]["forbidden_primary_models"]
    )
    assert fleet_exec_forbidden == fleet_private_forbidden
    assert set(catalog.forbidden_models()) == fleet_exec_forbidden, (
        "dispatch.models forbidden entries must match config/fleet-policy.yaml"
    )
    forbidden = catalog.forbidden_models()
    assert forbidden, "expected non-empty forbidden model set"

    dispatch = routing_cfg["dispatch"]
    for alias, target in (dispatch.get("model_aliases") or {}).items():
        resolved = catalog.resolve_slot(target)
        assert resolved not in forbidden, f"alias {alias!r} resolves to forbidden model {resolved!r}"

    for tier_name, tier in dispatch["tiers"].items():
        resolved = catalog.resolve_slot(tier["model"])
        assert resolved not in forbidden, f"tier {tier_name!r} resolves to forbidden model {resolved!r}"

    for fm in routing_cfg["reasoning"]["frontier_models"]:
        resolved = catalog.resolve_slot(fm)
        assert resolved not in forbidden, f"frontier_models entry {fm!r} resolves to forbidden model {resolved!r}"

    experiments = json.loads(EXPERIMENTS_PATH.read_text(encoding="utf-8"))
    for exp_name, entry in experiments.items():
        for field_val in (entry["assert"]["model"], entry["producer_model"]):
            resolved = catalog.resolve_slot(field_val)
            assert resolved not in forbidden, (
                f"experiment {exp_name!r} references forbidden model {field_val!r} -> {resolved!r}"
            )


# ---------------------------------------------------------------------------
# Invariant 2: Review roles never self-review and reach another lab
# ---------------------------------------------------------------------------


def test_invariant_2_review_independence_and_cross_lab_reachability(routing_cfg, catalog):
    dispatch = routing_cfg["dispatch"]
    tiers = dispatch["tiers"]
    roles = dispatch["roles"]
    cross_lab_first = set(dispatch.get("cross_lab_first") or [])
    frontier_models = {catalog.resolve_slot(m) for m in routing_cfg["reasoning"]["frontier_models"]}
    frontier_labs = {catalog.model_lab(m) for m in frontier_models}

    assert set(REVIEW_ROLES) <= cross_lab_first

    active_producers = sorted(
        m for m, info in catalog.active_models().items()
        if info["lab"] in ("openai", "anthropic", "google")
    )

    for role in REVIEW_ROLES:
        chain_refs = _expand_tier_chain_dfs(tiers, roles[role])
        chain_models = [catalog.resolve_slot(tiers[ref]["model"]) for ref in chain_refs]
        chain_labs = {catalog.model_lab(m) for m in chain_models}
        assert len(chain_labs) >= 2, f"review role {role!r} must span >=2 labs, got {chain_labs}"

        for producer in active_producers:
            producer_lab = catalog.model_lab(producer)
            eligible = [
                (ref, catalog.resolve_slot(tiers[ref]["model"]))
                for ref in chain_refs
                if catalog.resolve_slot(tiers[ref]["model"]) != producer
                and not (producer_lab == "google" and catalog.model_lab(tiers[ref]["model"]) == "google")
            ]
            assert eligible, f"review role {role!r} has no non-self reviewer for producer {producer!r}"
            assert all(m != producer for _, m in eligible)

            # Simulate cross_lab_first stable reorder: other frontier lab ahead of same lab.
            other_frontier = [
                c for c in eligible
                if catalog.model_lab(c[1]) != producer_lab and catalog.model_lab(c[1]) in frontier_labs
            ]
            rest = [c for c in eligible if c not in other_frontier]
            reordered = other_frontier + rest
            if other_frontier:
                assert catalog.model_lab(reordered[0][1]) != producer_lab, (
                    f"review role {role!r} failed to pick another lab first for {producer!r}"
                )


# ---------------------------------------------------------------------------
# Invariant 3: Effort floors satisfied or fail closed with explicit allowlist
# ---------------------------------------------------------------------------


def test_invariant_3_effort_floors_and_fable_oneshot_retention(routing_cfg, catalog):
    dispatch = routing_cfg["dispatch"]
    tiers = dispatch["tiers"]
    roles = dispatch["roles"]
    floors = dispatch.get("effort_floors") or {}
    exemptions = dispatch.get("effort_floor_exemptions") or {}
    frontier_reasons = set(routing_cfg["reasoning"]["frontier_reasons"])

    assert "dispatch_models" in catalog.required_capabilities()
    assert set(floors) <= frontier_reasons
    for role_name, exempt_reasons in exemptions.items():
        assert role_name in roles
        assert set(exempt_reasons) <= set(floors)

    observed_unrepresentable: set[tuple[str, str]] = set()
    for role, head in sorted(roles.items()):
        chain_refs = _expand_tier_chain_dfs(tiers, head)
        for reason, floor in sorted(floors.items()):
            if reason in exemptions.get(role, []):
                continue
            surviving = []
            for ref in chain_refs:
                tier = tiers[ref]
                model = catalog.resolve_slot(tier["model"])
                final_effort, err = _apply_catalog_floor(
                    catalog, tier["backend"], model, tier["reasoning_effort"], floor
                )
                if err is not None:
                    observed_unrepresentable.add((role, ref))
                else:
                    assert EFFORT_RANKS.index(final_effort) >= EFFORT_RANKS.index(floor)
                    surviving.append((ref, model, final_effort))
            if role == "release-authority":
                # backend: main fails closed on floored work by design.
                assert surviving == []
            else:
                assert surviving, f"role {role!r} lost all seats under floor {reason}={floor}"

    assert observed_unrepresentable == ALLOWED_UNREPRESENTABLE_FLOOR_SEATS, (
        f"unexpected unrepresentable floored seats: "
        f"extra={sorted(observed_unrepresentable - ALLOWED_UNREPRESENTABLE_FLOOR_SEATS)}, "
        f"missing={sorted(ALLOWED_UNREPRESENTABLE_FLOOR_SEATS - observed_unrepresentable)}"
    )

    # Explicitly verify Opus 5.6 keeps one-shot-author primary seat on every floored reason.
    oneshot_tier = tiers[roles["one-shot-author"]]
    oneshot_model = catalog.resolve_slot(oneshot_tier["model"])
    assert oneshot_model == "claude-opus-5-6"
    assert "high" in catalog.efforts(oneshot_model)
    for reason, floor in floors.items():
        final_effort, err = _apply_catalog_floor(
            catalog, oneshot_tier["backend"], oneshot_model, oneshot_tier["reasoning_effort"], floor
        )
        assert err is None and final_effort == "high", (
            f"one-shot-author ({oneshot_model}) must satisfy floor {reason}={floor}"
        )


def test_claude_56_and_codex_review_settings_contract(routing_cfg, catalog):
    """Pin the 5.6 model/effort table: Opus 5.6 high for reviews/planning/hard
    decisions, Opus 5.6 high -> Astra for one-shots (Fable only by name),
    Opus 5.6 low only in routine coding seats, Sonnet 5.6 medium at most,
    Codex default review seats on Astra high, and 5.5 models still selectable."""
    tiers = routing_cfg["dispatch"]["tiers"]
    roles = routing_cfg["dispatch"]["roles"]

    # 1. Claude reviews, planning, hard decisions -> Opus 5.6 at high.
    for tier_name in ("planning-opus", "review-opus", "validation-opus", "crosslab-opus", "deep-opus", "main-opus"):
        t = tiers[tier_name]
        assert (catalog.resolve_slot(t["model"]), t["reasoning_effort"]) == ("claude-opus-5-6", "high"), tier_name

    # 2. One-shot author -> Opus 5.6 high first, then Astra high; Fable unreachable by roles.
    assert _expand_tier_chain_dfs(tiers, roles["one-shot-author"]) == ["one-shot-opus", "one-shot-astra"]
    assert (catalog.resolve_slot(tiers["one-shot-opus"]["model"]), tiers["one-shot-opus"]["reasoning_effort"]) == ("claude-opus-5-6", "high")
    assert (catalog.resolve_slot(tiers["one-shot-astra"]["model"]), tiers["one-shot-astra"]["reasoning_effort"]) == ("gpt-6.3-astra", "high")
    assert all("one-shot-fable" not in _expand_tier_chain_dfs(tiers, head) for head in roles.values())
    assert catalog.resolve_slot(tiers["one-shot-fable"]["model"]) == "claude-fable-5-2"

    # 3. Routine coding on Claude -> Opus 5.6 at low; Opus at low ONLY in routine coding seats.
    assert (catalog.resolve_slot(tiers["routine-exec-opus"]["model"]), tiers["routine-exec-opus"]["reasoning_effort"]) == ("claude-opus-5-6", "low")
    for name, t in tiers.items():
        if catalog.resolve_slot(t["model"]).startswith("claude-opus") and t["reasoning_effort"] == "low":
            assert t.get("role") == "routine-execution", f"Opus at low outside routine coding: {name}"

    # 4. Sonnet 5.6 never above medium (catalog + every tier).
    assert set(catalog.efforts("claude-sonnet-5-6")) <= {"low", "medium"}
    for name, t in tiers.items():
        if catalog.resolve_slot(t["model"]) == "claude-sonnet-5-6":
            assert t["reasoning_effort"] in ("low", "medium"), f"Sonnet 5.6 above medium: {name}"

    # 5. Default review seats on Codex -> GPT-6.3 Astra at high.
    for tier_name in ("crosslab-astra", "review-astra"):
        t = tiers[tier_name]
        assert (catalog.resolve_slot(t["model"]), t["reasoning_effort"]) == ("gpt-6.3-astra", "high"), tier_name
    assert roles["cross-lab-review"] == "crosslab-astra"

    # 6. Opus 5.5 and Sonnet 5.5 remain active (selectable by name).
    for legacy in ("claude-opus-5-5", "claude-sonnet-5-5"):
        info = catalog.model_info(legacy)
        assert info is not None and info["status"] == "active", legacy


# ---------------------------------------------------------------------------
# Invariant 4: References exist; aliases/fallbacks acyclic (except validation ring)
# ---------------------------------------------------------------------------


def test_invariant_4_references_exist_and_fallback_graph_valid(routing_cfg, catalog):
    dispatch = routing_cfg["dispatch"]
    tiers = dispatch["tiers"]
    roles = dispatch["roles"]

    # Every alias resolves without cycles.
    for alias in (dispatch.get("model_aliases") or {}):
        resolved = catalog.resolve_slot(alias)
        assert resolved and resolved not in (dispatch.get("model_aliases") or {})

    # Every role and reasoning profile role references an existing tier.
    for role, ref in roles.items():
        assert ref in tiers, f"dispatch.roles.{role} references unknown tier {ref!r}"
    for profile_name, profile in (routing_cfg["reasoning"].get("profiles") or {}).items():
        for role, ref in (profile.get("roles") or {}).items():
            assert role in roles, f"profile {profile_name!r} references unknown role {role!r}"
            assert ref in tiers, f"profile {profile_name!r}.{role} references unknown tier {ref!r}"

    # Legacy dispatch.fallback map references existing tiers and is acyclic.
    legacy = dispatch.get("fallback") or {}
    for src, dst in legacy.items():
        assert dst in tiers, f"dispatch.fallback.{src} references unknown tier {dst!r}"
        seen = {src}
        cur = dst
        while cur in legacy:
            assert cur not in seen, f"cycle in dispatch.fallback at {cur!r}"
            seen.add(cur)
            cur = legacy[cur]

    # Every tier fallback exists, has no self-loops, and cycles exist only inside
    # the declared bidirectional validation capacity ring.
    for name, tier in tiers.items():
        for fb in (tier.get("fallbacks") or []):
            assert fb in tiers, f"tier {name!r} fallback references unknown tier {fb!r}"
            assert fb != name, f"tier {name!r} lists itself as a fallback"

    # Tarjan-free simple cycle check: no node outside VALIDATION_CAPACITY_RING may lie on a cycle.
    for start in sorted(tiers):
        if start in VALIDATION_CAPACITY_RING:
            continue
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in (tiers[node].get("fallbacks") or []):
                assert nxt != start, f"unexpected cycle outside validation ring: {' -> '.join(path + [nxt])}"
                if nxt not in path:
                    stack.append((nxt, path + [nxt]))


# ---------------------------------------------------------------------------
# Invariant 5: Complete catalog entries & slot-to-lab match
# ---------------------------------------------------------------------------


def test_invariant_5_complete_catalog_and_slot_lab_alignment(routing_cfg, catalog):
    dispatch = routing_cfg["dispatch"]
    tiers = dispatch["tiers"]

    # Every declared capability slot exists and resolves to an active model of the matching lab.
    for slot, expected_lab in SLOT_EXPECTED_LAB.items():
        assert slot in (dispatch.get("model_aliases") or {}), f"missing slot {slot!r}"
        model = catalog.resolve_slot(slot)
        info = catalog.model_info(model)
        assert info is not None, f"slot {slot!r} -> {model!r} missing from dispatch.models"
        assert info["status"] == "active", f"slot {slot!r} -> {model!r} is not active"
        assert info["lab"] == expected_lab, (
            f"slot {slot!r} lab mismatch: got {info['lab']!r}, expected {expected_lab!r}"
        )

    # Every tier model has a complete active catalog entry and matching backend.
    for tier_name, tier in tiers.items():
        model = catalog.resolve_slot(tier["model"])
        info = catalog.model_info(model)
        assert info is not None, f"tier {tier_name!r} model {model!r} missing from dispatch.models"
        assert info["status"] == "active"
        assert info["lab"], f"dispatch.models.{model} missing lab"
        assert info["backend"], f"dispatch.models.{model} missing backend"
        assert info["efforts"], f"dispatch.models.{model} used by tier {tier_name!r} must declare efforts"
        if tier["backend"] != "main":
            assert tier["backend"] == info["backend"], (
                f"tier {tier_name!r} backend {tier['backend']!r} != catalog {info['backend']!r}"
            )
            assert tier["reasoning_effort"] in info["efforts"], (
                f"tier {tier_name!r} effort {tier['reasoning_effort']!r} not in {info['efforts']}"
            )

    # Every frontier_model has an active catalog entry.
    for fm in routing_cfg["reasoning"]["frontier_models"]:
        info = catalog.model_info(fm)
        assert info is not None and info["status"] == "active", f"frontier model {fm!r} not active in catalog"

    # Active Python consumers agree with the catalog (readiness, review runner).
    spec = importlib.util.spec_from_file_location("readiness", ROOT / "scripts/readiness.py")
    readiness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(readiness)
    assert readiness.MODELS["codex"] == catalog.resolve_slot("openai_frontier")
    assert readiness.MODELS["claude"] == catalog.resolve_slot("anthropic_frontier")


def test_invariant_5b_active_codex_frontier_models_declare_min_cli(routing_cfg, catalog):
    """Every active Codex frontier model must declare a semver min_cli, and
    backend: main tiers targeting it must preserve that explicit Codex minimum."""
    semver_re = re.compile(r"^\d+\.\d+\.\d+$")
    frontier_resolved = {catalog.resolve_slot(m) for m in routing_cfg["reasoning"]["frontier_models"]}
    codex_frontier = [
        (mid, info)
        for mid, info in catalog.active_models().items()
        if info["backend"] == "codex" and mid in frontier_resolved
    ]
    assert codex_frontier, "expected at least one active Codex frontier model"
    for mid, info in codex_frontier:
        assert info["min_cli"] and semver_re.match(info["min_cli"]), (
            f"active Codex frontier model {mid!r} must declare semver min_cli, got {info['min_cli']!r}"
        )

    # release-authority-main uses backend: main (which does not inherit codex's
    # catalog min_cli), so it must pin minimum_codex_version explicitly.
    ra_tier = routing_cfg["dispatch"]["tiers"]["release-authority-main"]
    ra_model = catalog.resolve_slot(ra_tier["model"])
    expected_min = catalog.min_cli(ra_model)
    assert expected_min, f"expected min_cli for {ra_model!r}"
    assert str(ra_tier.get("minimum_codex_version") or "") == expected_min, (
        f"release-authority-main must pin minimum_codex_version={expected_min!r}, "
        f"got {ra_tier.get('minimum_codex_version')!r}"
    )


# ---------------------------------------------------------------------------
# Invariant 6: Reader parity (--tier Python + no-PyYAML Bash + stdlib catalog)
# ---------------------------------------------------------------------------


def test_invariant_6_reader_parity_across_tier_lib_and_catalog(routing_cfg, catalog):
    tiers = routing_cfg["dispatch"]["tiers"]
    experiments = json.loads(EXPERIMENTS_PATH.read_text(encoding="utf-8"))
    exp_by_tier = {entry["tier"]: name for name, entry in experiments.items()}

    # 1. Stdlib fallback parser in model_catalog.py matches PyYAML exactly.
    stdlib_cat = model_catalog.ModelCatalog.from_dict(
        model_catalog._parse_dispatch_stdlib(ROUTING_PATH.read_text(encoding="utf-8")),
        policy_path=ROUTING_PATH,
    )
    assert stdlib_cat.required_capabilities() == catalog.required_capabilities()
    assert stdlib_cat.model_aliases() == catalog.model_aliases()
    assert stdlib_cat.all_models() == catalog.all_models()

    # 2. scripts/tier-fallback-chain.py expands every tier to concrete model + inherited min_cli.
    for tier_name, tier in sorted(tiers.items()):
        cmd = [
            sys.executable,
            str(ROOT / "scripts/tier-fallback-chain.py"),
            "--policy",
            str(ROUTING_PATH),
            "--tier",
            tier_name,
        ]
        if tier_name in exp_by_tier:
            cmd.extend(["--experiment-profile", exp_by_tier[tier_name]])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, f"{tier_name}: {proc.stderr}"
        chain = json.loads(proc.stdout)
        assert chain and chain[0]["tier"] == tier_name
        expected_model = catalog.resolve_slot(tier["model"])
        info = catalog.model_info(expected_model)
        expected_min_cli = tier.get("minimum_codex_version")
        if not expected_min_cli and info and info["backend"] == tier.get("backend"):
            expected_min_cli = info["min_cli"]
        assert chain[0]["model"] == expected_model, f"tier {tier_name}: {chain[0]['model']} != {expected_model}"
        assert chain[0]["minimum_codex_version"] == expected_min_cli, (
            f"tier {tier_name}: min_cli {chain[0]['minimum_codex_version']!r} != {expected_min_cli!r}"
        )

    # 3. scripts/lib-routing.sh (no-PyYAML bash parser) resolves every tier to the exact same model.
    bash_script = (
        'set -euo pipefail\n'
        'export CLAVAIN_ROUTING_CONFIG="$1"\n'
        'source "$2"\n'
        'shift 2\n'
        'for t in "$@"; do\n'
        '  printf "%s\\t%s\\n" "$t" "$(routing_resolve_dispatch_tier "$t")"\n'
        'done\n'
    )
    proc = subprocess.run(
        ["bash", "-c", bash_script, "_", str(ROUTING_PATH), str(ROOT / "scripts/lib-routing.sh"), *sorted(tiers)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    bash_map = dict(line.split("\t", 1) for line in proc.stdout.splitlines() if line)
    for tier_name, tier in sorted(tiers.items()):
        expected_model = catalog.resolve_slot(tier["model"])
        assert bash_map.get(tier_name) == expected_model, (
            f"lib-routing.sh mismatch for {tier_name}: {bash_map.get(tier_name)!r} != {expected_model!r}"
        )


def test_invariant_6_dispatch_ic_capability_handshake(tmp_path):
    """dispatch.sh fails closed when ic lacks dispatch_models and proceeds when advertised."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    ctx = tmp_path / "ctx.json"
    ctx.write_text('{"reasons":[],"rationale":"capability handshake test"}\n')
    out = tmp_path / "out.md"

    def run_with_fake_ic(ic_body: str):
        bins = tmp_path / "bin"
        bins.mkdir(exist_ok=True)
        ic_bin = bins / "ic"
        ic_bin.write_text("#!/usr/bin/env bash\n" + ic_body)
        ic_bin.chmod(0o755)
        env = {
            "PATH": f"{bins}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "CLAVAIN_ROUTING_POLICY": str(ROUTING_PATH),
            "CLAVAIN_DECISION_CONTEXT": str(ctx),
            "CLAVAIN_POOL_HEADROOM": "0",
            "CLAVAIN_CONTEXT_GATEWAY_MODE": "off",
        }
        return subprocess.run(
            [
                "bash",
                str(ROOT / "scripts/dispatch.sh"),
                "--role",
                "scout",
                "--dry-run",
                "-C",
                str(repo),
                "-o",
                str(out),
                "hello",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    # Stale ic: unknown subcommand for `route capabilities` -> fail closed before route dispatch.
    stale = run_with_fake_ic(
        'if [[ "$*" == *"route capabilities"* ]]; then echo "unknown subcommand" >&2; exit 3; fi\n'
        'echo "REACHED_ROUTE_DISPATCH" >&2; exit 99\n'
    )
    assert stale.returncode != 0
    assert "capabilities" in stale.stderr.lower()
    assert "REACHED_ROUTE_DISPATCH" not in stale.stderr

    # Partial ic: missing dispatch_models -> fail closed.
    partial = run_with_fake_ic(
        'if [[ "$*" == *"route capabilities"* ]]; then echo \'{"capabilities":["other_cap"]}\'; exit 0; fi\n'
        'echo "REACHED_ROUTE_DISPATCH" >&2; exit 99\n'
    )
    assert partial.returncode != 0
    assert "dispatch_models" in partial.stderr
    assert "role_effort_minimums" in partial.stderr
    assert "REACHED_ROUTE_DISPATCH" not in partial.stderr

    # Capable ic: advertises dispatch_models -> passes handshake and reaches route dispatch.
    capable = run_with_fake_ic(
        'if [[ "$*" == *"route capabilities"* ]]; then echo \'{"capabilities":["dispatch_models","role_effort_minimums"]}\'; exit 0; fi\n'
        'echo "REACHED_ROUTE_DISPATCH" >&2; exit 99\n'
    )
    assert capable.returncode != 0
    assert "REACHED_ROUTE_DISPATCH" in capable.stderr


# ---------------------------------------------------------------------------
# Invariant 7: Model-literal lint across active scripts/ and config/
# ---------------------------------------------------------------------------


def test_invariant_7_no_hardcoded_model_literals_outside_allowlist():
    for rel in MODEL_LITERAL_ALLOWLIST:
        assert (ROOT / rel).exists(), f"stale entry in MODEL_LITERAL_ALLOWLIST: {rel}"
    for rel in MODEL_LITERAL_SCOPED_ALLOWLIST:
        assert (ROOT / rel).exists(), f"stale entry in MODEL_LITERAL_SCOPED_ALLOWLIST: {rel}"

    violations: list[str] = []
    scan_roots = (ROOT / "scripts", ROOT / "config", ROOT / "hooks")
    for base in scan_roots:
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in MODEL_LITERAL_ALLOWLIST:
                continue
            # Exclude tests and non-code markdown docs under scripts/.
            parts = path.relative_to(ROOT).parts
            if "tests" in parts or path.name.startswith("test_") or path.name == "test_support.py":
                continue
            if path.suffix in {".md", ".txt", ".png", ".jpg", ".svg", ".pyc", ".db"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            scoped = MODEL_LITERAL_SCOPED_ALLOWLIST.get(rel)
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.lstrip()
                if stripped.startswith("#"):
                    continue
                # Strip inline shell/python comments conservatively for non-JSON files.
                code_part = line
                if path.suffix in {".py", ".sh", ".yaml", ".yml"} and " #" in line:
                    code_part = line.split(" #", 1)[0]
                matches = MODEL_LITERAL_RE.findall(code_part)
                if not matches:
                    continue
                if scoped is not None:
                    allowed_lit, required_tag = scoped
                    if required_tag in line and set(matches) <= allowed_lit:
                        continue
                violations.append(f"{rel}:{lineno}: {matches!r} -> {line.strip()}")

    assert not violations, (
        "Hardcoded model literal(s) found outside MODEL_LITERAL_ALLOWLIST:\n"
        + "\n".join(violations)
    )


# ---------------------------------------------------------------------------
# Invariant 9: mk-hpwq Sonnet 5.5 max-effort cap survives slot migration
# ---------------------------------------------------------------------------


def test_sonnet_55_effort_cap_persists_when_slot_moves_or_legacy_policy(tmp_path):
    """mk-hpwq must refuse claude-sonnet-5-5 at effort=max even if anthropic_fast
    moves to a newer model or a pre-catalog policy without slots is supplied."""
    # Case 1: anthropic_fast and sonnet moved to a hypothetical claude-sonnet-6.
    moved_cfg = yaml.safe_load(ROUTING_PATH.read_text(encoding="utf-8"))
    moved_cfg["dispatch"]["models"]["claude-sonnet-6"] = {
        "lab": "anthropic",
        "backend": "claude",
        "efforts": ["medium", "high"],
        "status": "active",
    }
    moved_cfg["dispatch"]["model_aliases"]["anthropic_fast"] = "claude-sonnet-6"
    moved_cfg["dispatch"]["model_aliases"]["sonnet"] = "claude-sonnet-6"
    moved_policy = tmp_path / "moved-sonnet.yaml"
    moved_policy.write_text(yaml.safe_dump(moved_cfg, sort_keys=False), encoding="utf-8")

    # Case 2: pre-catalog legacy policy without dispatch.models or anthropic_fast.
    legacy_policy = tmp_path / "legacy-routing.yaml"
    legacy_policy.write_text("dispatch:\n  tiers:\n    fast:\n      model: gpt-6.1-sol\n", encoding="utf-8")

    # Direct Python helper checks (used by scripts/bb-seat.py).
    for policy in (moved_policy, legacy_policy):
        assert model_catalog.is_effort_capped("claude-sonnet-5-5", "max", policy_path=policy) is True
        assert model_catalog.is_effort_capped("anthropic/claude-sonnet-5-5[1m]", "max", policy_path=policy) is True
        assert model_catalog.is_effort_capped("claude-sonnet-5-5", "xhigh", policy_path=policy) is False
        assert model_catalog.is_effort_capped("claude-sonnet-5-6", "max", policy_path=policy) is True
        assert model_catalog.is_effort_capped("claude-opus-5-5", "max", policy_path=policy) is False
    assert model_catalog.is_effort_capped("claude-sonnet-6", "max", policy_path=moved_policy) is False
    assert model_catalog.is_effort_capped("sonnet", "max", policy_path=legacy_policy) is True

    # dispatch.sh checks with both moved-slot and legacy policies.
    for policy in (moved_policy, legacy_policy):
        env = dict(os.environ, CLAVAIN_ROUTING_POLICY=str(policy), CLAVAIN_CONTEXT_GATEWAY_MODE="off")
        for model in ("claude-sonnet-5-5", "anthropic/claude-sonnet-5-5[1m]"):
            proc = subprocess.run(
                ["bash", str(ROOT / "scripts/dispatch.sh"), "--dry-run", "--to", "claude",
                 "--model", model, "--reasoning-effort", "max", "hello"],
                env=env, capture_output=True, text=True, timeout=20,
            )
            assert proc.returncode != 0, f"{policy.name} accepted {model} at max"
            assert "capped at xhigh" in proc.stderr, proc.stderr


# ---------------------------------------------------------------------------
# Invariant 10: No-PyYAML --tier and Bash fallback refuse forbidden models
# ---------------------------------------------------------------------------


def test_no_pyyaml_tier_and_bash_fallback_refuse_forbidden_models(tmp_path):
    """Without PyYAML, dispatch.sh --tier and lib-routing.sh must still parse
    dispatch.models status: forbidden and fail closed on forbidden targets."""
    bad_cfg = yaml.safe_load(ROUTING_PATH.read_text(encoding="utf-8"))
    bad_cfg["dispatch"]["model_aliases"]["openai_fast"] = "gpt-6.2-sol"
    bad_cfg["subagents"]["defaults"]["model"] = "gpt-6.2-sol"
    bad_policy = tmp_path / "bad-forbidden.yaml"
    bad_policy.write_text(yaml.safe_dump(bad_cfg, sort_keys=False), encoding="utf-8")

    # 1. Direct lib-routing.sh bash fallback refuses both --tier and subagent resolution.
    bash_tier = subprocess.run(
        ["bash", "-c", 'export CLAVAIN_ROUTING_CONFIG="$1"; source "$2"; routing_resolve_dispatch_tier fast',
         "_", str(bad_policy), str(ROOT / "scripts/lib-routing.sh")],
        capture_output=True, text=True, timeout=15,
    )
    assert bash_tier.returncode != 0
    assert bash_tier.stdout.strip() == ""
    assert "forbidden" in bash_tier.stderr.lower()

    bash_subagent = subprocess.run(
        ["bash", "-c", 'export CLAVAIN_ROUTING_CONFIG="$1"; source "$2"; routing_resolve_model',
         "_", str(bad_policy), str(ROOT / "scripts/lib-routing.sh")],
        capture_output=True, text=True, timeout=15,
    )
    assert bash_subagent.returncode != 0
    assert bash_subagent.stdout.strip() == ""
    assert "forbidden" in bash_subagent.stderr.lower()

    # 2. dispatch.sh --tier fast --dry-run with python3 shim simulating missing PyYAML (exit 3).
    shim_dir = tmp_path / "bin-noyaml"
    shim_dir.mkdir()
    shim = shim_dir / "python3"
    shim.write_text(
        f"#!/usr/bin/env bash\n"
        f'for a in "$@"; do\n'
        f'  if [[ "$a" == *tier-fallback-chain.py ]]; then\n'
        f'    echo "tier-fallback-chain: pyyaml is required" >&2\n'
        f'    exit 3\n'
        f'  fi\n'
        f'done\n'
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    env = dict(
        os.environ,
        PATH=f"{shim_dir}:{os.environ['PATH']}",
        CLAVAIN_ROUTING_POLICY=str(bad_policy),
        CLAVAIN_CONTEXT_GATEWAY_MODE="off",
    )
    proc = subprocess.run(
        ["bash", str(ROOT / "scripts/dispatch.sh"), "--tier", "fast", "--dry-run",
         "-C", str(repo), "hello"],
        env=env, capture_output=True, text=True, timeout=20,
    )
    assert proc.returncode != 0, f"no-PyYAML --tier accepted forbidden model:\n{proc.stdout}\n{proc.stderr}"
    assert "forbidden" in proc.stderr.lower(), proc.stderr
    assert "gpt-6.2-sol" not in proc.stdout, proc.stdout


@pytest.mark.requires_ic
def test_ic_parity_release_authority_and_capacity_fallback_slot(tmp_path):
    """When ic with dispatch_models is installed, verify release-authority-main
    min_cli parity and capacity-fallback.sh --seat slot resolution."""
    caps = subprocess.run(["ic", "route", "capabilities", "--json"], capture_output=True, text=True, timeout=10)
    if caps.returncode != 0 or "dispatch_models" not in caps.stdout:
        pytest.skip("installed ic lacks dispatch_models capability")

    ctx = tmp_path / "ctx.json"
    ctx.write_text('{"reasons":[],"rationale":"contract parity check"}\n', encoding="utf-8")
    ra = subprocess.run(
        ["ic", "--json", "route", "dispatch", f"--policy={ROUTING_PATH}",
         "--role=release-authority", f"--context-file={ctx}"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    ra_data = json.loads(ra.stdout)
    assert ra_data["profile_ref"] == "release-authority-main"
    assert ra_data["profile"]["minimum_codex_version"] == "0.177.1"

    evidence = tmp_path / "cap.md"
    evidence.write_text("usage_limit_exceeded\n", encoding="utf-8")
    out_ctx = tmp_path / "derived.json"
    cap = subprocess.run(
        ["bash", str(ROOT / "scripts/capacity-fallback.sh"),
         "--seat", "openai_frontier",
         "--context", str(ctx),
         "--evidence", str(evidence),
         "--out", str(out_ctx),
         "--role", "plan-review",
         "--producer-identity", "gpt-6.3-astra"],
        capture_output=True, text=True, timeout=20,
    )
    assert cap.returncode == 0, cap.stderr
    assert '"profile_ref":"review-opus"' in cap.stdout


# ---------------------------------------------------------------------------
# Invariant 8: Slot-based role -> tier ordering snapshot
# ---------------------------------------------------------------------------


def test_invariant_8_role_tier_slot_ordering_snapshot(routing_cfg):
    dispatch = routing_cfg["dispatch"]
    tiers = dispatch["tiers"]
    roles = dispatch["roles"]

    actual = {}
    for role in sorted(roles):
        chain_refs = _expand_tier_chain_dfs(tiers, roles[role])
        actual[role] = [
            (ref, tiers[ref]["backend"], tiers[ref]["model"], tiers[ref]["reasoning_effort"])
            for ref in chain_refs
        ]

    assert actual == EXPECTED_ROLE_SLOT_CHAINS
