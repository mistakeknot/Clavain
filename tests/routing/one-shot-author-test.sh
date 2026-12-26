#!/usr/bin/env bash
# one-shot-author runs Opus 5.6 at high first, then Astra at high.
# Fable 5.2 stays frontier-eligible and selectable only via `--tier one-shot-fable`.
# Resolve with real ic; never dispatch.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
POLICY="$ROOT/config/routing.yaml"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
command -v ic >/dev/null || { echo "FAIL: real ic required" >&2; exit 1; }
command -v jq >/dev/null || { echo "FAIL: jq required" >&2; exit 1; }
command -v python3 >/dev/null || { echo "FAIL: python3 required" >&2; exit 1; }
fail() { echo "FAIL: $*" >&2; exit 1; }
FABLE=claude-fable-5-2
OPUS=claude-opus-5-6

printf '%s\n' '{"reasons":[],"rationale":"settled one-shot author routing coverage"}' > "$WORK/routine.json"
jq '.reasons = ["foundational-invariants"]' "$WORK/routine.json" > "$WORK/floored.json"
checks=0
resolve() { # role context [producer]
  local args=(--policy="$POLICY" --role="$1" --context-file="$2")
  [[ -n "${3:-}" ]] && args+=(--producer-identity="$3")
  ic --json route dispatch "${args[@]}"
}
check() {
  jq -e "$2" <<< "$1" >/dev/null || fail "$3: $1"
  checks=$((checks + 1))
}

# 1. Policy shape: Opus 5.6 heads one-shot-author; Fable is reachable only by --tier.
python3 - "$POLICY" "$FABLE" "$OPUS" "$ROOT/scripts" <<'PY' || fail "policy shape"
import sys, yaml
sys.path.insert(0, sys.argv[4])
import model_catalog
cfg = yaml.safe_load(open(sys.argv[1]))
catalog = model_catalog.ModelCatalog.from_dict(cfg)
fable, opus = sys.argv[2], sys.argv[3]
frontier = {catalog.resolve_slot(m) for m in cfg["reasoning"]["frontier_models"]}
assert fable in frontier and opus in frontier, "fable or opus not frontier-eligible"
d = cfg["dispatch"]
assert d["roles"]["one-shot-author"] == "one-shot-opus"
tiers = d["tiers"]
holders = sorted(n for n, t in tiers.items() if t.get("model") and catalog.resolve_slot(t["model"]) == fable)
assert holders == ["one-shot-fable"], f"fable tiers: {holders}"
assert tiers["one-shot-fable"]["role"] == "one-shot-author"
reachable = {"one-shot-fable"}
for role, head in d["roles"].items():
    seen, todo = set(), [head]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        todo += tiers[n].get("fallbacks", [])
    assert not (seen & reachable), f"{role} reaches the one-shot Fable tier"
# Bare tiers such as `fast` are entry points too, so no tier may fall back to Fable.
into_fable = sorted(n for n, t in tiers.items() if reachable & set(t.get("fallbacks", [])))
assert not into_fable, f"tiers falling back to the one-shot Fable tier: {into_fable}"
assert d["roles"]["plan-review"] == "review-opus", "Opus 5.6 must stay the plan-review seat"
PY
checks=$((checks + 1))

# 2. Unelevated and floored contexts: Opus 5.6 high first, then Astra high.
for context in routine floored; do
  r="$(resolve one-shot-author "$WORK/$context.json")"
  check "$r" '
    .profile_ref == "one-shot-opus" and .profile.model_identity == "claude-opus-5-6"
    and .profile.reasoning_effort == "high"
    and [.fallback_chain[].profile_ref] == ["one-shot-astra"]
    and .fallback_chain[0].profile.model_identity == "gpt-6.3-astra"
    and .fallback_chain[0].profile.reasoning_effort == "high"
  ' "$context: one-shot-author must resolve to Opus 5.6 high, then Astra high"
done

# 3. Fable and Opus 5.6 producers are reviewed cross-lab by default.
for context in routine floored; do
  ctx="$WORK/$context.json"
  for prod in "$OPUS" "$FABLE"; do
    r="$(resolve cross-lab-review "$ctx" "$prod")"
    check "$r" ".profile.backend == \"codex\" and .profile.model_identity == \"gpt-6.3-astra\" and .profile.reasoning_effort == \"high\" and .profile.model_identity != \"$prod\"" \
      "$context: $prod cross-lab-review must go to Astra high"
    r="$(resolve validation "$ctx" "$prod")"
    check "$r" '.profile.backend == "codex" and (.fallback_reason == "cross_lab_reorder" or .fallback_reason == "producer_model_conflict")' \
      "$context: $prod validation must reorder to a non-Claude seat"
  done
  r="$(resolve plan-review "$ctx" "$FABLE")"
  check "$r" '
    .profile_ref == "review-astra" and .profile.model_identity == "gpt-6.3-astra"
    and .profile.reasoning_effort == "high"
    and .fallback_reason == "cross_lab_reorder"
    and ([.fallback_chain[].profile_ref] == ["review-opus"])
  ' "$context: Fable-produced plan-review must prefer Astra high and retain Opus"
done

# 4. An OpenAI-produced plan still goes to Opus 5.6 at high.
r="$(resolve plan-review "$WORK/routine.json" gpt-6.1-sol)"
check "$r" '.profile_ref == "review-opus" and .profile.model_identity == "claude-opus-5-6" and .profile.reasoning_effort == "high"' \
  "OpenAI-produced plan-review must stay on Opus 5.6 high"

echo "PASS: one-shot-author routes to Opus 5.6 high then Astra; Fable only by --tier ($checks checks)"
