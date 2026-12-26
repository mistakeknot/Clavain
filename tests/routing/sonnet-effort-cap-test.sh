#!/usr/bin/env bash
# mk-hpwq (mk ruling 2026-09-28): Claude Sonnet 5.5 is capped at xhigh. At max,
# Anthropic reports its review subagents time out or make out-of-scope edits.
# No Sonnet 5.5 seat may configure or resolve to max, and dispatch refuses it.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
POLICY="${CLAVAIN_ROUTING_POLICY:-$ROOT/config/routing.yaml}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

# 1. Configuration: every tier that runs Sonnet 5.6 (by id or alias) declares
#    an effort at or below medium, and no Sonnet 5.5 tier declares max.
python3 - "$POLICY" <<'PY' || fail "a Sonnet tier exceeds its effort cap"
import sys, yaml
cfg = yaml.safe_load(open(sys.argv[1])) or {}
d = cfg.get("dispatch") or {}
aliases = d.get("model_aliases") or {}
ok56 = {"low", "medium"}
ok55 = {"low", "medium", "high", "xhigh"}
seen56 = 0
for name, t in (d.get("tiers") or {}).items():
    m = aliases.get(t.get("model"), t.get("model"))
    if m == "claude-sonnet-5-6":
        seen56 += 1
        if t.get("reasoning_effort") not in ok56:
            sys.exit(f"{name}: Sonnet 5.6 reasoning_effort {t.get('reasoning_effort')!r} not in {sorted(ok56)}")
    elif m == "claude-sonnet-5-5":
        if t.get("reasoning_effort") not in ok55:
            sys.exit(f"{name}: Sonnet 5.5 reasoning_effort {t.get('reasoning_effort')!r} not in {sorted(ok55)}")
sys.exit(0 if seen56 else "no Sonnet 5.6 tier found")
PY

# 2. Resolution: no role's primary or fallback resolves Sonnet 5.6 above medium
#    (or Sonnet 5.5 at max), in a routine context and in an elevated one.
printf '%s\n' '{"reasons":[],"rationale":"routine change"}' > "$WORK/routine.json"
printf '%s\n' '{"reasons":["foundational-invariants","difficult-verification","capability-failure"],"rationale":"elevated"}' > "$WORK/elevated.json"
roles="$(python3 -c 'import sys,yaml;print(*yaml.safe_load(open(sys.argv[1]))["dispatch"]["roles"])' "$POLICY")"
for role in $roles; do
  for ctx in routine elevated; do
    extra=()
    case "$role" in plan-review|validation|cross-lab-review) extra=(--producer-identity=gpt-6.3-astra) ;; esac
    receipt="$(ic --json route dispatch --policy="$POLICY" --role="$role" "${extra[@]}" --context-file="$WORK/$ctx.json" 2>/dev/null)" || continue
    jq -e '[.profile, (.fallback_chain[]?.profile)]
           | map(select(.model_identity == "claude-sonnet-5-6" and (.reasoning_effort != "low" and .reasoning_effort != "medium"))) | length == 0' \
      <<< "$receipt" >/dev/null || fail "$role ($ctx) resolves Sonnet 5.6 above medium"
    jq -e '[.profile, (.fallback_chain[]?.profile)]
           | map(select(.model_identity == "claude-sonnet-5-5" and .reasoning_effort == "max")) | length == 0' \
      <<< "$receipt" >/dev/null || fail "$role ($ctx) resolves Sonnet 5.5 at max"
  done
done

# 3. Dispatch: max is refused for both Sonnets and the alias (mk-hpwq); 5.5 runs at high and xhigh.
export CLAVAIN_CONTEXT_GATEWAY_MODE=off
for model in claude-sonnet-5-5 claude-sonnet-5-6 'anthropic/claude-sonnet-5-6[1m]' sonnet; do
  if bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model "$model" --reasoning-effort max "x" >"$WORK/max.out" 2>&1; then
    fail "dispatch accepted $model at max"
  fi
  grep -q "capped at xhigh" "$WORK/max.out" || fail "dispatch refused $model at max for the wrong reason: $(cat "$WORK/max.out")"
done
bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model claude-sonnet-5-5 --reasoning-effort high "x" >/dev/null 2>&1 \
  || fail "dispatch refused claude-sonnet-5-5 at high"
# The aliases stay capped while they mean Sonnet 5.6, also through --tier fast.
python3 - "$POLICY" "$WORK/moved.yaml" <<'PY' || fail "could not move the Sonnet aliases"
import re, sys
text = open(sys.argv[1]).read()
moved, count = re.subn(r"^(    (?:sonnet|anthropic_fast): )claude-sonnet-5-\d$", r"\1claude-sonnet-5-6", text, flags=re.M)
assert count == 2, count
open(sys.argv[2], "w").write(moved)
PY
for args in "--model sonnet" "--model anthropic_fast" "--tier fast"; do
  # shellcheck disable=SC2086
  if CLAVAIN_ROUTING_POLICY="$WORK/moved.yaml" bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude $args --reasoning-effort max "x" >"$WORK/max.out" 2>&1; then
    fail "dispatch accepted $args at max once the alias means Sonnet 5.6"
  fi
  grep -q "capped at xhigh" "$WORK/max.out" || fail "dispatch refused $args at max for the wrong reason: $(cat "$WORK/max.out")"
done
# No --model: the host default may be Sonnet 5.5, so max is refused; xhigh runs.
if bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --reasoning-effort max "x" >"$WORK/max.out" 2>&1; then
  fail "dispatch accepted the host default model at max"
fi
bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model claude-sonnet-5-5 --reasoning-effort xhigh "x" >/dev/null 2>&1 \
  || fail "dispatch refused Sonnet 5.5 at xhigh"
bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model claude-opus-5-6 --reasoning-effort max "x" >/dev/null 2>&1 \
  || fail "the Sonnet 5.5 cap leaked onto Opus 5.6"

echo "PASS: Sonnet 5.6 is capped at medium by the policy, and no Sonnet runs at max"
