#!/usr/bin/env bash
# mk-z0lht.5: Sonnet 5.6 never runs above medium. mk-hpwq (mk ruling 2026-09-28):
# every other Claude Sonnet is capped at xhigh, because Anthropic reports that
# its review subagents time out or make out-of-scope edits at max. No Sonnet seat
# may configure or resolve to more than its cap, and dispatch refuses it.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
POLICY="${CLAVAIN_ROUTING_POLICY:-$ROOT/config/routing.yaml}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

# 1. Configuration: every tier that runs a Sonnet (by id or by an alias) declares a real effort at or below its cap, and Sonnet 5.6 has at least one tier.
python3 - "$POLICY" <<'PY' || fail "a Sonnet tier is unset, unknown, or above its cap"
import sys, yaml
cfg = yaml.safe_load(open(sys.argv[1])) or {}
d = cfg.get("dispatch") or {}
aliases = d.get("model_aliases") or {}
ok = {"claude-sonnet-5-6": {"low", "medium"}, "claude-sonnet-5-5": {"low", "medium", "high", "xhigh"}}
seen = set()
for name, t in (d.get("tiers") or {}).items():
    model = aliases.get(t.get("model"), t.get("model"))
    if model not in ok:
        continue
    seen.add(model)
    if t.get("reasoning_effort") not in ok[model]:
        sys.exit(f"{name}: {model} at {t.get('reasoning_effort')!r}, allowed {sorted(ok[model])}")
sys.exit(0 if "claude-sonnet-5-6" in seen else f"expected a Sonnet 5.6 tier, found {sorted(seen)}")
PY

# 2. Resolution: no role's primary or fallback that is a Sonnet resolves to
#    more than its cap, in a routine context and in an elevated one whose effort
#    floors raise other seats to high.
printf '%s\n' '{"reasons":[],"rationale":"routine change"}' > "$WORK/routine.json"
printf '%s\n' '{"reasons":["foundational-invariants","difficult-verification","capability-failure"],"rationale":"elevated"}' > "$WORK/elevated.json"
roles="$(python3 -c 'import sys,yaml;print(*yaml.safe_load(open(sys.argv[1]))["dispatch"]["roles"])' "$POLICY")"
for role in $roles; do
  for ctx in routine elevated; do
    receipt="$(ic --json route dispatch --policy="$POLICY" --role="$role" --context-file="$WORK/$ctx.json" 2>/dev/null)" || continue
    jq -e '[.profile, (.fallback_chain[]?.profile)]
           | map(select((.model_identity | startswith("claude-sonnet-")) and .reasoning_effort == "max"
                      or .model_identity == "claude-sonnet-5-6" and .reasoning_effort != "medium")) | length == 0' \
      <<< "$receipt" >/dev/null || fail "$role ($ctx) resolves a Sonnet above its cap"
  done
done

# 3. Dispatch: every effort above the cap is refused, for the model ID, the
#    alias and a spelling with a provider or context tag; the cap is accepted.
export CLAVAIN_CONTEXT_GATEWAY_MODE=off
try() { # model effort
  bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model "$1" --reasoning-effort "$2" "x" >"$WORK/try.out" 2>&1
}
refused() { # model effort cap
  if try "$1" "$2"; then fail "dispatch accepted $1 at $2"; fi
  grep -q "capped at $3" "$WORK/try.out" || fail "dispatch refused $1 at $2 for the wrong reason: $(cat "$WORK/try.out")"
}
for model in claude-sonnet-5-6 sonnet 'claude-sonnet-5-6[1m]' anthropic/claude-sonnet-5-6; do
  for effort in high xhigh max; do refused "$model" "$effort" medium; done
  try "$model" medium || fail "dispatch refused $model at medium"
done
refused claude-sonnet-5-5 max xhigh
for effort in medium high xhigh; do
  try claude-sonnet-5-5 "$effort" || fail "dispatch refused claude-sonnet-5-5 at $effort"
done
# No effort given: the CLI would pick its own, so Sonnet 5.6 is launched at its cap.
bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model claude-sonnet-5-6 "x" >"$WORK/try.out" 2>&1 \
  || fail "dispatch refused Sonnet 5.6 without an effort"
grep -q -- "--effort medium" "$WORK/try.out" || fail "Sonnet 5.6 was left at the CLI's own effort: $(cat "$WORK/try.out")"
# The CLI puts CLAUDE_CODE_EFFORT_LEVEL above --effort, so dispatch removes it from
# the child and reads it as the requested effort when none is given.
inherited() { # inherited <variable's value> <expected --effort> <args...>
  local value="$1" want="$2"; shift 2
  CLAUDE_CODE_EFFORT_LEVEL="$value" bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude "$@" "x" >"$WORK/inherited.out" 2>&1 \
    || fail "dispatch refused $* with an inherited effort of $value: $(cat "$WORK/inherited.out")"
  if [[ -n "$want" ]]; then
    grep -q -- "--effort $want" "$WORK/inherited.out" || fail "$* with an inherited $value did not launch at $want: $(cat "$WORK/inherited.out")"
  else
    ! grep -q -- "--effort" "$WORK/inherited.out" || fail "$* with an inherited $value set an effort: $(cat "$WORK/inherited.out")"
  fi
}
inherited max medium --model claude-sonnet-5-6
inherited max medium --model claude-sonnet-5-6 --reasoning-effort medium
inherited max high --model claude-opus-5-6 --reasoning-effort high
inherited low low --model claude-opus-5-6
inherited auto "" --model claude-opus-5-6
if CLAUDE_CODE_EFFORT_LEVEL=max bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model claude-sonnet-5-5 "x" >"$WORK/inherited.out" 2>&1; then
  fail "an inherited max passed Sonnet 5.5's cap"
fi
grep -q "capped at xhigh" "$WORK/inherited.out" || fail "the inherited max was refused for another reason: $(cat "$WORK/inherited.out")"
# No --model: dispatch names the catalog's deep-tier model, so the host default
# (which may be a Sonnet) never runs at max.
bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --reasoning-effort max "x" >"$WORK/max.out" 2>&1 \
  || fail "dispatch refused the catalog's deep-tier model at max: $(cat "$WORK/max.out")"
grep -q -- "--model claude-opus-5-6" "$WORK/max.out" || fail "dispatch left the model to the host default: $(cat "$WORK/max.out")"
for model in claude-opus-5-6 claude-opus-5-5; do
  bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude --model "$model" --reasoning-effort max "x" >/dev/null 2>&1 \
    || fail "the Sonnet cap leaked onto $model"
done

# 4. A Sonnet that is only listed, with no code or cap edit, is capped too.
sed 's/^    claude-sonnet-5-6:$/    claude-sonnet-7-0:\n      lab: anthropic\n      backend: claude\n      efforts: [medium, high]\n      status: active\n&/' "$POLICY" > "$WORK/listed.yaml"
grep -q '^    claude-sonnet-7-0:' "$WORK/listed.yaml" || fail "the listed-Sonnet fixture was not built"
if CLAVAIN_ROUTING_POLICY="$WORK/listed.yaml" bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude \
  --model claude-sonnet-7-0 --reasoning-effort max "x" >"$WORK/max.out" 2>&1; then
  fail "dispatch accepted a newly listed Sonnet at max"
fi
grep -q "capped at xhigh" "$WORK/max.out" || fail "wrong refusal: $(cat "$WORK/max.out")"
CLAVAIN_ROUTING_POLICY="$WORK/listed.yaml" bash "$ROOT/scripts/dispatch.sh" --dry-run --to claude \
  --model claude-sonnet-7-0 --reasoning-effort xhigh "x" >"$WORK/max.out" 2>&1 \
  || fail "dispatch refused a newly listed Sonnet at xhigh: $(tail -3 "$WORK/max.out")"

echo "PASS: Sonnet 5.6 stops at medium and every other Sonnet at xhigh, in policy, resolution and dispatch"
