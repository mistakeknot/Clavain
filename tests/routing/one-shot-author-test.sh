#!/usr/bin/env bash
# mk-6b3r5: Opus 5.6 is first for one-shot-author and holds no other seat. Fable
# 5.2 had that seat before (mk-f0z9d); no role reaches it now, and a caller can
# still name its tier. Work by either is reviewed cross-lab by default. Resolve
# with real ic; never dispatch (one-shot-dispatch-test.sh covers launches).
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

# 1. Policy shape: both eligible, one tier each, and no role reaches Fable.
python3 - "$POLICY" "$FABLE" "$OPUS" "$ROOT/scripts" <<'PY' || fail "policy shape"
import sys, yaml
sys.path.insert(0, sys.argv[4])
import model_catalog
cfg = yaml.safe_load(open(sys.argv[1]))
catalog = model_catalog.ModelCatalog.from_dict(cfg)
fable, opus = sys.argv[2:4]
frontier = {catalog.resolve_slot(m) for m in cfg["reasoning"]["frontier_models"]}
assert {fable, opus} <= frontier, "one-shot models not frontier-eligible"
d = cfg["dispatch"]
tiers = d["tiers"]
for model, tier in ((fable, "one-shot-fable"), (opus, "one-shot-opus")):
    holders = [n for n, t in tiers.items() if t.get("model") and catalog.resolve_slot(t["model"]) == model]
    assert holders == [tier], f"{model} tiers: {holders}"
    assert tiers[tier]["role"] == "one-shot-author" and tiers[tier]["reasoning_effort"] == "high"
heads = {("role", r): [h] for r, h in d["roles"].items()}
for name, profile in cfg["reasoning"]["profiles"].items():
    heads.update({(name, r): [h] for r, h in (profile.get("roles") or {}).items()})
heads.update({("fallback", n): [h] for n, h in d["fallback"].items()})
for source, todo in heads.items():
    seen = set()
    while todo:
        n = todo.pop()
        if n in seen or n not in tiers:
            continue
        seen.add(n)
        todo += tiers[n].get("fallbacks", [])
    assert "one-shot-fable" not in seen, f"{source} reaches Fable"
    assert "one-shot-opus" not in seen or source == ("role", "one-shot-author"), f"{source} reaches Opus 5.6"
assert d["roles"]["one-shot-author"] == "one-shot-opus"
assert tiers["one-shot-fable"]["fallbacks"][0] == "one-shot-opus"
assert d["roles"]["plan-review"] == "review-opus", "Opus 5.5 must stay the plan-review seat"
PY
checks=$((checks + 1))

# 2. Opus 5.6 at high takes the seat, elevated or not; Astra is the only fallback.
for context in routine floored; do
  r="$(resolve one-shot-author "$WORK/$context.json")"
  check "$r" '
    .profile_ref == "one-shot-opus" and .profile.model_identity == "claude-opus-5-6"
    and .profile.reasoning_effort == "high"
    and [.fallback_chain[].profile_ref] == ["one-shot-astra"]
  ' "$context one-shot-author must resolve to Opus 5.6 high, then Astra"
done

# 3. Work by either model is reviewed cross-lab by default, in both contexts.
for producer in "$OPUS" "$FABLE"; do
  for context in routine floored; do
    ctx="$WORK/$context.json"
    r="$(resolve cross-lab-review "$ctx" "$producer")"
    check "$r" '.profile.backend == "codex" and (.profile.model_identity | startswith("claude") | not)' \
      "$context: $producer-produced cross-lab-review must go to a non-Claude seat"
    r="$(resolve validation "$ctx" "$producer")"
    check "$r" '.profile.backend == "codex" and .fallback_reason == "cross_lab_reorder"' \
      "$context: $producer-produced validation must reorder to a non-Claude seat"
    r="$(resolve plan-review "$ctx" "$producer")"
    check "$r" '
      .profile_ref == "review-astra" and .profile.model_identity == "gpt-6.3-astra"
      and .fallback_reason == "cross_lab_reorder"
      and ([.fallback_chain[].profile_ref] == ["review-opus"])
    ' "$context: $producer-produced plan-review must prefer Astra and retain Opus 5.5"
  done
done

# 4. An OpenAI-produced plan still goes to Opus 5.5: it stays the plan-review seat.
r="$(resolve plan-review "$WORK/routine.json" gpt-6.1-sol)"
check "$r" '.profile_ref == "review-opus" and .profile.model_identity == "claude-opus-5-5"' \
  "OpenAI-produced plan-review must stay on Opus 5.5"

echo "PASS: one-shot-author routes to Opus 5.6 high, then Astra; its work gets cross-lab review ($checks checks)"
