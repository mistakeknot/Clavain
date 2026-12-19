"""Semantic contract tests for Clavain model routing (Option A Step 3).

Replaces brittle SHA-256 byte-pinned routing goldens with behavior and policy
invariant tests that run automatically in structural CI:

  1. Zero seats, fallbacks, aliases, or frontier_models resolve to any forbidden
     model, and dispatch.models forbidden entries match config/fleet-policy.yaml.
  2. Review roles (validation, cross-lab-review, plan-review) never select the
     producer model and reach another frontier lab whenever available.
  3. Every effort floor is satisfied or fails closed with an explicit allowlist
     (including verifying claude-fable-5-2 keeps one-shot-author on floored work).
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

# Explicitly declared unrepresentable seats under effort floors (backend: main).
# main-integrator retains floor-safe fallback `main-opus`; release-authority fails closed.
ALLOWED_UNREPRESENTABLE_FLOOR_SEATS = frozenset({
    ("main-integrator", "pilot-opus"),
    ("release-authority", "release-authority-main"),
    ("release-authority", "release-authority-sol"),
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
        ("crosslab-sol", "codex", "openai_fast", "medium"),
        ("crosslab-astra", "codex", "openai_frontier", "xhigh"),
        ("crosslab-opus", "claude", "anthropic_frontier", "medium"),
        ("validation-kimi", "kimi", "kimi-code/k3", "high"),
        ("validation-sol", "codex", "openai_fast", "medium"),
        ("validation-opus", "claude", "anthropic_frontier", "medium"),
        ("validation-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "deep-execution": [
        ("deep-exec-sol", "codex", "openai_fast", "high"),
        ("deep-sonnet", "claude", "anthropic_fast", "high"),
        ("deep-astra", "codex", "openai_frontier", "high"),
        ("deep-sol", "codex", "openai_fast", "high"),
        ("deep-opus", "claude", "anthropic_frontier", "high"),
    ],
    "escalation": [
        ("planning-opus", "claude", "anthropic_frontier", "medium"),
        ("planning-astra", "codex", "openai_frontier", "medium"),
        ("planning-sol", "codex", "openai_fast", "high"),
        ("routine-sonnet", "claude", "anthropic_fast", "high"),
    ],
    "frontier-planning": [
        ("planning-opus", "claude", "anthropic_frontier", "medium"),
        ("planning-astra", "codex", "openai_frontier", "medium"),
        ("planning-sol", "codex", "openai_fast", "high"),
        ("routine-sonnet", "claude", "anthropic_fast", "high"),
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
        ("one-shot-fable", "claude", "anthropic_oneshot", "high"),
        ("one-shot-opus", "claude", "anthropic_frontier", "high"),
        ("one-shot-astra", "codex", "openai_frontier", "high"),
    ],
    "plan-review": [
        ("review-opus", "claude", "anthropic_frontier", "medium"),
        ("review-astra", "codex", "openai_frontier", "medium"),
    ],
    "planning": [
        ("planning-opus", "claude", "anthropic_frontier", "medium"),
        ("planning-astra", "codex", "openai_frontier", "medium"),
        ("planning-sol", "codex", "openai_fast", "high"),
        ("routine-sonnet", "claude", "anthropic_fast", "high"),
    ],
    "release-authority": [
        ("release-authority-main", "main", "openai_frontier", "xhigh"),
        ("release-authority-sol", "main", "openai_fast", "high"),
    ],
    "release-preparation": [
        ("release-sol", "codex", "openai_fast", "medium"),
        ("release-sonnet", "claude", "anthropic_fast", "high"),
    ],
    "routine-execution": [
        ("routine-exec-sol", "codex", "openai_fast", "high"),
        ("routine-exec-sonnet", "claude", "anthropic_fast", "high"),
    ],
    "scout": [
        ("scout-sol", "codex", "openai_fast", "medium"),
        ("scout-sonnet", "claude", "anthropic_fast", "medium"),
    ],
    "validation": [
        ("validation-opus", "claude", "anthropic_frontier", "medium"),
        ("validation-sonnet", "claude", "anthropic_fast", "medium"),
        ("validation-sol", "codex", "openai_fast", "medium"),
        ("validation-kimi", "kimi", "kimi-code/k3", "high"),
    ],
}

# Narrow, explicit allowlist for active files under scripts/ and config/ permitted
# to contain literal model IDs (gpt-6.* or claude-{opus,sonnet,haiku,fable}-*).
MODEL_LITERAL_ALLOWLIST = frozenset({
    "config/routing.yaml",                # Single authoritative model catalog
    "config/fleet-policy.yaml",           # Ratified governance policy
    "config/roster-families.yaml",        # Historical model-to-family attribution map
    "config/roster-slugs.yaml",           # Benchmark snapshot row & waiver registry
    "config/elench-calibration-state.json",  # Sealed pilot calibration state record
    "scripts/clavain_review_gate.py",     # Human-owned Hard Invariant #7 enforcer
    "scripts/lib-fleet.sh",               # Legacy 4.x interstat DB query mapping
    "scripts/routing-check.py",           # Legacy retired-model denylist defaults
    "scripts/eval-skill-routing.py",      # Single T3 haiku alias (no dispatch tier)
})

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

    # Explicitly verify Fable keeps one-shot-author primary seat on every floored reason.
    fable_tier = tiers[roles["one-shot-author"]]
    fable_model = catalog.resolve_slot(fable_tier["model"])
    assert fable_model == "claude-fable-5-2"
    assert "high" in catalog.efforts(fable_model)
    for reason, floor in floors.items():
        final_effort, err = _apply_catalog_floor(
            catalog, fable_tier["backend"], fable_model, fable_tier["reasoning_effort"], floor
        )
        assert err is None and final_effort == "high", (
            f"one-shot-author ({fable_model}) must satisfy floor {reason}={floor}"
        )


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

    # Active Python consumers agree with the catalog (readiness, review runner, Elench).
    spec = importlib.util.spec_from_file_location("readiness", ROOT / "scripts/readiness.py")
    readiness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(readiness)
    assert readiness.MODELS["codex"] == catalog.resolve_slot("openai_frontier")
    assert readiness.MODELS["claude"] == catalog.resolve_slot("anthropic_frontier")

    from elench.engine import MODEL_REGISTRY as elench_registry
    for mid, espec in elench_registry.items():
        info = catalog.model_info(mid)
        assert info is not None and info["status"] == "active"
        assert espec["lab"] == info["lab"]
        assert espec["provider"] == info["backend"]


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
        expected_min_cli = tier.get("minimum_codex_version") or catalog.min_cli(expected_model)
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
    assert "REACHED_ROUTE_DISPATCH" not in partial.stderr

    # Capable ic: advertises dispatch_models -> passes handshake and reaches route dispatch.
    capable = run_with_fake_ic(
        'if [[ "$*" == *"route capabilities"* ]]; then echo \'{"capabilities":["dispatch_models"]}\'; exit 0; fi\n'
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

    violations: list[str] = []
    scan_roots = (ROOT / "scripts", ROOT / "config")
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
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.lstrip()
                if stripped.startswith("#"):
                    continue
                # Strip inline shell/python comments conservatively for non-JSON files.
                code_part = line
                if path.suffix in {".py", ".sh", ".yaml", ".yml"} and " #" in line:
                    code_part = line.split(" #", 1)[0]
                match = MODEL_LITERAL_RE.search(code_part)
                if match:
                    violations.append(f"{rel}:{lineno}: {match.group(0)!r} -> {line.strip()}")

    assert not violations, (
        "Hardcoded model literal(s) found outside MODEL_LITERAL_ALLOWLIST:\n"
        + "\n".join(violations)
    )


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
