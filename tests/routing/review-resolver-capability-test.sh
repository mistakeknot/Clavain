#!/usr/bin/env bash
# mk-5qvgh (governed re-reviews 2026-12-11 and 2026-12-12): a review seat must
# be independent of the producer: not its model, and not another version of its
# line (gpt-6.2-astra on gpt-6.3-astra work). An ic that predates
# producer_family_conflict resolves review roles by exact identity and seats
# gpt-6.2-astra; it also lacks `ic route independence`. Every path that
# launches a review seat must refuse in that case:
#   1. the outer dispatcher (dispatch.sh --role ...),
#   2. a replayed resolved route (dispatch.sh --role-resolved ...), even when
#      the installed ic is current, because the route was built elsewhere,
#   3. route-spawn's review roles.
# The current ic is the real one on PATH. The old resolver is a fake that
# behaves as the pre-#75 ic did: it seats review-astra-62 for any producer and
# has no `route independence` subcommand.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT="$PWD"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
REAL_IC="$(command -v ic)" || fail "needs the current ic on PATH"
"$REAL_IC" --json route independence --policy="$ROOT/config/routing.yaml" \
  --producer=claude-opus-5-5 --model=gpt-6.3-astra >/dev/null 2>&1 \
  || fail "the ic on PATH ($REAL_IC) has no 'route independence'; build intercore#75"
POLICY="$ROOT/config/routing.yaml"
mkdir -p "$TMP/oldic" "$TMP/work" "$TMP/receipts"
git -C "$TMP/work" init -q && git -C "$TMP/work" -c user.email=t@t -c user.name=t commit -q --allow-empty -m base
printf '%s\n' '{"reasons":[],"rationale":"resolver capability fixture"}' > "$TMP/context.json"

# A route seating review-astra-62 (gpt-6.2-astra), built from the policy itself
# so its hash and profile are what a resolver would have produced.
python3 - "$POLICY" > "$TMP/astra62-route.json" <<'PY'
import hashlib, json, sys, yaml
path = sys.argv[1]
cfg = yaml.safe_load(open(path))
tier = dict(cfg["dispatch"]["tiers"]["review-astra-62"])
tier.pop("fallbacks", None)
tier.setdefault("model_identity", tier["model"])
tier["role"] = "cross-lab-review"
print(json.dumps({
    "requested_role": "cross-lab-review", "profile_ref": "review-astra-62", "profile": tier,
    "fallback_chain": [], "excluded": [], "policy_source": path,
    "policy_hash": hashlib.sha256(open(path, "rb").read()).hexdigest(),
    "producer_identity": "gpt-6.3-astra", "producer_model": "gpt-6.3-astra",
    "validator_relationship": "different-model",
}))
PY
jq -e '.profile.model == "gpt-6.2-astra" and .profile.backend == "codex"' "$TMP/astra62-route.json" >/dev/null \
  || fail "fixture: review-astra-62 is no longer the gpt-6.2-astra codex seat"

# The old resolver: identity without family, no `route independence`, and a
# review route that seats gpt-6.2-astra whatever the producer.
cat > "$TMP/oldic/ic" <<SH
#!/usr/bin/env bash
case " \$* " in
  *" route independence "*) echo 'route: unknown subcommand independence' >&2; exit 3 ;;
  *" route identity "*) "$REAL_IC" "\$@" | jq -c 'del(.family)'; exit "\${PIPESTATUS[0]}" ;;
  *" route dispatch "*" --role=cross-lab-review "*|*" route dispatch "*" --role=plan-review "*)
    cat "$TMP/astra62-route.json"; exit 0 ;;
esac
exec "$REAL_IC" "\$@"
SH
chmod +x "$TMP/oldic/ic"

outer() {
  CLAVAIN_ROUTING_POLICY="$POLICY" CLAVAIN_DECISION_CONTEXT="$TMP/context.json" \
    bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --producer-identity "$1" \
    --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" >"$TMP/stdout" 2>"$TMP/stderr"
}
replay() {  # replay PRODUCER [extra args...]
  local producer="$1"; shift
  CLAVAIN_ROUTING_POLICY="$POLICY" bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --role-resolved \
    --resolved-profile-ref review-astra-62 --resolved-route-json "$(cat "$TMP/astra62-route.json")" \
    --resolved-profile-json "$(jq -c '{profile_ref, profile}' "$TMP/astra62-route.json")" \
    --to codex --reasoning-effort "$(jq -r .profile.reasoning_effort "$TMP/astra62-route.json")" \
    ${producer:+--producer-identity "$producer"} "$@" \
    --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" >"$TMP/stdout" 2>"$TMP/stderr"
}
spawn() {
  ROUTE_SPAWN_RECEIPT_DIR="$TMP/receipts" CLAVAIN_ROUTING_POLICY="$POLICY" CLAVAIN_DECISION_CONTEXT="$TMP/context.json" \
    bash "$ROOT/scripts/route-spawn.sh" --role plan-review --producer-identity "$1" >"$TMP/stdout" 2>"$TMP/stderr"
}

# 1. Outer dispatcher.
rc=0; outer gpt-6.3-astra || rc=$?
[[ "$rc" == 0 ]] || fail "current ic: review of gpt-6.3-astra work should resolve, got $rc: $(tail -3 "$TMP/stderr")"
grep -q 'gpt-6.2-astra' "$TMP/stdout" && fail "current ic: dry run seated gpt-6.2-astra on gpt-6.3-astra work"
rc=0; PATH="$TMP/oldic:$PATH" outer gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] || fail "outer: an old resolver seated gpt-6.2-astra on gpt-6.3-astra work"
grep -q "route independence" "$TMP/stderr" || fail "outer: refusal must name the missing capability: $(cat "$TMP/stderr")"
rc=0; outer gpt-6.3-astra.latest || rc=$?
[[ "$rc" != 0 ]] || fail "outer: a producer spelling with no family must not reach review admission"

# 2. Replayed resolved route: refused even with the current ic.
rc=0; replay gpt-6.3-astra --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] || fail "replay: a hand-built route seated gpt-6.2-astra on gpt-6.3-astra work"
grep -q 'producer_family_conflict' "$TMP/stderr" || fail "replay: refusal must give the reason: $(cat "$TMP/stderr")"
rc=0; PATH="$TMP/oldic:$PATH" replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] || fail "replay: an old resolver must not confirm any review seat"
rc=0; replay "" --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'needs --producer-identity' "$TMP/stderr" \
  || fail "replay: a review seat with no producer must be refused: $(cat "$TMP/stderr")"
rc=0; replay gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'names no model' "$TMP/stderr" \
  || fail "replay: a review seat with no --model would launch the CLI's default model: $(cat "$TMP/stderr")"
rc=0; replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" == 0 ]] || fail "replay: gpt-6.2-astra may review Opus work, got $rc: $(tail -3 "$TMP/stderr")"

# 3. route-spawn review roles.
rc=0; spawn gpt-6.3-astra || rc=$?
[[ "$rc" == 0 ]] || fail "route-spawn: current ic should seat a plan reviewer, got $rc: $(tail -3 "$TMP/stderr")"
grep -q 'gpt-6.2-astra\|gpt-6.3-astra' "$TMP/stdout" && fail "route-spawn: seated an Astra reviewer on Astra work: $(cat "$TMP/stdout")"
rc=0; PATH="$TMP/oldic:$PATH" spawn gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] || fail "route-spawn: an old resolver seated $(cat "$TMP/stdout") on gpt-6.3-astra work"
grep -q 'not confirmed independent' "$TMP/stderr" || fail "route-spawn: refusal must say why: $(cat "$TMP/stderr")"

echo "PASS: every review entry point refuses a seat that is not independent of the producer"
