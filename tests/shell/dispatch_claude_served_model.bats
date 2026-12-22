#!/usr/bin/env bats
# A Claude request can be answered by another model. dispatch reads the served
# model from the event stream: a listed fallback is recorded as one, a required
# review needs the routed model, and any other difference is an error. Launches
# of IDs the catalog does not list are refused before a process starts.

setup() {
    load test_helper
    DISPATCH="$BATS_TEST_DIRNAME/../../scripts/dispatch.sh"
    POLICY="$BATS_TEST_DIRNAME/../../config/routing.yaml"
    T="$(mktemp -d)"
    mkdir -p "$T/bin" "$T/repo"
    git -C "$T/repo" init -q
    printf 'x\n' > "$T/repo/f.txt"
    git -C "$T/repo" -c user.name=t -c user.email=t@t add f.txt
    git -C "$T/repo" -c user.name=t -c user.email=t@t commit -q -m base
    cat > "$T/bin/claude" <<EOF
#!/usr/bin/env bash
echo called >> "$T/calls"
cat > /dev/null
# One answer per served model. The transcript records an effort for each: line n
# of the efforts file, or its last line. An empty file means no transcript.
session=11111111-2222-4333-8444-\$(printf '%012d' \$\$)
mkdir -p "$T/claude/projects/p"
n=0
for model in \$SERVED; do
  n=\$((n + 1))
  effort="\$(head -n "\$n" "$T/efforts" | tail -n 1)"
  jq -cn --arg s "\$session" --arg m "\$model" --arg i "m\$n" \
    '{type:"assistant",session_id:\$s,message:{id:\$i,model:\$m,content:[]}}'
  [ -z "\$effort" ] || jq -cn --arg s "\$session" --arg m "\$model" --arg i "\$(cat "$T/prefix")m\$n" --arg e "\$effort" \
    '{type:"assistant",sessionId:\$s,message:{id:\$i,model:\$m},effort:\$e,perTurnEffort:\$e}' \
    >> "$T/claude/projects/p/\$session.jsonl"
done
jq -cn '{type:"result",subtype:"success",is_error:false,result:"VERDICT: PASS\nCRITERION: none"}'
EOF
    chmod +x "$T/bin/claude"
    echo high > "$T/efforts"
    : > "$T/prefix"
    export CLAUDE_CONFIG_DIR="$T/claude"
    export PATH="$T/bin:$PATH" CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    unset CLAVAIN_CLAUDE_PERMISSION_MODE CLAVAIN_ROUTING_POLICY CLAVAIN_ROUTING_CONFIG
}

teardown() {
    rm -rf "$T"
}

seat() {
    run bash "$DISPATCH" --to claude --model "$1" -C "$T/repo" -o "$T/out.md" "prompt"
}

review_seat() {
    printf '%s\n' '{"reasons":[],"rationale":"served model fixture"}' > "$T/context.json"
    # Routes to the policy's required-review model without an installed ic.
    local model; model="$(sed -n 's/^    anthropic_required_review: //p' "$1")"
    jq -n --arg model "$model" --arg source "$1" --arg hash "$(sha256sum "$1" | cut -d' ' -f1)" '{
      producer_identity:"gpt-6.3-astra", producer_model:"gpt-6.3-astra", validator_relationship:"different-lab",
      requested_role:"validation", profile_ref:"validation-opus", fallback_chain:[],
      profile:{model_identity:$model, role:"validation", backend:"claude", model:$model,
               reasoning_effort:"high", service_tier:"standard"},
      policy_source:$source, policy_hash:$hash, policy_profile:"default", classification_reasons:[],
      review_requirement:"existing-gates", frontier_required:false,
      decision_context:{reasons:[], rationale:"served model fixture"}}' > "$T/route.json"
    cat > "$T/bin/ic" <<EOF
#!/usr/bin/env bash
case "\$*" in
  *"route capabilities"*) echo '{"capabilities":["dispatch_models","producer_lab_exclusion"]}' ;;
  *"route dispatch"*) cat "$T/route.json" ;;
  *"route record"*) exit 0 ;;
  *) exit 3 ;;
esac
EOF
    chmod +x "$T/bin/ic"
    run bash "$DISPATCH" --role validation --policy "$1" --producer-identity gpt-6.3-astra \
        --context-file "$T/context.json" -C "$T/repo" -o "$T/out.md" "prompt"
}

@test "served model: the requested model is a plain pass with no fallback notice" {
    SERVED="claude-opus-5-6" seat claude-opus-5-6
    [ "$status" -eq 0 ]
    [[ "$output" != *"provider fallback"* ]]
    grep -q "STATUS: pass" "$T/out.md.verdict"
}

@test "served model: a dated ID is the same model" {
    SERVED="claude-opus-5-6-20261220" seat claude-opus-5-6
    [ "$status" -eq 0 ]
    [[ "$output" != *"provider fallback"* ]]
}

@test "served model: a listed fallback is recorded, not failed or retried" {
    SERVED="claude-opus-5-6 claude-opus-5-5" seat claude-opus-5-6
    [ "$status" -eq 0 ]
    [[ "$output" == *"provider fallback: requested claude-opus-5-6, served claude-opus-5-5"* ]]
    [ "$(wc -l < "$T/calls")" -eq 1 ]
}

@test "served model: a cybersecurity fallback to Opus 4.8 is recorded" {
    SERVED="claude-opus-5-6 claude-opus-4-8" seat claude-opus-5-6
    [ "$status" -eq 0 ]
    [[ "$output" == *"provider fallback: requested claude-opus-5-6, served claude-opus-4-8"* ]]
}

@test "served model: a required review that moves to Opus 4.8 partway is an error" {
    SERVED="claude-opus-5-5 claude-opus-4-8" review_seat "$POLICY"
    [ "$status" -ne 0 ]
    [[ "$output" == *"provider fallback served claude-opus-4-8; a required review needs the routed claude-opus-5-5"* ]]
    ! grep -q "STATUS: pass" "$T/out.md.verdict"
}

@test "served model: an unlisted substitute is an error verdict" {
    SERVED="claude-sonnet-5-6" seat claude-opus-5-6
    [ "$status" -ne 0 ]
    [[ "$output" == *"claude served claude-sonnet-5-6, not the routed claude-opus-5-6"* ]]
    ! grep -q "STATUS: pass" "$T/out.md.verdict"
    [ "$(wc -l < "$T/calls")" -eq 1 ]
}

@test "served model: a stream that names no model is unknown, not a mismatch" {
    SERVED="" seat claude-opus-5-6
    [ "$status" -eq 0 ]
    [[ "$output" != *"provider fallback"* ]]
}

@test "served model: a fallback does not satisfy a required review" {
    sed 's/^    anthropic_required_review: .*/    anthropic_required_review: claude-opus-5-6/' "$POLICY" > "$T/policy.yaml"
    SERVED="claude-opus-5-5" review_seat "$T/policy.yaml"
    [ "$status" -ne 0 ]
    [[ "$output" == *"a required review needs the routed claude-opus-5-6"* ]]
    ! grep -q "STATUS: pass" "$T/out.md.verdict"
}

@test "served model: a required review holds when no served model is named" {
    SERVED="" review_seat "$POLICY"
    [ "$status" -ne 0 ]
    [ "$(wc -l < "$T/calls")" -eq 1 ]
    ! grep -q "STATUS: pass" "$T/out.md.verdict"
}

@test "served effort: a required review passes only at high on every answer" {
    export SERVED="claude-opus-5-5 claude-opus-5-5"
    review_seat "$POLICY"
    [ "$status" -eq 0 ]
    grep -q "STATUS: pass" "$T/out.md.verdict"
    # medium throughout, above high, raised partway, dropped partway, no transcript
    for efforts in medium xhigh $'medium\nhigh' $'high\nmedium' ""; do
        printf '%s' "$efforts" > "$T/efforts"
        rm -f "$T/calls" "$T"/out.md*
        review_seat "$POLICY"
        [ "$status" -ne 0 ] || { echo "passed at: $efforts"; return 1; }
        [[ "$output" == *"the session effort is "*"a required review needs proof of high throughout"* ]]
        [ "$(wc -l < "$T/calls")" -eq 1 ]
        grep -q "STATUS: error" "$T/out.md.verdict"
        [ "$(head -1 "$T/out.md")" = "VERDICT: PASS" ]
    done
}

@test "served effort: a transcript of other answers proves nothing" {
    echo other- > "$T/prefix"
    SERVED="claude-opus-5-5" review_seat "$POLICY"
    [ "$status" -ne 0 ]
    [[ "$output" == *"the session effort is unknown (the session transcript and the retained output differ)"* ]]
    grep -q "STATUS: error" "$T/out.md.verdict"
}

@test "served effort: ordinary work needs no proof of effort" {
    : > "$T/efforts"
    SERVED="claude-opus-5-6" seat claude-opus-5-6
    [ "$status" -eq 0 ]
    grep -q "STATUS: pass" "$T/out.md.verdict"
}

# Replay the decision that review_seat left in $T/route.json. Run review_seat first.
replay() { # role, or "" to leave it to the decision
    rm -f "$T/calls" "$T"/out.md*
    run bash "$DISPATCH" --role-resolved ${1:+--role "$1"} --to claude --model claude-opus-5-5 --reasoning-effort high \
        --producer-identity gpt-6.3-astra --resolved-route-json "$(cat "$T/route.json")" \
        --resolved-profile-json "$(jq -c .profile "$T/route.json")" -C "$T/repo" -o "$T/out.md" "prompt"
}

@test "replay: a review named only by its decision cannot pass on an Opus 4.8 fallback" {
    export SERVED="claude-opus-5-5 claude-opus-4-8"
    review_seat "$POLICY"
    replay validation
    [ "$status" -ne 0 ]
    [ "$(wc -l < "$T/calls")" -eq 1 ]
    ! grep -q "STATUS: pass" "$T/out.md.verdict"
    replay ""
    [ "$status" -ne 0 ]
    [[ "$output" == *"--role validation is required"* ]]
    [ ! -e "$T/calls" ]
}

@test "replay: a review named only by its decision cannot start after three failed rounds" {
    export SERVED="claude-opus-5-5"
    review_seat "$POLICY"
    replay validation
    [ "$status" -eq 0 ]
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$T/runs.jsonl" CLAVAIN_REVIEW_RECEIPT_DIR="$T/reviews"
    export CLAVAIN_BEAD_ID=test-1 CLAVAIN_BEAD_CONTEXT_RESOLVED=1
    for i in 1 2 3; do
        jq -cn --arg i "$i" '{schema_version:1,kind:"dispatch-run-receipt",role:"validation",bead_id:"test-1",
          verdict_class:"FAIL",attempt_id:$i,dispatch_id:"d",outcome:"completed"}'
    done > "$T/runs.jsonl"
    replay validation
    [ "$status" -eq 25 ]
    [ ! -e "$T/calls" ]
    replay ""
    [ "$status" -ne 0 ]
    [[ "$output" == *"--role validation is required"* ]]
    [ ! -e "$T/calls" ]
}

@test "launch: an alias is bound to its concrete ID" {
    run bash "$DISPATCH" --dry-run --to claude --model opus -C "$T/repo" "prompt"
    [ "$status" -eq 0 ]
    [[ "$output" == *"--model claude-opus-5-6"* ]]
    SERVED="claude-sonnet-5-6" seat opus
    [ "$status" -ne 0 ]
}

@test "launch: an unlisted Claude ID is refused before a process starts, dry run included" {
    SERVED="claude-opus-5-99" seat claude-opus-5-99
    [ "$status" -ne 0 ]
    [[ "$output" == *"claude-opus-5-99"* ]]
    [ ! -e "$T/calls" ]
    run bash "$DISPATCH" --dry-run --to claude --model claude-opus-5-99 -C "$T/repo" "prompt"
    [ "$status" -ne 0 ]
}

@test "launch: listing the ID admits it with no code edit" {
    sed 's/^    claude-opus-5-6:$/    claude-opus-5-99:\n      lab: anthropic\n      backend: claude\n      efforts: [medium, high]\n      status: active\n&/' "$POLICY" > "$T/policy.yaml"
    export CLAVAIN_ROUTING_POLICY="$T/policy.yaml"
    SERVED="claude-opus-5-99" seat claude-opus-5-99
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$T/calls")" -eq 1 ]
}

@test "launch: explicit 5.5 pins still get 5.5" {
    for model in claude-opus-5-5 claude-sonnet-5-5; do
        run bash "$DISPATCH" --dry-run --to claude --model "$model" -C "$T/repo" "prompt"
        [ "$status" -eq 0 ]
        [[ "$output" == *"--model $model"* ]]
    done
}

@test "launch: an omitted model is bound to the catalog's concrete default" {
    run bash "$DISPATCH" --dry-run --to claude -C "$T/repo" "prompt"
    [ "$status" -eq 0 ]
    [[ "$output" == *"--model claude-opus-5-6"* ]]
    SERVED="claude-opus-5-5" run bash "$DISPATCH" --to claude -C "$T/repo" -o "$T/out.md" "prompt"
    [ "$status" -eq 0 ]
    grep -q -i "fallback" <<< "$output"
    SERVED="claude-haiku-5-5" run bash "$DISPATCH" --to claude -C "$T/repo" -o "$T/out.md" "prompt"
    [ "$status" -ne 0 ]
}

@test "launch: a tier with no Claude mapping is refused before a process starts" {
    SERVED="claude-opus-5-6" run bash "$DISPATCH" --to claude --tier scout-sonnet -C "$T/repo" "prompt"
    [ "$status" -ne 0 ]
    [[ "$output" == *"scout-sonnet"* ]]
    [ ! -e "$T/calls" ]
}

@test "launch: zaka gets the concrete ID, never an alias or no model" {
    for agent in claude claude-code; do
        run bash "$DISPATCH" --via zaka --to "$agent" --model opus --dry-run "prompt"
        [ "$status" -eq 0 ]
        [[ "$output" == *"--model claude-opus-5-6"* ]]
        [[ "$output" != *"--model opus"* ]]
        run bash "$DISPATCH" --via zaka --to "$agent" --dry-run "prompt"
        [ "$status" -eq 0 ]
        [[ "$output" == *"--model claude-opus-5-6"* ]]
    done
}
