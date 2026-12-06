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
}
teardown() { rm -rf "$T"; }
dispatch() {
    local ctx="$1"; shift
    bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --producer-identity codex/gpt-6.2-sol \
      --bead mk-yy3iu --context-file "$T/$ctx.json" -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run "$@"
}

@test "routine context is accepted on the profile" {
    run dispatch routine --policy-profile routine-codex-crosslab
    [ "$status" -eq 0 ]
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
      --producer-identity codex/gpt-6.2-sol --bead mk-yy3iu --context-file "$T/routine.json" \
      -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -eq 2 ]
    [[ "$output" == *"applies only to --role cross-lab-review"* ]]
}

@test "the profile refuses a missing context file" {
    run bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --policy-profile routine-codex-crosslab \
      --producer-identity codex/gpt-6.2-sol --bead mk-yy3iu -C "$T/repo" --prompt-file "$T/prompt" -o "$T/out" --dry-run
    [ "$status" -eq 2 ]
    [[ "$output" == *"requires a decision context file"* ]]
}

@test "crosslab-sonnet without the profile is refused" {
    run dispatch routine --tier crosslab-sonnet
    [ "$status" -eq 2 ]
    [[ "$output" == *"crosslab-sonnet requires --policy-profile routine-codex-crosslab"* ]]
}
