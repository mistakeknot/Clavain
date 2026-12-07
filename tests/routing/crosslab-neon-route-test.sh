#!/usr/bin/env bash
# crosslab-neon (gemini-4-neon, engine acp) routes cross-lab-review only, after
# every other-lab seat, and never reviews Google-produced work. Resolves the
# worktree policy with real ic; never dispatches, never starts a model.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
POLICY="$ROOT/config/routing.yaml"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
command -v ic >/dev/null || { echo "FAIL: real ic required" >&2; exit 1; }
command -v jq >/dev/null || { echo "FAIL: jq required" >&2; exit 1; }
fail() { echo "FAIL: $*" >&2; exit 1; }
checks=0
ok() { checks=$((checks + 1)); }

printf '%s\n' '{"reasons":[],"rationale":"settled review routing coverage"}' > "$WORK/routine.json"
jq '.reasons = ["foundational-invariants"]' "$WORK/routine.json" > "$WORK/frontier.json"
jq '.available_models = ["gemini-4-neon"]' "$WORK/routine.json" > "$WORK/only-neon.json"
jq '.available_models = ["gemini-4-neon"]' "$WORK/frontier.json" > "$WORK/only-neon-frontier.json"
resolve() { ic --json route dispatch --policy="$POLICY" --role="$1" --producer-identity="$2" --context-file="$3"; }

# Static shape: one profile, cross-lab-review, google model, acp backend; listed
# only as a fallback of crosslab-opus.
jq -e . >/dev/null <<< "$(python3 -c '
import json, yaml
d = yaml.safe_load(open("'"$POLICY"'"))["dispatch"]["tiers"]
n = d["crosslab-neon"]
refs = sorted(k for k, v in d.items() if "crosslab-neon" in (v.get("fallbacks") or []))
print(json.dumps({"n": n, "refs": refs}))')" || fail "policy shape unreadable"
shape="$(python3 -c '
import json, yaml
d = yaml.safe_load(open("'"$POLICY"'"))["dispatch"]["tiers"]
n = d["crosslab-neon"]
refs = sorted(k for k, v in d.items() if "crosslab-neon" in (v.get("fallbacks") or []))
print(json.dumps({"n": n, "refs": refs}))')"
jq -e '.n.role == "cross-lab-review" and .n.backend == "acp" and .n.model == "gemini-4-neon"
  and (.n.fallbacks // []) == [] and .refs == ["crosslab-opus"]' <<< "$shape" >/dev/null \
  || fail "crosslab-neon must be a cross-lab-review acp profile listed only after crosslab-opus: $shape"
ok

for context in routine frontier; do
  ctx="$WORK/$context.json"
  # Neon sits behind every other-lab seat in the chain, whichever lab produced the work.
  for producer in gpt-6.2-sol gpt-6.2-astra claude-opus-5-5 claude-sonnet-5-5; do
    receipt="$(resolve cross-lab-review "$producer" "$ctx")"
    jq -e '([.profile_ref] + [.fallback_chain[]?.profile_ref]) as $c
      | ($c | index("crosslab-neon")) as $n
      | (if "'"$context"'" == "routine" then $n != null and $n == ($c | length - 1) else $n == null end)' \
      <<< "$receipt" >/dev/null || fail "$context/$producer: crosslab-neon must be last (routine) or absent (frontier): $receipt"
    ok
    if [[ "$context" == routine ]]; then
      jq -e '([.profile_ref] + [.fallback_chain[]?.profile_ref]) as $c
        | ([ "crosslab-sol", "crosslab-astra", "crosslab-opus" ] | map(. as $s | ($c | index($s))) | map(select(. != null)) | max) < ($c | index("crosslab-neon"))' \
        <<< "$receipt" >/dev/null || fail "$producer: crosslab-neon must follow every other-lab crosslab seat: $receipt"
      ok
    fi
  done

  # A Google producer excludes Neon; it never lands in the primary or the chain.
  for producer in gemini-4-neon gemini-3-pro; do
    receipt="$(resolve cross-lab-review "$producer" "$ctx" 2>&1)" || {
      [[ "$context" == frontier ]] && { ok; continue; }
      fail "$context/$producer: unexpected refusal: $receipt"
    }
    jq -e '.profile_ref != "crosslab-neon" and ([.fallback_chain[]?.profile_ref] | index("crosslab-neon") | not)' \
      <<< "$receipt" >/dev/null || fail "$context/$producer: Neon reviewed a Google producer: $receipt"
    ok
  done
done
receipt="$(resolve cross-lab-review gemini-4-neon "$WORK/routine.json")"
jq -e 'any(.excluded[]?; .profile_ref == "crosslab-neon" and .reason == "producer_model_conflict")' <<< "$receipt" >/dev/null \
  || fail "gemini-4-neon producer must exclude crosslab-neon by producer_model_conflict: $receipt"
ok

# With nothing else available, a non-Google producer reaches Neon and it routes to the acp engine.
receipt="$(resolve cross-lab-review claude-opus-5-5 "$WORK/only-neon.json")"
jq -e '.profile_ref == "crosslab-neon" and .profile.backend == "acp" and .profile.model_identity == "gemini-4-neon"
  and .profile.role == "cross-lab-review"' <<< "$receipt" >/dev/null || fail "only-neon routing: $receipt"
ok
# With nothing else available, a Google producer has no reviewer at all (fail closed, no self-review).
if receipt="$(resolve cross-lab-review gemini-4-neon "$WORK/only-neon.json" 2>&1)"; then
  fail "Google producer with only Neon available must not resolve: $receipt"
fi
ok
# Frontier-required work never reaches Neon (it is not a frontier seat).
if receipt="$(resolve cross-lab-review claude-opus-5-5 "$WORK/only-neon-frontier.json" 2>&1)"; then
  fail "frontier-required review must not resolve to Neon: $receipt"
fi
ok

# No other role's route, primary or chain, can reach Neon.
for role in $(python3 -c '
import yaml
print(" ".join(sorted(yaml.safe_load(open("'"$POLICY"'"))["dispatch"]["roles"])))'); do
  [[ "$role" != cross-lab-review ]] || continue
  for ctx in routine frontier only-neon; do
    for producer in gpt-6.2-sol claude-opus-5-5 gemini-4-neon; do
      if receipt="$(resolve "$role" "$producer" "$WORK/$ctx.json" 2>/dev/null)"; then
        jq -e '.profile_ref != "crosslab-neon" and ([.fallback_chain[]?.profile_ref] | index("crosslab-neon") | not)' \
          <<< "$receipt" >/dev/null || fail "$role/$ctx/$producer reaches crosslab-neon: $receipt"
      fi
      ok
    done
  done
done

echo "crosslab-neon routing: $checks checks passed"
