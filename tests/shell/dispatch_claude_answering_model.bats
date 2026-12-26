#!/usr/bin/env bats
# A provider can answer with another model or effort than the one asked for. A
# claude review counts only when its session proves the selected model at the
# selected effort: anything else is an error verdict, one launch and no walk.

setup() {
    ROOT="$BATS_TEST_DIRNAME/../.."
    DISPATCH="$ROOT/scripts/dispatch.sh"
    T="$BATS_TEST_TMPDIR"
    mkdir -p "$T/bin" "$T/repo"
    git -C "$T/repo" init -q
    git -C "$T/repo" -c user.name=Test -c user.email=test@example.test commit --allow-empty -qm base
    POLICY_HASH="$(sha256sum "$ROOT/config/routing.yaml" | cut -d' ' -f1)"
    export FIXTURE_DIR="$T" CLAUDE_CONFIG_DIR="$T/claude-config" XDG_STATE_HOME="$T/state"
    export RECORD_CLAUDE_SESSION="$ROOT/tests/fixtures/claude-session/record.sh"
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$T/receipts.jsonl" CLAVAIN_DISPATCH_FAILURE_FILE="$T/failure.class"
    unset CLAVAIN_BEAD_ID CLAVAIN_REQUIRE_USAGE CLAVAIN_REVIEW_EVENTS CLAVAIN_ROUTING_POLICY CLAVAIN_DISPATCH_ID \
        BB_THREAD_ID BB_SERVER_URL ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL CODEX_POOL_AUTH_TOKEN \
        CLAUDE_CODE_EFFORT_LEVEL FAKE_ANSWER_MODEL FAKE_ANSWER_EFFORT FAKE_ANSWER_NONE
    cat > "$T/bin/ic" <<'SH'
#!/usr/bin/env bash
case "$*" in
  *"route list"*) echo '[]' ;;
  *"route identity"*)
    for a in "$@"; do [[ "$a" != --model=* ]] || jq -cn --arg m "${a#--model=}" '{model_identity:$m}'; done ;;
  *"route capabilities"*) echo '{"capabilities":["dispatch_models","role_effort_minimums"]}' ;;
  *"route dispatch"*) cat "$FIXTURE_DIR/route.json" ;;
  *"route record"*) exit 0 ;;
  *) exit 3 ;;
esac
SH
    cat > "$T/bin/claude" <<'SH'
#!/usr/bin/env bash
cat > /dev/null
printf '%s\n' "$*" >> "$FIXTURE_DIR/launches"
"$RECORD_CLAUDE_SESSION" "$@"
printf '%s\n' '{"type":"result","subtype":"success","is_error":false,"result":"VERDICT: PASS","usage":{"input_tokens":1,"output_tokens":1}}'
SH
    chmod +x "$T"/bin/*
    export PATH="$T/bin:$PATH"
}

review() { # <role> [dispatch args...]
    run bash "$DISPATCH" --role "$1" --role-resolved --to claude --model claude-opus-5-6 \
        --resolved-route-json "{\"policy_hash\":\"$POLICY_HASH\"}" -C "$T/repo" -o "$T/out.md" "${@:2}" "Review this."
}

launches() { wc -l < "$T/launches" | tr -d ' '; }

refused() { # the run failed, once, for this reason; && because "refused || ..." turns errexit off
    [ "$status" -ne 0 ] &&
    [ "$(launches)" -eq 1 ] &&
    [[ "$output" == *"this review does not count"* ]] &&
    grep -q '^STATUS: error' "$T/out.md.verdict" &&
    grep -q 'reviewer_identity_unproven' "$T/out.md.verdict" &&
    # The reviewer wrote PASS, but the receipt must not carry a verdict.
    jq -se 'map(select(.kind == "dispatch-run-receipt")) | last | .outcome == "failed" and (has("verdict_class") | not)' "$T/receipts.jsonl"
}

# The ledger needs one session with complete usage, so this fake streams it and
# takes only the session record from the shared recorder.
measured_claude() {
    cat > "$T/bin/claude" <<'SH'
#!/usr/bin/env bash
cat > /dev/null
printf '%s\n' "$*" >> "$FIXTURE_DIR/launches"
"$RECORD_CLAUDE_SESSION" "$@" > /dev/null
while [[ $# -gt 0 && "$1" != --session-id ]]; do shift; done
jq -cn --arg s "$2" '"claude-opus-5-6" as $m
  | {input_tokens:10,cache_read_input_tokens:0,cache_creation_input_tokens:0,output_tokens:1} as $u
  | {id:"msg1",role:"assistant",model:$m,usage:$u,content:[{type:"text",text:"VERDICT: PASS"}]} as $msg
  | def partial: {type:"stream_event",session_id:$s,event:.};
    {type:"system",subtype:"init",session_id:$s,model:$m},
    ({type:"message_start",message:($msg + {content:[]})},
     {type:"content_block_start",index:0,content_block:{type:"text",text:""}},
     {type:"content_block_delta",index:0,delta:{type:"text_delta",text:"VERDICT: PASS"}} | partial),
    {type:"assistant",session_id:$s,message:$msg},
    ({type:"content_block_stop",index:0}, {type:"message_delta",usage:{output_tokens:1}}, {type:"message_stop"} | partial),
    {type:"result",subtype:"success",is_error:false,session_id:$s,result:"VERDICT: PASS",
     usage:$u,
     modelUsage:{($m):{inputTokens:10,cacheReadInputTokens:0,cacheCreationInputTokens:0,outputTokens:1}}}'
SH
}

@test "each claude review role counts when the selected model and effort answered" {
    for role in plan-review validation cross-lab-review; do
        rm -f "$T/launches"
        review "$role" --reasoning-effort high
        [ "$status" -eq 0 ] || { echo "$role: $output"; false; }
        [ "$(launches)" -eq 1 ]
        jq -se 'map(select(.kind == "dispatch-run-receipt")) | last | .verdict_class == "PASS"' "$T/receipts.jsonl"
        jq -se 'any(.[]; [.. | objects | select(.observed_model? == "claude-opus-5-6" and .observed_effort? == "high" and .observed_model_matches_requested? == true)] | length > 0)' \
            "$T/receipts.jsonl"
    done
}

@test "each claude review role is refused when another model answered" {
    export FAKE_ANSWER_MODEL=claude-opus-5-5
    for role in plan-review validation cross-lab-review; do
        rm -f "$T/launches"
        review "$role" --reasoning-effort high
        refused || { echo "$role: $output"; false; }
        [[ "$output" == *"selected claude-opus-5-6 at high, answered by claude-opus-5-5 at high"* ]]
    done
}

@test "a claude review is refused when it ran at another effort" {
    export FAKE_ANSWER_EFFORT=medium
    review validation --reasoning-effort high
    refused
    [ "$(cat "$T/failure.class")" = reviewer_identity_unproven ]
    [[ "$output" == *"answered by claude-opus-5-6 at medium"* ]]
}

@test "a claude review is refused when the effort is not recorded" {
    export FAKE_ANSWER_EFFORT=none
    review validation --reasoning-effort high
    refused
}

@test "a claude review is refused when the session left no record" {
    export FAKE_ANSWER_NONE=1
    review validation --reasoning-effort high
    refused
}

@test "a claude review with no stated effort is refused" {
    review validation
    refused
    [[ "$output" == *"at no stated effort"* ]]
}

@test "a failed claude review by another model keeps its failure but casts no verdict" {
    cat > "$T/bin/claude" <<'SH'
#!/usr/bin/env bash
cat > /dev/null
printf '%s\n' "$*" >> "$FIXTURE_DIR/launches"
FAKE_ANSWER_TEXT="VERDICT: FAIL" "$RECORD_CLAUDE_SESSION" "$@"
printf '%s\n' '{"type":"result","subtype":"success","is_error":false,"result":"VERDICT: FAIL"}'
exit 7
SH
    # Three failed rounds as the review-round limit reads them.
    rounds() {
        rm -f "$T/receipts.jsonl" "$T/ledger.jsonl"
        review validation --reasoning-effort high
        [ "$status" -ne 0 ]
        cp "$T/failure.class" "$T/class-$1"
        jq -c 'select(.kind == "dispatch-run-receipt")' "$T/receipts.jsonl" > "$T/receipt-$1"
        [ "$(wc -l < "$T/receipt-$1")" -eq 1 ]
        for n in 1 2 3; do
            jq -c --arg n "$n" '.bead_id = "bead-1" | .dispatch_id = "d" + $n | .attempt_id = "a" + $n' "$T/receipt-$1"
        done > "$T/ledger.jsonl"
        mkdir -p "$T/reviews"
        run python3 "$ROOT/scripts/review-round-limit.py" bead-1 "$T/ledger.jsonl" "$T/reviews" --check-only
    }
    # The selected model's failed reviews count, which shows the check below can fail.
    rounds selected
    [ "$status" -eq 25 ] || { cat "$T/receipt-selected"; echo "$output"; false; }
    export FAKE_ANSWER_MODEL=claude-opus-5-5
    rounds other
    [ "$status" -eq 0 ] || { cat "$T/receipt-other"; echo "$output"; false; }
    jq -e 'has("verdict_class") | not' "$T/receipt-other"
    cmp "$T/class-selected" "$T/class-other"
}

@test "a refused claude review never walks to the next profile" {
    jq -n --arg policy "$POLICY_HASH" '
      def p($m): {backend:"claude",model:$m,model_identity:$m,reasoning_effort:"high"};
      {policy_hash:$policy, profile_ref:"primary", profile:p("claude-opus-5-6"),
       fallback_chain:[{profile_ref:"fallback",profile:p("claude-sonnet-5-5")}]}' > "$T/route.json"
    export FAKE_ANSWER_MODEL=claude-opus-5-5
    run bash "$DISPATCH" --role plan-review --producer-identity gpt-6.3-astra \
        -C "$T/repo" -o "$T/out.md" "Review this."
    refused
    [[ "$output" == *"'primary' failed with terminal class 'reviewer_identity_unproven'; fallback suppressed"* ]]
    [[ "$(cat "$T/launches")" == *"--model claude-opus-5-6"* ]]
}

@test "a measured claude review is judged on the same evidence" {
    measured_claude
    export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_TOKEN_BUDGET=100000
    CLAVAIN_REVIEW_EVENTS="$T/usage-1.jsonl" review validation --reasoning-effort high
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [ "$(launches)" -eq 1 ]
    rm -f "$T/launches"
    CLAVAIN_REVIEW_EVENTS="$T/usage-2.jsonl" FAKE_ANSWER_EFFORT=medium review validation --reasoning-effort high
    refused
    [[ "$output" == *"answered by claude-opus-5-6 at medium"* ]]
}

@test "a claude review is refused when its result is not the last recorded answer" {
    # The record says FAIL, the saved result says PASS.
    export FAKE_ANSWER_TEXT="VERDICT: FAIL"
    for role in plan-review validation cross-lab-review; do
        rm -f "$T/launches"
        review "$role" --reasoning-effort high
        refused || { echo "$role: $output"; false; }
        [[ "$output" == *"not the text of the last recorded answer"* ]] || { echo "$role: $output"; false; }
    done
}

@test "a claude review runs with automatic model switching off and no effort override" {
    cat > "$T/bin/switches" <<'SH'
#!/usr/bin/env bash
printf '%s %s %s\n' "${CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK-unset}" \
    "${CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK-unset}" "${CLAUDE_CODE_EFFORT_LEVEL-unset}" >> "$FIXTURE_DIR/switches"
SH
    chmod +x "$T/bin/switches"
    sed -i '2i switches' "$T/bin/claude"
    export CLAUDE_CODE_EFFORT_LEVEL=low CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK=0
    for role in plan-review validation cross-lab-review; do
        rm -f "$T/launches" "$T/switches"
        review "$role" --reasoning-effort high
        [ "$status" -eq 0 ] || { echo "$role: $output"; false; }
        [ "$(cat "$T/switches")" = "1 1 unset" ] || { cat "$T/switches"; false; }
    done
    # Other roles keep the caller's own settings.
    rm -f "$T/switches"
    review one-shot-author --reasoning-effort high
    [ "$status" -eq 0 ]
    [ "$(cat "$T/switches")" = "0 unset low" ] || { cat "$T/switches"; false; }
}

@test "a measured claude review also runs with automatic model switching off" {
    measured_claude
    sed -i '2i printf "%s %s %s" "$CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK" "$CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK" "${CLAUDE_CODE_EFFORT_LEVEL-unset}" > "$FIXTURE_DIR/switches"' "$T/bin/claude"
    export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_TOKEN_BUDGET=100000 CLAUDE_CODE_EFFORT_LEVEL=low
    CLAVAIN_REVIEW_EVENTS="$T/usage.jsonl" review validation --reasoning-effort high
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [ "$(cat "$T/switches")" = "1 1 unset" ]
}

@test "each claude launch gets its own session id" {
    review validation --reasoning-effort high
    review validation --reasoning-effort high
    [ "$(grep -oE -e '--session-id [0-9a-f-]{36}' "$T/launches" | sort -u | wc -l)" -eq 2 ]
}

@test "a caller cannot choose the session a claude review runs in" {
    for arg in --session-id=11111111-2222-4333-8444-555555555555 --resume=11111111-2222-4333-8444-555555555555 --continue; do
        rm -f "$T/launches"
        review validation --reasoning-effort high "$arg"
        [ "$status" -eq 0 ] || { echo "$output"; false; }
        [ "$(launches)" -eq 1 ]
        [ "$(grep -oE -e '--session-id [0-9a-f-]{36}' "$T/launches" | wc -l)" -eq 1 ]
        ! grep -qE -e '11111111-2222|--resume|--continue' "$T/launches" || { cat "$T/launches"; false; }
    done
}

@test "a claude review that failed keeps the model and effort it was seen to use" {
    cat > "$T/bin/claude" <<'SH'
#!/usr/bin/env bash
cat > /dev/null
printf '%s\n' "$*" >> "$FIXTURE_DIR/launches"
FAKE_ANSWER_EFFORT=medium "$RECORD_CLAUDE_SESSION" "$@"
printf '%s\n' '{"type":"result","subtype":"error_during_execution","is_error":true,"result":"VERDICT: PASS"}'
exit 1
SH
    for role in plan-review validation cross-lab-review; do
        rm -f "$T/launches"
        review "$role" --reasoning-effort high
        [ "$status" -ne 0 ]
        jq -se 'map(select(.kind == "dispatch-run-receipt")) | last
          | .outcome == "failed" and .observed_model == "claude-opus-5-6" and .observed_effort == "medium"
            and .observed_effort_matches_requested == false and (has("verdict_class") | not)' "$T/receipts.jsonl" \
            || { tail -n 1 "$T/receipts.jsonl"; false; }
    done
}

@test "a role that is not a review records the answering model and is not refused" {
    export FAKE_ANSWER_MODEL=claude-opus-5-5
    review one-shot-author --reasoning-effort high
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [[ "$output" != *"does not count"* ]]
    [[ "$(cat "$T/launches")" != *Agent* ]]
    jq -se 'any(.[]; [.. | objects | select(.observed_model? == "claude-opus-5-5" and .observed_model_matches_requested? == false)] | length > 0)' \
        "$T/receipts.jsonl"
}

@test "a claude review may not start helpers" {
    review validation --reasoning-effort high
    [ "$status" -eq 0 ]
    [[ "$(cat "$T/launches")" == *"--disallowedTools Edit,Write,NotebookEdit,Agent,Task,Skill"* ]]
}

# Claude Code applies --settings over the project's settings file, and that file
# over the shell. This prints what a launch would really use, in that order.
effective_settings() {
    cat > "$T/bin/effective" <<'SH'
#!/usr/bin/env bash
flags='{}'; while [[ $# -gt 0 ]]; do [[ "$1" != --settings ]] || flags="$2"; shift; done
jq -rn --argjson flags "$flags" --slurpfile project "$PWD/.claude/settings.json" '
  {env: ($ENV | with_entries(select(.key | startswith("CLAUDE_CODE_"))))} * $project[0] * $flags
  | "\(.env.CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK) \(.env.CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK) \(.env.CLAUDE_CODE_EFFORT_LEVEL) \(.fallbackModel)"' \
  > "$FIXTURE_DIR/effective"
SH
    chmod +x "$T/bin/effective"
    sed -i '2i effective "$@"' "$T/bin/claude"
    mkdir -p "$T/repo/.claude"
    echo '{"env":{"CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK":"0","CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK":"0","CLAUDE_CODE_EFFORT_LEVEL":"low"},"fallbackModel":["claude-sonnet-5-6"]}' \
        > "$T/repo/.claude/settings.json"
}

@test "the reviewed repository's settings cannot turn model switching on or change the effort" {
    effective_settings
    for role in plan-review validation cross-lab-review; do
        rm -f "$T/launches"
        review "$role" --reasoning-effort high
        [ "$status" -eq 0 ] || { echo "$role: $output"; false; }
        [ "$(cat "$T/effective")" = '1 1 high []' ] || { cat "$T/effective"; false; }
    done
    # Other roles keep the repository's settings.
    review one-shot-author --reasoning-effort high
    [ "$(cat "$T/effective")" = '0 0 low ["claude-sonnet-5-6"]' ] || { cat "$T/effective"; false; }
}

@test "the reviewed repository's settings cannot change a measured review either" {
    measured_claude
    effective_settings
    export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_TOKEN_BUDGET=100000
    CLAVAIN_REVIEW_EVENTS="$T/usage.jsonl" review validation --reasoning-effort high
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [ "$(cat "$T/effective")" = '1 1 high []' ] || { cat "$T/effective"; false; }
}

@test "managed settings that override the protections are reported before a review starts" {
    helper="$(dirname "$DISPATCH")/claude-review-settings.py"
    root="$T/root"
    mkdir -p "$root/etc/claude-code/managed-settings.d"
    run python3 "$helper" --effort high --managed-root "$root"
    [ "$status" -eq 0 ]
    # The same values, or other settings, are no conflict.
    echo '{"env":{"CLAUDE_CODE_EFFORT_LEVEL":"high"},"model":"opus"}' > "$root/etc/claude-code/managed-settings.json"
    run python3 "$helper" --effort high --managed-root "$root"
    [ "$status" -eq 0 ]
    for bad in '{"env":{"CLAUDE_CODE_EFFORT_LEVEL":"low"}}' '{"env":{"CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK":"0"}}' \
        '{"fallbackModel":["claude-sonnet-5-6"]}' '{"env":' '[]'; do
        printf '%s' "$bad" > "$root/etc/claude-code/managed-settings.d/10.json"
        run python3 "$helper" --effort high --managed-root "$root"
        [ "$status" -eq 1 ] || { echo "$bad: $output"; false; }
        [[ "$output" == *"managed-settings.d/10.json"*"review not started"* ]] || { echo "$bad: $output"; false; }
        # Claude Code skips the same file when it is hidden, so it is no conflict.
        mv "$root/etc/claude-code/managed-settings.d/10.json" "$root/etc/claude-code/managed-settings.d/.10.json"
        run python3 "$helper" --effort high --managed-root "$root"
        [ "$status" -eq 0 ] || { echo "hidden $bad: $output"; false; }
        rm "$root/etc/claude-code/managed-settings.d/.10.json"
    done
}

@test "a claude review does not start when its settings cannot be made" {
    copy="$T/scripts-copy"
    cp -r "$(dirname "$DISPATCH")/.." "$copy"
    printf '#!/usr/bin/env python3\nimport sys; sys.exit("Error: no settings")\n' > "$copy/scripts/claude-review-settings.py"
    DISPATCH="$copy/scripts/dispatch.sh" review validation --reasoning-effort high
    [ "$status" -ne 0 ]
    [[ "$output" == *"Error: no settings"* ]]
    [ ! -e "$T/launches" ]
}

@test "a relative CLAUDE_CONFIG_DIR is read from the folder claude runs in" {
    export CLAUDE_CONFIG_DIR=../relative-config
    mkdir -p "$T/caller/folder"
    cd "$T/caller/folder"
    review validation --reasoning-effort high
    [ "$status" -eq 0 ] || { echo "$output"; false; }
    [ -d "$T/relative-config/projects" ]
    # The same check still refuses another model.
    rm -f "$T/launches"
    FAKE_ANSWER_MODEL=claude-opus-5-5 review validation --reasoning-effort high
    refused || { echo "$output"; false; }
}

# What Claude Code 2.1.358 prints when a request is flagged and may not switch.
refusing_claude() { # <result text>
    cat > "$T/bin/claude" <<'SH'
#!/usr/bin/env bash
cat > /dev/null
printf '%s\n' "$*" >> "$FIXTURE_DIR/launches"
while [[ $# -gt 0 && "$1" != --session-id ]]; do shift; done
jq -cn --arg s "$2" --arg text "$REFUSAL_TEXT" '
  {type:"system",subtype:"init",session_id:$s,model:"claude-opus-5-6"},
  {type:"system",subtype:"model_refusal_no_fallback",session_id:$s,original_model:"claude-opus-5-6",content:""},
  {type:"result",subtype:"success",is_error:true,stop_reason:"refusal",session_id:$s,result:$text}'
exit 1
SH
    export REFUSAL_TEXT="$1"
}

@test "a safety refusal stops the review and is named as one, measured or not" {
    jq -n --arg policy "$POLICY_HASH" '
      def p($m): {backend:"claude",model:$m,model_identity:$m,reasoning_effort:"high"};
      {policy_hash:$policy, profile_ref:"primary", profile:p("claude-opus-5-6"),
       fallback_chain:[{profile_ref:"fallback",profile:p("claude-sonnet-5-5")}]}' > "$T/route.json"
    for text in "" "API Error: Opus 5.6's safeguards flagged this message."; do
        for measured in 0 1; do
            refusing_claude "$text"
            rm -f "$T/launches" "$T/out.md.verdict"
            [ "$measured" = 0 ] || export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_TOKEN_BUDGET=100000 CLAVAIN_REVIEW_EVENTS="$T/usage-$RANDOM.jsonl"
            run bash "$DISPATCH" --role plan-review \
                --producer-identity gpt-6.3-astra -C "$T/repo" -o "$T/out.md" "Review this."
            [ "$status" -ne 0 ]
            [ "$(launches)" -eq 1 ]
            # A measured role run never starts another candidate, so it says less.
            [[ "$measured" = 1 || "$output" == *"'content_filter_refused'; fallback suppressed"* ]] || { echo "measured=$measured text=$text $output"; false; }
            [[ "$output" == *"safety filter refused this request (content_filter_refused)"* ]] || { echo "measured=$measured text=$text $output"; false; }
            grep -q content_filter_refused "$T/out.md.verdict" || { cat "$T/out.md.verdict"; false; }
            # Without -o there is no verdict file, so stderr has to name it.
            for role in plan-review validation; do
                rm -f "$T/launches"
                [ "$measured" = 0 ] || export CLAVAIN_REVIEW_EVENTS="$T/usage-$RANDOM.jsonl"
                run bash "$DISPATCH" --role "$role" \
                    --producer-identity gpt-6.3-astra -C "$T/repo" "Review this."
                [ "$status" -ne 0 ]
                [ "$(launches)" -eq 1 ]
                [[ "$output" == *"safety filter refused this request (content_filter_refused)"* ]] || { echo "no -o: $role measured=$measured text=$text $output"; false; }
            done
            unset CLAVAIN_REQUIRE_USAGE CLAVAIN_TOKEN_BUDGET CLAVAIN_REVIEW_EVENTS
        done
    done
}
