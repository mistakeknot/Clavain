#!/usr/bin/env bats

setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DISPATCH="$ROOT/scripts/dispatch.sh"
    T="$BATS_TEST_TMPDIR"
    mkdir -p "$T/bin" "$T/home" "$T/repo/.clavain/decisions"
    printf '*\n!.gitignore\n' > "$T/repo/.clavain/decisions/.gitignore"
    git -C "$T/repo" init -q
    git -C "$T/repo" add .clavain/decisions/.gitignore
    git -C "$T/repo" -c user.name=fixture -c user.email=fixture@example.invalid commit -qm base
    BASE="$(git -C "$T/repo" rev-parse HEAD)"
    git -C "$T/repo" -c user.name=fixture -c user.email=fixture@example.invalid commit -qm head --allow-empty
    HEAD_SHA="$(git -C "$T/repo" rev-parse HEAD)"
    printf 'Fixture review\n' > "$T/prompt"
    POLICY_HASH="$(sha256sum "$ROOT/config/routing.yaml" | cut -d' ' -f1)"
    export T HOME="$T/home" PATH="$T/bin:$PATH" XDG_STATE_HOME="$T/state"
    export CLAVAIN_REVIEW_RECEIPT_DIR="$T/reviews" CLAVAIN_DISPATCH_RECEIPT_FILE="$T/run.jsonl"
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    unset CLAVAIN_BEAD_ID CLAVAIN_DECISION_CONTEXT CLAVAIN_ROUTING_POLICY CLAVAIN_ROUTING_PRECHECK
    unset CLAVAIN_REQUIRE_USAGE CLAVAIN_REVIEW_EVENTS CLAVAIN_TOKEN_BUDGET BB_CLI BB_THREAD_ID BB_PROJECT_ID BB_ENVIRONMENT_ID
    unset ANTHROPIC_AUTH_TOKEN CODEX_POOL_AUTH_TOKEN BB_ACCOUNT_POOL_PARENT_TOKEN CLAUDE_CODE_MESSAGING_TOKEN
    ROUTE="$(jq -cn --arg hash "$POLICY_HASH" '{
        policy_hash:$hash, profile_ref:"fixture", producer_model:"gpt-6.2-sol",
        validator_relationship:"different-lab",
        profile:{backend:"claude",model:"claude-opus-5-5",reasoning_effort:"medium"}
    }')"
    export ROUTE
    cat > "$T/bin/ic" <<'FAKE'
#!/bin/bash
if [[ "$*" == *'route dispatch'* ]]; then
    printf 'route\n' >> "$T/routes"
    printf '%s\n' "$ROUTE"
elif [[ "$*" == version ]]; then
    printf 'fixture-ic\n'
fi
FAKE
    cat > "$T/bin/claude" <<'FAKE'
#!/bin/bash
[[ "${1:-}" != --help ]] || { echo --tools; exit 0; }
cat > /dev/null
printf 'launch\n' >> "$T/launches"
for lock in "$CLAVAIN_REVIEW_RECEIPT_DIR"/dispatch-locks/*.lock; do
    for descriptor in /dev/fd/*; do
        if [[ "$descriptor" -ef "$lock" ]]; then
            echo 'provider inherited a review lock' >&2
            exit 98
        fi
    done
done
if [[ "${LIMIT_PRIMARY:-0}" == 1 && " $* " == *' --model claude-opus-5-5 '* ]]; then
    jq -cn --arg text "You've hit your weekly limit" \
        '{type:"assistant",error:"rate_limit",message:{content:[{type:"text",text:$text}]}}'
    exit 1
fi
if [[ "${BLOCK_PROVIDER:-0}" == 1 ]]; then
    # Announce admission only after the seat has started. The timeout also
    # makes a failed fixture self-cleaning.
    printf 'ready\n' > "$T/ready"
    for ((i=0; i<400; i++)); do
        [[ ! -e "$T/release" ]] || break
        sleep .05
    done
    [[ -e "$T/release" ]] || exit 99
fi
[[ "${FAIL_PROVIDER:-0}" != 1 ]] || exit 7
jq -cn --arg body $'Fixture finding\n\nVERDICT: FAIL' \
    '{type:"result",subtype:"success",is_error:false,result:$body}'
FAKE
    chmod +x "$T/bin/ic" "$T/bin/claude"
}

teardown() {
    touch "$T/release"
    if [[ -n "${owner:-}" ]]; then wait "$owner" || true; fi
}

dispatch() {
    local role="$1" bead="$2" output_file="$3"
    shift 3
    local -a args=("$DISPATCH" --role "$role" --bead "$bead" --producer-identity gpt-6.2-sol
        -C "$T/repo" --no-tools --prompt-file "$T/prompt" -o "$T/$output_file" "$@")
    if [[ "${EXEC_DISPATCH:-0}" == 1 ]]; then exec bash "${args[@]}"; fi
    bash "${args[@]}"
}

resolved() {
    dispatch "$@" --role-resolved --resolved-profile-ref fixture --resolved-route-json "$ROUTE" \
        --to claude --model claude-opus-5-5 --reasoning-effort medium
}

wait_for_seat() {
    local i
    for ((i=0; i<200; i++)); do
        [[ ! -e "$T/ready" ]] || return 0
        kill -0 "$owner" 2>/dev/null || break
        sleep .05
    done
    cat "$T/owner.log" >&2
    return 1
}

@test "duplicate exits before routing or receipt writes and the same tuple can run after completion" {
    BLOCK_PROVIDER=1 dispatch cross-lab-review fixture-1 owner --round-head "$HEAD_SHA" >"$T/owner.log" 2>&1 &
    owner=$!
    wait_for_seat
    printf 'preserve body\n' > "$T/duplicate"
    printf 'preserve sidecar\n' > "$T/duplicate.verdict"
    for i in {1..4}; do
        run dispatch cross-lab-review fixture-1 duplicate --round-head "$HEAD_SHA"
        [ "$status" = 27 ]
        [[ "$output" == *"duplicate review"* && "$output" == *fixture-1* &&
           "$output" == *cross-lab-review* && "$output" == *"$HEAD_SHA"* ]]
    done
    [ "$(cat "$T/duplicate")" = 'preserve body' ]
    [ "$(cat "$T/duplicate.verdict")" = 'preserve sidecar' ]
    [ "$(wc -l < "$T/routes")" = 1 ]
    [ "$(wc -l < "$T/launches")" = 1 ]
    [ ! -e "$CLAVAIN_DISPATCH_RECEIPT_FILE" ]

    touch "$T/release"
    wait "$owner"
    owner=""
    jq -se 'length == 1 and .[0].verdict_class == "FAIL"' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
    run dispatch cross-lab-review fixture-1 retry --round-head "$HEAD_SHA"
    [ "$status" = 0 ]
    jq -se 'length == 2 and all(.[]; .verdict_class == "FAIL")' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "PR head and head-only forms share admission, including resolved invocations" {
    BLOCK_PROVIDER=1 resolved cross-lab-review fixture-1 owner \
        --repo example/repo --repo-id R_fixture --pr 1 --head "$HEAD_SHA" --base "$BASE" >"$T/owner.log" 2>&1 &
    owner=$!
    wait_for_seat
    run dispatch cross-lab-review fixture-1 duplicate --round-head "$HEAD_SHA"
    [ "$status" = 27 ]
    [ ! -e "$T/duplicate" ]
    [ ! -e "$T/routes" ]
    touch "$T/release"
    wait "$owner"
    owner=""
    jq -e '.verdict == "BLOCK"' "$CLAVAIN_REVIEW_RECEIPT_DIR/example__repo/1-$HEAD_SHA.json"
}

@test "a change to the bead, role, or head admits a separate review" {
    BLOCK_PROVIDER=1 dispatch validation fixture-1 owner --review-head "$HEAD_SHA" >"$T/owner.log" 2>&1 &
    owner=$!
    wait_for_seat
    run resolved validation fixture-1 duplicate --round-head "$HEAD_SHA"
    [ "$status" = 27 ]
    run dispatch validation fixture-2 other-bead --review-head "$HEAD_SHA"
    [ "$status" = 0 ]
    run dispatch plan-review fixture-1 other-role --review-head "$HEAD_SHA"
    [ "$status" = 0 ]
    run dispatch validation fixture-1 other-head --review-head "$BASE"
    [ "$status" = 0 ]
    [ "$(wc -l < "$T/launches")" = 4 ]
}

@test "provider failure releases the tuple for a subsequent call" {
    FAIL_PROVIDER=1 run dispatch plan-review fixture-1 failed --round-head "$HEAD_SHA"
    [ "$status" = 7 ]
    run dispatch plan-review fixture-1 retry --round-head "$HEAD_SHA"
    [ "$status" = 0 ]
}

@test "capacity fallback retains admission for the whole dispatch" {
    ROUTE="$(jq -c '.fallback_chain = [{
        profile_ref:"fixture-fallback",
        profile:{backend:"claude",model:"claude-sonnet-5-5",reasoning_effort:"medium"}
    }]' <<< "$ROUTE")"
    LIMIT_PRIMARY=1 BLOCK_PROVIDER=1 dispatch validation fixture-1 owner \
        --review-head "$HEAD_SHA" >"$T/owner.log" 2>&1 &
    owner=$!
    wait_for_seat
    [ "$(wc -l < "$T/launches")" = 2 ]
    run dispatch validation fixture-1 duplicate --review-head "$HEAD_SHA"
    [ "$status" = 27 ]
    [ "$(wc -l < "$T/routes")" = 1 ]
    touch "$T/release"
    wait "$owner"
    owner=""
    jq -se 'length == 2 and (map(select(.verdict_class == "FAIL")) | length == 1)' \
        "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "unsafe lock storage fails before routing or recording a receipt" {
    mkdir -p "$CLAVAIN_REVIEW_RECEIPT_DIR" "$T/other"
    ln -s "$T/other" "$CLAVAIN_REVIEW_RECEIPT_DIR/dispatch-locks"
    run dispatch validation fixture-1 refused --review-head "$HEAD_SHA"
    [ "$status" = 1 ]
    [[ "$output" == *"cannot prepare review lock"* ]]
    [ ! -e "$T/routes" ]
    [ ! -e "$T/launches" ]
    [ ! -e "$CLAVAIN_DISPATCH_RECEIPT_FILE" ]
}

@test "terminating a resolved dispatch releases the tuple without a failed review verdict" {
    BLOCK_PROVIDER=1 EXEC_DISPATCH=1 resolved validation fixture-1 owner \
        --review-head "$HEAD_SHA" >"$T/owner.log" 2>&1 &
    owner=$!
    wait_for_seat
    kill -TERM "$owner"
    touch "$T/release"
    local rc=0
    wait "$owner" || rc=$?
    owner=""
    [ "$rc" = 143 ]
    jq -se 'length == 1 and .[0].verdict_class != "FAIL"' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
    run dispatch validation fixture-1 retry --review-head "$HEAD_SHA"
    [ "$status" = 0 ]
}
