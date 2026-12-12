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
# so its hash and profile are what a resolver would have produced. The producer
# it records is the second argument ("" records none).
build_route() {
python3 - "$POLICY" "$1" <<'PY2'
import hashlib, json, sys, yaml
path, producer = sys.argv[1], sys.argv[2]
cfg = yaml.safe_load(open(path))
tier = dict(cfg["dispatch"]["tiers"]["review-astra-62"])
tier.pop("fallbacks", None)
tier.setdefault("model_identity", tier["model"])
tier["role"] = "cross-lab-review"
route = {
    "requested_role": "cross-lab-review", "profile_ref": "review-astra-62", "profile": tier,
    "fallback_chain": [], "excluded": [], "policy_source": path,
    "policy_hash": hashlib.sha256(open(path, "rb").read()).hexdigest(),
    "validator_relationship": "different-model",
}
if producer:
    route.update(producer_identity=producer, producer_model=producer)
print(json.dumps(route))
PY2
}
build_route gpt-6.3-astra > "$TMP/astra62-route.json"
build_route claude-opus-5-5 > "$TMP/opus-route.json"
build_route "" > "$TMP/noproducer-route.json"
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
replay() {  # [ROUTE=file] [RROLE=role|""] replay PRODUCER [extra args...]
  local producer="$1" route="${ROUTE:-$TMP/astra62-route.json}" role="${RROLE-cross-lab-review}"; shift
  CLAVAIN_ROUTING_POLICY="$POLICY" bash "$ROOT/scripts/dispatch.sh" ${role:+--role "$role"} --role-resolved \
    --resolved-profile-ref review-astra-62 --resolved-route-json "$(cat "$route")" \
    --resolved-profile-json "$(jq -c '{profile_ref, profile}' "$route")" \
    --to codex --reasoning-effort "$(jq -r .profile.reasoning_effort "$route")" \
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
rc=0; ROUTE="$TMP/noproducer-route.json" replay "" --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'needs --producer-identity' "$TMP/stderr" \
  || fail "replay: a review seat with no producer must be refused: $(cat "$TMP/stderr")"
rc=0; replay gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'names no model' "$TMP/stderr" \
  || fail "replay: a review seat with no --model would launch the CLI's default model: $(cat "$TMP/stderr")"
rc=0; ROUTE="$TMP/opus-route.json" replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" == 0 ]] || fail "replay: gpt-6.2-astra may review Opus work, got $rc: $(tail -3 "$TMP/stderr")"
# mk-5qvgh audit: the decision's own role and producer govern the replay.
rc=0; replay "" --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'producer_family_conflict' "$TMP/stderr" \
  || fail "replay: the producer the decision records must be checked when no flag names one: $(cat "$TMP/stderr")"
rc=0; replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'producer_family_conflict' "$TMP/stderr" \
  || fail "replay: --producer-identity must not replace the producer the decision was resolved for: $(cat "$TMP/stderr")"
rc=0; RROLE="" replay gpt-6.3-astra --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'must be replayed with --role cross-lab-review' "$TMP/stderr" \
  || fail "replay: a review decision with --role omitted must be refused: $(cat "$TMP/stderr")"
rc=0; RROLE=planning replay gpt-6.3-astra --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q "names role 'cross-lab-review'" "$TMP/stderr" \
  || fail "replay: a review decision replayed as another role must be refused: $(cat "$TMP/stderr")"
rc=0; RROLE="" ROUTE="$TMP/opus-route.json" replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] || fail "replay: a review decision must not run without its role, even when independent"

# 2b. Review-designated tiers called by name (mk-5qvgh audit).
tier() {  # tier TIER PRODUCER
  CLAVAIN_ROUTING_POLICY="$POLICY" bash "$ROOT/scripts/dispatch.sh" --tier "$1" ${2:+--producer-identity "$2"} \
    --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" >"$TMP/stdout" 2>"$TMP/stderr"
}
for t in review-astra-62 crosslab-astra-62; do
  rc=0; tier "$t" gpt-6.3-astra || rc=$?
  [[ "$rc" != 0 ]] && grep -q 'producer_family_conflict' "$TMP/stderr" \
    || fail "tier $t: seated gpt-6.2-astra on gpt-6.3-astra work: $(tail -3 "$TMP/stderr")"
  rc=0; tier "$t" "" || rc=$?
  [[ "$rc" != 0 ]] && grep -q 'needs --producer-identity' "$TMP/stderr" \
    || fail "tier $t: a review tier with no producer must be refused: $(tail -3 "$TMP/stderr")"
  rc=0; tier "$t" claude-opus-5-5 || rc=$?
  ! grep -q 'mk-5qvgh' "$TMP/stderr" || fail "tier $t: Opus work may use the gpt-6.2-astra reviewer: $(tail -3 "$TMP/stderr")"
done

# 3. route-spawn review roles.
rc=0; spawn gpt-6.3-astra || rc=$?
[[ "$rc" == 0 ]] || fail "route-spawn: current ic should seat a plan reviewer, got $rc: $(tail -3 "$TMP/stderr")"
grep -q 'gpt-6.2-astra\|gpt-6.3-astra' "$TMP/stdout" && fail "route-spawn: seated an Astra reviewer on Astra work: $(cat "$TMP/stdout")"
rc=0; PATH="$TMP/oldic:$PATH" spawn gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] || fail "route-spawn: an old resolver seated $(cat "$TMP/stdout") on gpt-6.3-astra work"
grep -q 'not confirmed independent' "$TMP/stderr" || fail "route-spawn: refusal must say why: $(cat "$TMP/stderr")"

echo "PASS: every review entry point refuses a seat that is not independent of the producer"
