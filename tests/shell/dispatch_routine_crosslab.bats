#!/usr/bin/env bats
# routine-codex-crosslab (bead mk-yy3iu): the Sonnet cross-lab seat is for routine
# work only. dispatch.sh must refuse the profile for an elevated context and refuse
# the seat when it is requested without the profile. Uses real ic and --dry-run.
setup() {
    unset CLAVAIN_ROUTING_POLICY CLAVAIN_SELECTED_ROOT CLAVAIN_POLICY_PROFILE CLAVAIN_DECISION_CONTEXT
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$(mktemp -d)"
    command -v ic >/dev/null || skip "real ic required"
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$T/receipts"
    mkdir -p "$T/repo"
    git -C "$T/repo" init -q
    printf 'fixture prompt\n' > "$T/prompt"
    printf '{"reasons":[],"rationale":"routine"}\n' > "$T/routine.json"
    printf '{"reasons":["foundational-invariants"],"rationale":"foundational"}\n' > "$T/frontier.json"
    printf '{"reasons":["difficult-verification"],"rationale":"hard to verify"}\n' > "$T/hard.json"
    printf '{"reasons":["broad-consequences"],"investigation_active":true,"rationale":"investigating"}\n' > "$T/investigating.json"
    printf '{"reasons":[],"investigation_active":true,"rationale":"investigating only"}\n' > "$T/investigating-only.json"
    printf '{"rationale":"missing reasons"}\n' > "$T/missing.json"
    printf '{"reasons":null,"rationale":"null reasons"}\n' > "$T/nullreasons.json"
    printf '{"reasons":false,"rationale":"false reasons"}\n' > "$T/falsereasons.json"
    printf '{"reasons":[],"investigation_active":"false","rationale":"string flag"}\n' > "$T/stringflag.json"
    printf '{"reasons":[],"Reasons":["foundational-invariants"],"rationale":"case variant"}\n' > "$T/casevariant.json"
    printf 'null\n' > "$T/null.json"
    printf '{"reasons":[]}\n{"reasons":["foundational-invariants"]}\n' > "$T/twovalues.json"
}
teardown() { rm -rf "$T"; }
dispatch() {
    local ctx="$1"; shift
    bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --producer-identity codex/gpt-6.2-sol \
      --bead fixture-routine-crosslab --context-file "$T/$ctx.json" -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run "$@"
}

@test "routine context is accepted on the profile" {
    run dispatch routine --policy-profile routine-codex-crosslab
    [ "$status" -eq 0 ]
    [[ "$output" == *"claude-sonnet-5-5"* ]]
}

@test "a classification reason refuses the profile" {
    for ctx in frontier hard investigating; do
        run dispatch "$ctx" --policy-profile routine-codex-crosslab
        [ "$status" -eq 2 ]
        [[ "$output" == *"routine-codex-crosslab refused"* ]]
    done
}

@test "the profile refuses any role but cross-lab-review" {
    run bash "$ROOT/scripts/dispatch.sh" --role validation --policy-profile routine-codex-crosslab \
      --producer-identity codex/gpt-6.2-sol --bead fixture-routine-crosslab --context-file "$T/routine.json" \
      -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -eq 2 ]
    [[ "$output" == *"applies only to --role cross-lab-review"* ]]
}

@test "the profile refuses a missing context file" {
    run bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --policy-profile routine-codex-crosslab \
      --producer-identity codex/gpt-6.2-sol --bead fixture-routine-crosslab -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -eq 2 ]
    [[ "$output" == *"requires a decision context file"* ]]
}

@test "crosslab-sonnet without the profile is refused" {
    run dispatch routine --tier crosslab-sonnet
    [ "$status" -eq 2 ]
    [[ "$output" == *"crosslab-sonnet requires --policy-profile routine-codex-crosslab"* ]]
}

@test "an investigation-only context and malformed context shapes refuse the profile" {
    for ctx in investigating-only missing nullreasons falsereasons stringflag casevariant null twovalues; do
        run dispatch "$ctx" --policy-profile routine-codex-crosslab
        [ "$status" -eq 2 ]
        [[ "$output" == *"routine-codex-crosslab refused"* ]]
    done
}

@test "a non-Codex producer is refused on the profile" {
    run bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --producer-identity kimi-code/k3 \
      --bead fixture-routine-crosslab --context-file "$T/routine.json" --policy-profile routine-codex-crosslab \
      -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -eq 2 ]
    [[ "$output" == *"Codex (OpenAI) producers"* ]]
}

@test "resolved-child replay naming the seat without the profile is refused" {
    route='{"profile_ref":"crosslab-sonnet","producer_model":"gpt-6.2-sol"}'
    run dispatch frontier --resolved-route-json "$route"
    [ "$status" -eq 2 ]
    [[ "$output" == *"crosslab-sonnet requires --policy-profile routine-codex-crosslab"* ]]
    run dispatch frontier --resolved-profile-ref crosslab-sonnet
    [ "$status" -eq 2 ]
}

@test "multi-value or malformed replay JSON is refused" {
    two='{"profile_ref":"crosslab-opus"}{"profile_ref":"crosslab-sonnet"}'
    run dispatch routine --resolved-route-json "$two"
    [ "$status" -eq 2 ]
    [[ "$output" == *"exactly one JSON object"* ]]
    run dispatch routine --resolved-profile-json "$two"
    [ "$status" -eq 2 ]
    [[ "$output" == *"exactly one JSON object"* ]]
    run dispatch routine --resolved-route-json '{not json'
    [ "$status" -eq 2 ]
    [[ "$output" == *"exactly one JSON object"* ]]
}

# A shim python3 records every review-round-limit.py call, so the test can show
# that a refused routine-codex-crosslab call never reaches the gate that consumes
# the one-use decision, while an accepted call does (control).
round_limit_shim() {
    mkdir -p "$T/bin"
    real="$(command -v python3)"
    printf '#!/bin/sh\ncase "$1" in *review-round-limit.py) echo called >> "%s/limit-calls";; esac\nexec %s "$@"\n' "$T" "$real" > "$T/bin/python3"
    chmod +x "$T/bin/python3"
    export CLAVAIN_REVIEW_RECEIPT_DIR="$T/reviews"
}

@test "refused calls never reach the round-limit gate; an accepted call does" {
    round_limit_shim
    ctx="$T/replay-ctx.json"
    printf '{"reasons":["foundational-invariants"],"rationale":"elevated"}\n' > "$ctx"
    ic --json route dispatch --policy="$ROOT/config/routing.yaml" --role=cross-lab-review \
      --context-file="$ctx" --policy-profile=routine-codex-crosslab --producer-identity=codex/gpt-6.2-sol > "$T/elevated-route.json"
    for args in "frontier --policy-profile routine-codex-crosslab" \
        "routine --policy-profile routine-codex-crosslab --role-resolved --resolved-route-json $(jq -c . "$T/elevated-route.json")" \
        "routine --tier crosslab-sonnet"; do
        # shellcheck disable=SC2086
        PATH="$T/bin:$PATH" run dispatch $args
        [ "$status" -eq 2 ]
    done
    [ ! -e "$T/limit-calls" ]
    [ ! -e "$T/reviews/round-limits" ]
    PATH="$T/bin:$PATH" run dispatch routine --policy-profile routine-codex-crosslab
    [ "$status" -eq 0 ]
    [ -e "$T/limit-calls" ]
}

@test "a replay with missing or false reason fields is refused" {
    # Start from a routine receipt (both arrays empty) and show it passes, then
    # break one field at a time, so each refusal is caused by that field alone.
    base="$(ic --json route dispatch --policy="$ROOT/config/routing.yaml" --role=cross-lab-review \
      --context-file="$T/routine.json" --policy-profile=routine-codex-crosslab --producer-identity=codex/gpt-6.2-sol)"
    [ "$(jq -c '.classification_reasons' <<< "$base")" = '[]' ]
    [ "$(jq -c '.decision_context.reasons' <<< "$base")" = '[]' ]
    run dispatch routine --policy-profile routine-codex-crosslab --resolved-route-json "$(jq -c . <<< "$base")"
    [ "$status" -eq 0 ]
    for edit in 'del(.classification_reasons)' '.classification_reasons=false' \
        'del(.decision_context.reasons)' '.decision_context.reasons=false' \
        '.classification_reasons=["foundational-invariants"]' \
        '.decision_context.reasons=["foundational-invariants"]'; do
        route="$(jq -c "$edit" <<< "$base")"
        run dispatch routine --policy-profile routine-codex-crosslab --resolved-route-json "$route"
        [ "$status" -eq 2 ]
        [[ "$output" == *"replay must come from a routine-codex-crosslab route"* ]]
    done
}

# A tier whose declared fallback is the Sonnet seat reaches it without the seat
# being named on the command line. The first candidate is skipped (a usage-budget
# run cannot use a kimi seat), so the walker resolves the seat as a fallback.
probe_policy() {
    policy="$T/routing.yaml"
    python3 - "$ROOT/config/routing.yaml" "$policy" <<'PY'
import sys
s = open(sys.argv[1]).read()
marker = "    crosslab-sonnet:\n"
probe = ("    probe-fallback:\n      role: cross-lab-review\n      backend: kimi\n"
         "      model: kimi-k2\n      fallbacks: [crosslab-sonnet]\n")
assert marker in s
open(sys.argv[2], "w").write(s.replace(marker, probe + marker, 1))
PY
}
tier_walk() {
    CLAVAIN_ROUTING_POLICY="$policy" CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$T/events" "$@"
}

@test "the seat reached as a tier fallback is refused" {
    probe_policy
    tier_walk run bash "$ROOT/scripts/dispatch.sh" --tier probe-fallback -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -ne 0 ]
    [[ "$output" == *"crosslab-sonnet reached through a tier fallback requires"* ]]
}

# The resolved flag and exported profile are caller-declared: the walker also
# needs the route evidence a named seat needs, and admits the seat with it.
@test "a resolved tier fallback needs route evidence to reach the seat" {
    probe_policy
    route="$(ic --json route dispatch --policy="$ROOT/config/routing.yaml" --role=cross-lab-review \
      --context-file="$T/routine.json" --policy-profile=routine-codex-crosslab --producer-identity=codex/gpt-6.2-sol)"
    tier_walk run dispatch routine --policy-profile routine-codex-crosslab --role-resolved --tier probe-fallback
    [ "$status" -ne 0 ]
    [[ "$output" == *"must carry --resolved-route-json"* ]]
    elevated="$(jq -c '.classification_reasons=["foundational-invariants"]' <<< "$route")"
    tier_walk run dispatch routine --policy-profile routine-codex-crosslab --role-resolved --tier probe-fallback \
      --resolved-route-json "$elevated"
    [ "$status" -ne 0 ]
    tier_walk run dispatch routine --policy-profile routine-codex-crosslab --role-resolved --tier probe-fallback \
      --resolved-route-json "$(jq -c . <<< "$route")"
    [ "$status" -eq 0 ]
    [[ "$output" == *"claude-sonnet-5-5"* ]]
}

# A shim jq fails only the walker's tier-name lookup, so that lookup is shown to
# fail closed on its own (an empty name would otherwise pass both seat guards).
@test "a failed tier-name lookup stops the tier walk" {
    probe_policy
    mkdir -p "$T/bin"
    real="$(command -v jq)"
    printf '#!/bin/sh\ncase "$*" in *"strings | select(length > 0)"*) exit 1;; esac\nexec %s "$@"\n' "$real" > "$T/bin/jq"
    chmod +x "$T/bin/jq"
    PATH="$T/bin:$PATH" tier_walk run bash "$ROOT/scripts/dispatch.sh" --tier probe-fallback -C "$T/repo" \
      --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -ne 0 ]
    [[ "$output" == *"tier candidate has no readable tier name"* ]]
}

@test "a resolved child naming the seat without route evidence is refused" {
    for args in "--resolved-profile-ref crosslab-sonnet" \
        "--resolved-profile-json {\"profile_ref\":\"crosslab-sonnet\"}" \
        "--tier crosslab-sonnet"; do
        # shellcheck disable=SC2086
        run dispatch routine --policy-profile routine-codex-crosslab --role-resolved $args
        [ "$status" -eq 2 ]
        [[ "$output" == *"must carry --resolved-route-json"* ]]
    done
}

# A shim ic returns the real fresh resolution with only decision_context.reasons
# elevated, so the fresh-resolution check on that field is shown to fail alone.
@test "a fresh resolution with elevated decision_context reasons is refused" {
    mkdir -p "$T/bin"
    real="$(command -v ic)"
    printf '#!/bin/sh\nout="$(%s "$@")" || exit $?\ncase "$*" in *route*dispatch*) printf "%%s" "$out" | jq -c ".decision_context.reasons=[\\"foundational-invariants\\"]";; *) printf "%%s\\n" "$out";; esac\n' "$real" > "$T/bin/ic"
    chmod +x "$T/bin/ic"
    PATH="$T/bin:$PATH" run dispatch routine --policy-profile routine-codex-crosslab
    [ "$status" -eq 2 ]
    [[ "$output" == *"classified the context as elevated"* ]]
}

@test "a replay for a different producer is refused" {
    kimi="$(ic --json route dispatch --policy="$ROOT/config/routing.yaml" --role=cross-lab-review \
      --context-file="$T/routine.json" --policy-profile=routine-codex-crosslab --producer-identity=codex/gpt-6.2-sol |
      jq -c '.producer_model="kimi-k3" | .producer_identity="kimi-code/k3"')"
    run dispatch routine --policy-profile routine-codex-crosslab --resolved-route-json "$kimi"
    [ "$status" -eq 2 ]
    [[ "$output" == *"replay producer does not match"* ]]
}

@test "a replayed Sonnet route that carries elevated classification is refused" {
    ctx="$T/replay-ctx.json"
    printf '{"reasons":["foundational-invariants"],"rationale":"elevated"}\n' > "$ctx"
    ic --json route dispatch --policy="$ROOT/config/routing.yaml" --role=cross-lab-review \
      --context-file="$ctx" --policy-profile=routine-codex-crosslab --producer-identity=codex/gpt-6.2-sol > "$T/elevated-route.json"
    [ "$(jq -r .profile_ref "$T/elevated-route.json")" = crosslab-sonnet ]
    run dispatch routine --policy-profile routine-codex-crosslab --resolved-route-json "$(jq -c . "$T/elevated-route.json")"
    [ "$status" -eq 2 ]
    [[ "$output" == *"replay must come from a routine-codex-crosslab route"* ]]
}

@test "a replayed Sonnet route without the routine policy profile is refused" {
    run dispatch routine --policy-profile routine-codex-crosslab --resolved-route-json '{"profile_ref":"crosslab-sonnet"}'
    [ "$status" -eq 2 ]
    [[ "$output" == *"replay must come from a routine-codex-crosslab route"* ]]
}

# The walker refuses the seat after the round-limit gate would have claimed the
# one-use decision, so the tier chain is also checked before the gate.
@test "a refused tier fallback never reaches the round-limit gate" {
    probe_policy
    round_limit_shim
    PATH="$T/bin:$PATH" tier_walk run dispatch routine --policy-profile routine-codex-crosslab --role-resolved --tier probe-fallback
    [ "$status" -eq 2 ]
    [[ "$output" == *"must carry --resolved-route-json"* ]]
    [ ! -e "$T/limit-calls" ]
    [ ! -e "$T/reviews/round-limits" ]
}

@test "an exported profile alone does not select the seat" {
    CLAVAIN_POLICY_PROFILE=routine-codex-crosslab run dispatch routine
    [ "$status" -eq 2 ]
    [[ "$output" == *"requires an explicit --policy-profile flag"* ]]
    CLAVAIN_POLICY_PROFILE=routine-codex-crosslab run dispatch routine --policy-profile routine-codex-crosslab
    [ "$status" -eq 0 ]
    [[ "$output" == *"claude-sonnet-5-5"* ]]
}
