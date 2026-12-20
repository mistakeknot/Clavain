#!/usr/bin/env python3
"""Resolve a `dispatch.tiers.<name>` entry plus its transitive, deduped
`fallbacks:` chain directly from routing.yaml.

Used by dispatch.sh's bare `--tier <name>` path, which is a separate
resolution surface from `--role` (`ic route dispatch --role=... ` walks role
fallback chains; `ic route dispatch --tier=...` only ever returns the single
named tier's model, ignoring any `fallbacks:` it declares). This helper lets
`--tier` dispatch retry through the same declared Claude/Codex fallback chain
on a quota_exhausted (or similar) failure class, without requiring an `ic`
change.

Output: a JSON array, primary tier first, each entry:
  {"tier": <name>, "role": ..., "backend": ..., "model": ..., "reasoning_effort": ...,
   "service_tier": ..., "minimum_codex_version": ...}

`role` lets the caller (dispatch.sh's _dispatch_tier_profile) grant a Claude
candidate the same write authority an execution role gets — routine-execution,
deep-execution and escalation may write when the sandbox is not read-only;
every other role (validation, scout, main-integrator, ...) stays read-only.

Cycles and repeats are silently deduped (first occurrence wins), matching
`ic route dispatch --role=...`'s observed behavior. A `fallbacks:` entry that
names a tier absent from dispatch.tiers, or that isn't a plain tier-name
string, fails loudly (exit 1) rather than being dropped silently — a typo'd
fallback should never look like "no fallback was configured".

Exit codes: 0 success; 1 unknown/malformed tier or fallback entry;
3 pyyaml is not installed (the caller may degrade to non-python resolution);
4 experiment tier without its matching --experiment-profile, or an invalid
experiment registry entry. Code 4 must not degrade to another resolver.
"""
import argparse
import json
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pyyaml missing: let the caller degrade gracefully
    print("tier-fallback-chain: pyyaml is required", file=sys.stderr)
    sys.exit(3)

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
import model_catalog  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", required=True)
    parser.add_argument("--tier", required=True)
    parser.add_argument("--experiment-profile")
    args = parser.parse_args()
    try:
        registry = json.loads((Path(__file__).resolve().parent.parent / "config/experiment-profiles.json").read_text())
    except (OSError, UnicodeError, ValueError):
        print("tier-fallback-chain: experiment registry missing or invalid", file=sys.stderr)
        return 4
    if not isinstance(registry, dict) or not registry or any(
        not isinstance(entry, dict)
        or not isinstance(entry.get("tier"), str)
        or not entry["tier"]
        for entry in registry.values()
    ):
        print("tier-fallback-chain: experiment registry entries require non-empty tiers", file=sys.stderr)
        return 4

    with open(args.policy, encoding="utf-8") as fh:
        policy = yaml.safe_load(fh) or {}

    try:
        catalog = model_catalog.ModelCatalog.from_dict(policy, policy_path=Path(args.policy))
    except ValueError as exc:
        print(f"tier-fallback-chain: invalid model catalog: {exc}", file=sys.stderr)
        return 1

    tiers = ((policy.get("dispatch") or {}).get("tiers")) or {}

    chain = []
    seen = set()
    queue = [args.tier]
    while queue:
        name = queue.pop(0)
        if not isinstance(name, str):
            print(f"tier-fallback-chain: malformed fallback entry (not a tier name): {name!r}", file=sys.stderr)
            return 1
        if name in seen:
            continue
        seen.add(name)
        owners = [p for p, entry in registry.items() if entry["tier"] == name]
        if owners and args.experiment_profile not in owners:
            print("tier-fallback-chain: experiment tier requires matching profile", file=sys.stderr)
            return 4
        tier = tiers.get(name)
        if tier is None:
            print(f"tier-fallback-chain: unknown tier '{name}'" + ("" if name == args.tier else f" (referenced from a fallbacks: list)"), file=sys.stderr)
            return 1
        raw_model = tier.get("model")
        if raw_model is not None:
            try:
                resolved_model = catalog.resolve_slot(raw_model)
            except ValueError as exc:
                print(f"tier-fallback-chain: tier '{name}' invalid model '{raw_model}': {exc}", file=sys.stderr)
                return 1
            if catalog.is_forbidden(resolved_model):
                print(f"tier-fallback-chain: tier '{name}' resolves to forbidden model '{resolved_model}'", file=sys.stderr)
                return 1
        else:
            resolved_model = None
        minimum = tier.get("minimum_codex_version")
        if not minimum and resolved_model is not None:
            info = catalog.model_info(resolved_model)
            if info and info["backend"] == tier.get("backend"):
                minimum = info["min_cli"]
        chain.append({
            "tier": name,
            "role": tier.get("role"),
            "backend": tier.get("backend"),
            "model": resolved_model,
            "reasoning_effort": tier.get("reasoning_effort"),
            "service_tier": tier.get("service_tier"),
            "minimum_codex_version": minimum,
        })
        queue.extend(tier.get("fallbacks") or [])

    print(json.dumps(chain))
    return 0


if __name__ == "__main__":
    sys.exit(main())
