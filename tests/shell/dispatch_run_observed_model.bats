#!/usr/bin/env bats

setup() {
    load test_helper
    source "$BATS_TEST_DIRNAME/../../scripts/lib-dispatch-audit.sh"
    T="$(mktemp -d)"
    export CODEX_HOME="$T/codex"
    mkdir -p "$CODEX_HOME/sessions/2026/11/06"
    ROLE=validation ENGINE=codex MODEL=gpt-6.2-sol
    OUTPUT="$T/out" PROVIDER_EVENTS="$T/events" DISPATCH_RESULT_READY=true
    ATTEMPT_ID=attempt-1 VIA=
    TID=01a0f12b-4441-7732-b494-da5347122cea
    printf '{"type":"thread.started","thread_id":"%s"}\n' "$TID" > "$PROVIDER_EVENTS"
}
teardown() { rm -rf "$T"; }
rollout() {
    printf '{"type":"session_meta","payload":{"id":"%s"}}\n{"type":"turn_context","payload":{"model":"%s","effort":"high"}}\n{"type":"response_item","payload":{"type":"message","role":"assistant"}}\n' "$TID" "$1" > "$CODEX_HOME/sessions/2026/11/06/rollout-test-$TID.jsonl"
}
@test "JSONL receipt records the answering model and its own provider thread" {
    rollout gpt-6.2-sol
    run _build_dispatch_run_receipt 0
    [ "$status" -eq 0 ]
    [ "$(jq -r .observed_model <<< "$output")" = gpt-6.2-sol ]
    [ "$(jq -r .observed_thread_id <<< "$output")" = "$TID" ]
    [ "$(jq -r .observed_model_matches_requested <<< "$output")" = true ]
}
@test "JSONL receipt preserves a different answering model on failure" {
    rollout gpt-6.2-astra
    run _build_dispatch_run_receipt 1
    [ "$(jq -r .model <<< "$output")" = gpt-6.2-sol ]
    [ "$(jq -r .observed_model <<< "$output")" = gpt-6.2-astra ]
    [ "$(jq -r .observed_model_matches_requested <<< "$output")" = false ]
}
@test "JSONL receipt never uses another latest rollout when its own is missing" {
    rollout gpt-6.2-astra
    OTHER=01a0f12b-4441-7732-b494-da5347122ceb
    sed "s/$TID/$OTHER/g" "$CODEX_HOME/sessions/2026/11/06/rollout-test-$TID.jsonl" > "$CODEX_HOME/sessions/2026/11/06/rollout-test-$OTHER.jsonl"
    rm "$CODEX_HOME/sessions/2026/11/06/rollout-test-$TID.jsonl"
    run _build_dispatch_run_receipt 0
    [ "$(jq -r .observed_model <<< "$output")" = unknown ]
    [ "$(jq -r .observed_model_matches_requested <<< "$output")" = null ]
    [[ "$(jq -r .observed_reason <<< "$output")" == *"no session rollout for thread $TID"* ]]
}

claude_events() {  # claude_events MODEL...: one whole session, each model writing one message
    local m n=0
    {
        printf '{"type":"system","subtype":"init","session_id":"%s"}\n' "$TID"
        for m in "$@"; do
            n=$((n + 1))
            printf '{"type":"assistant","message":{"id":"msg_%s","type":"message","role":"assistant","model":"%s","content":[{"type":"text","text":"done"}]},"parent_tool_use_id":null,"session_id":"%s"}\n' "$n" "$m" "$TID"
        done
        printf '{"type":"result","subtype":"success","is_error":false,"result":"done","session_id":"%s"}\n' "$TID"
    } > "$PROVIDER_EVENTS"
}
@test "JSONL receipt records the answering model of a direct Claude run" {
    ENGINE=claude MODEL=claude-opus-5-6
    claude_events claude-opus-5-6
    DISPATCH_CLAUDE_SESSION="$TID"
    _dispatch_observe_claude
    run _build_dispatch_run_receipt 0
    [ "$status" -eq 0 ]
    [ "$(jq -r .observed_model <<< "$output")" = claude-opus-5-6 ]
    [ "$(jq -r .observed_source <<< "$output")" = claude-stream-events ]
    [ "$(jq -r .observed_model_matches_requested <<< "$output")" = true ]
}
@test "JSONL receipt shows when Claude handed the request to another model" {
    ENGINE=claude MODEL=claude-opus-5-6
    claude_events claude-opus-5-6 claude-opus-5-5
    DISPATCH_CLAUDE_SESSION="$TID"
    _dispatch_observe_claude
    run _build_dispatch_run_receipt 0
    [ "$(jq -r .model <<< "$output")" = claude-opus-5-6 ]
    [ "$(jq -r .observed_model <<< "$output")" = claude-opus-5-5 ]
    [ "$(jq -r .observed_model_matches_requested <<< "$output")" = false ]
}
@test "JSONL receipt makes no claim for a Claude run through bb" {
    ENGINE=claude MODEL=claude-opus-5-6 VIA=bb
    claude_events claude-opus-5-6
    DISPATCH_CLAUDE_SESSION="$TID"
    _dispatch_observe_claude
    run _build_dispatch_run_receipt 0
    [ "$(jq -r .observed_model <<< "$output")" = unknown ]
    [ "$(jq -r .observed_model_matches_requested <<< "$output")" = null ]
}

# Both receipts of an attempt: the run receipt, then the role audit receipt.
claude_receipts() {
    _build_dispatch_run_receipt 0 | jq -r '"\(.observed_model) \(.observed_model_matches_requested) \(.observed_reason // "-")"'
    REASONING_EFFORT=high SERVICE_TIER=standard SANDBOX=read-only DISPATCH_SESSION_ID=s DISPATCH_ID=d-1 CHECKOUT_BEFORE= WORKDIR="$T" \
        _role_audit_context completed 0 success | jq -r '.execution | "\(.observed_model) \(.observed_model_matches_requested) \(.observed_reason // "-")"'
}
@test "every receipt reports the one observation made when the Claude run ended" {
    ENGINE=claude MODEL=claude-opus-5-6 DISPATCH_CLAUDE_SESSION="$TID"
    claude_events claude-opus-5-5
    _dispatch_observe_claude
    claude_events claude-opus-5-6   # the file is replaced after the run
    run claude_receipts
    [ "${#lines[@]}" -eq 2 ]
    [ "${lines[0]}" = "claude-opus-5-5 false -" ]
    [ "${lines[1]}" = "claude-opus-5-5 false -" ]
    rm "$PROVIDER_EVENTS"
    run claude_receipts
    [ "${lines[1]}" = "claude-opus-5-5 false -" ]
}
@test "events of another Claude session are not credited to this attempt" {
    ENGINE=claude MODEL=claude-opus-5-6
    claude_events claude-opus-5-6
    DISPATCH_CLAUDE_SESSION=01a0f12b-4441-7732-b494-da5347122ceb
    _dispatch_observe_claude
    run claude_receipts
    [[ "${lines[0]}" == "unknown null "*"not from the session"* ]]
    [[ "${lines[1]}" == "unknown null "*"not from the session"* ]]
    DISPATCH_CLAUDE_SESSION=
    _dispatch_observe_claude
    run claude_receipts
    [[ "${lines[0]}" == "unknown null "*"no session of its own"* ]]
}
@test "a Claude run whose events were not fully recorded is unknown" {
    ENGINE=claude MODEL=claude-opus-5-6 DISPATCH_CLAUDE_SESSION="$TID"
    DISPATCH_CLAUDE_CAPTURE_FAILURE="recording the provider events or the answer failed"
    claude_events claude-opus-5-6
    _dispatch_observe_claude
    run claude_receipts
    [ "${lines[0]}" = "unknown null recording the provider events or the answer failed" ]
    [ "${lines[1]}" = "unknown null recording the provider events or the answer failed" ]
}
@test "a Claude run that was never observed claims nothing" {
    ENGINE=claude MODEL=claude-opus-5-6 DISPATCH_CLAUDE_SESSION="$TID"
    claude_events claude-opus-5-6
    run claude_receipts
    [ "${lines[0]}" = "unknown null observed-model capture failed" ]
    [ "${lines[1]}" = "unknown null observed-model capture failed" ]
}
@test "a usage-required Claude run never reports events left by another run" {
    ENGINE=claude MODEL=claude-opus-5-6 DISPATCH_CLAUDE_SESSION="$TID"
    claude_events claude-opus-5-6
    export CLAVAIN_REQUIRE_USAGE=1
    DISPATCH_CLAUDE_OBSERVATION='{"observed_model":"claude-opus-5-6"}'
    _dispatch_observe_claude
    [ -z "$DISPATCH_CLAUDE_OBSERVATION" ]
    run claude_receipts
    [[ "${lines[0]}" == "unknown null "* ]]
    [[ "${lines[1]}" == "null null "* ]]   # the audit receipt makes no claim at all
}
