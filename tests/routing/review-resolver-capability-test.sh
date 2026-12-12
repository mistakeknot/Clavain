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
replay() {  # [ROUTE=file] [RROLE=role|""] [REF=profile_ref] [TO=backend] replay PRODUCER [extra args...]
  local producer="$1" route="${ROUTE:-$TMP/astra62-route.json}" role="${RROLE-cross-lab-review}"
  local ref="${REF:-review-astra-62}" to="${TO:-codex}"; shift
  CLAVAIN_ROUTING_POLICY="$POLICY" bash "$ROOT/scripts/dispatch.sh" ${role:+--role "$role"} --role-resolved \
    --resolved-profile-ref "$ref" --resolved-route-json "$(cat "$route")" \
    --resolved-profile-json "$(jq -c '{profile_ref, profile}' "$route")" \
    --to "$to" --reasoning-effort "$(jq -r .profile.reasoning_effort "$route")" \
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

# 2a. mk-5qvgh round 3: a replay is bound to the review it was resolved for,
# to a seat in the decision's own candidate chain, to the model the policy
# launches for it and to the policy bytes it was decided under.
printf '%s\n' '{"reasons":[],"rationale":"sonnet only","available_models":["claude-sonnet-5-5"]}' > "$TMP/ctx-sonnet.json"
"$REAL_IC" --json route dispatch --role=cross-lab-review --policy="$POLICY" --producer-identity=claude-opus-5-5 \
  --context-file="$TMP/ctx-sonnet.json" > "$TMP/sonnet-route.json"
jq -e '.profile_ref == "validation-sonnet" and .profile.role == "validation" and .profile.model == "claude-sonnet-5-5"' \
  "$TMP/sonnet-route.json" >/dev/null || fail "fixture: cross-lab-review is no longer served by validation-sonnet when only Sonnet is available"
rc=0; ROUTE="$TMP/sonnet-route.json" REF=validation-sonnet TO=claude replay claude-opus-5-5 --model claude-sonnet-5-5 || rc=$?
[[ "$rc" == 0 ]] || fail "replay: a cross-lab review served by a validation-role fallback must run: $(tail -3 "$TMP/stderr")"
rc=0; ROUTE="$TMP/sonnet-route.json" REF=crosslab-opus TO=claude replay claude-opus-5-5 --model claude-sonnet-5-5 || rc=$?
[[ "$rc" != 0 ]] && grep -q 'not in the decision' "$TMP/stderr" \
  || fail "replay: a seat outside the decision's candidate chain must be refused: $(tail -3 "$TMP/stderr")"
rc=0; ROUTE="$TMP/sonnet-route.json" REF=validation-sonnet TO=claude replay claude-opus-5-5 --model claude-fable-5-2 || rc=$?
[[ "$rc" != 0 ]] && grep -q 'not in the decision' "$TMP/stderr" \
  || fail "replay: a model other than the decision's seat must be refused: $(tail -3 "$TMP/stderr")"
jq '.policy_hash = ("0" * 64)' "$TMP/opus-route.json" > "$TMP/stale-route.json"
rc=0; ROUTE="$TMP/stale-route.json" replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] && grep -q 'policy changed' "$TMP/stderr" \
  || fail "replay: a decision made under other policy bytes must be refused: $(tail -3 "$TMP/stderr")"
jq '.profile.model = "sonnet" | .profile.backend = "claude"' "$TMP/astra62-route.json" > "$TMP/alias-route.json"
rc=0; ROUTE="$TMP/alias-route.json" TO=claude replay gpt-6.3-astra --model sonnet || rc=$?
[[ "$rc" != 0 ]] && grep -q "launches 'claude-sonnet-5-5'" "$TMP/stderr" \
  || fail "replay: a seat the policy launches as another model must be refused: $(tail -3 "$TMP/stderr")"
mkdir -p "$TMP/thinic"
cat > "$TMP/thinic/ic" <<SH
#!/usr/bin/env bash
case " \$* " in *" route independence "*) echo '{"independent":true}'; exit 0 ;; esac
exec "$REAL_IC" "\$@"
SH
chmod +x "$TMP/thinic/ic"
rc=0; PATH="$TMP/thinic:$PATH" ROUTE="$TMP/opus-route.json" replay claude-opus-5-5 --model gpt-6.2-astra || rc=$?
[[ "$rc" != 0 ]] || fail "replay: an answer without both identities and the launch model must not admit a seat"
gate_line="$(grep -n '^  _dispatch_require_resolved_review_seat || exit 1' "$ROOT/scripts/dispatch.sh" | cut -d: -f1)"
gateway_line="$(grep -n '^  _apply_context_gateway$' "$ROOT/scripts/dispatch.sh" | cut -d: -f1)"
[[ -n "$gate_line" && -n "$gateway_line" && "$gate_line" -lt "$gateway_line" ]] \
  || fail "replay: the review seat must be checked before the context gateway (gate ${gate_line:-?}, gateway ${gateway_line:-?})"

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

# 2c. mk-5qvgh round 3: an explicit adapter never runs a review tier by
# name, a quoted role still marks a review tier without PyYAML, and a tier
# whose model is an alias launches the model that was checked.
for to in claude kimi; do
  rc=0; CLAVAIN_ROUTING_POLICY="$POLICY" bash "$ROOT/scripts/dispatch.sh" --to "$to" --tier review-astra-62 \
    --producer-identity gpt-6.3-astra --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" >"$TMP/stdout" 2>"$TMP/stderr" || rc=$?
  [[ "$rc" != 0 ]] && grep -q 'review tier' "$TMP/stderr" \
    || fail "--to $to --tier review-astra-62: a review tier ran outside the policy walker: $(tail -3 "$TMP/stderr")"
done
REAL_PYTHON3="$(command -v python3)"
mkdir -p "$TMP/noyaml"
cat > "$TMP/noyaml/python3" <<SH
#!/usr/bin/env bash
for a in "\$@"; do [[ "\$a" != *tier-fallback-chain.py ]] || { echo 'tier-fallback-chain: pyyaml is required' >&2; exit 3; }; done
exec "$REAL_PYTHON3" "\$@"
SH
chmod +x "$TMP/noyaml/python3"
sed -E 's/^( +role: )(plan-review|cross-lab-review|validation)( *)$/\1"\2"  # quoted\3/' "$POLICY" > "$TMP/quoted-routing.yaml"
grep -q 'role: "plan-review"  # quoted' "$TMP/quoted-routing.yaml" || fail "fixture: quoting the review roles did not take"
rc=0; PATH="$TMP/noyaml:$PATH" CLAVAIN_ROUTING_POLICY="$TMP/quoted-routing.yaml" bash "$ROOT/scripts/dispatch.sh" \
  --tier review-astra-62 --producer-identity gpt-6.3-astra --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" \
  >"$TMP/stdout" 2>"$TMP/stderr" || rc=$?
[[ "$rc" != 0 ]] && grep -q 'producer_family_conflict' "$TMP/stderr" \
  || fail "legacy resolver: a quoted review role must still be checked: $(tail -3 "$TMP/stderr")"
python3 - "$POLICY" "$TMP/alias-routing.yaml" <<'PY3'
import sys, yaml
p = yaml.safe_load(open(sys.argv[1]))
p["dispatch"]["tiers"]["review-alias"] = {"role": "plan-review", "backend": "claude", "model": "opus", "reasoning_effort": "high"}
yaml.safe_dump(p, open(sys.argv[2], "w"))
PY3
rc=0; CLAVAIN_ROUTING_POLICY="$TMP/alias-routing.yaml" bash "$ROOT/scripts/dispatch.sh" --tier review-alias \
  --producer-identity gpt-6.3-astra --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" >"$TMP/stdout" 2>"$TMP/stderr" || rc=$?
[[ "$rc" == 0 ]] && grep -q -- '--model claude-opus-5-5' "$TMP/stdout" \
  || fail "tier review-alias: must launch the checked claude-opus-5-5, got $rc: $(grep -o -- '--model [^ ]*' "$TMP/stdout") $(tail -3 "$TMP/stderr")"

# 3. route-spawn review roles.
rc=0; spawn gpt-6.3-astra || rc=$?
[[ "$rc" == 0 ]] || fail "route-spawn: current ic should seat a plan reviewer, got $rc: $(tail -3 "$TMP/stderr")"
grep -q 'gpt-6.2-astra\|gpt-6.3-astra' "$TMP/stdout" && fail "route-spawn: seated an Astra reviewer on Astra work: $(cat "$TMP/stdout")"
rc=0; PATH="$TMP/oldic:$PATH" spawn gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] || fail "route-spawn: an old resolver seated $(cat "$TMP/stdout") on gpt-6.3-astra work"
grep -q 'not confirmed independent' "$TMP/stderr" || fail "route-spawn: refusal must say why: $(cat "$TMP/stderr")"

echo "PASS: every review entry point refuses a seat that is not independent of the producer"
