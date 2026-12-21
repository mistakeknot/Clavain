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
for model in \$SERVED; do
  jq -cn --arg m "\$model" '{type:"assistant",message:{id:"m",model:\$m,content:[]}}'
done
jq -cn '{type:"result",subtype:"success",is_error:false,result:"VERDICT: PASS\nCRITERION: none"}'
EOF
    chmod +x "$T/bin/claude"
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
    command -v ic >/dev/null || skip "ic not installed"
    (cd "$T/repo" && ic init >/dev/null)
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
    command -v ic >/dev/null || skip "ic not installed"
    sed 's/^    anthropic_required_review: .*/    anthropic_required_review: claude-opus-5-6/' "$POLICY" > "$T/policy.yaml"
    (cd "$T/repo" && ic init >/dev/null)
    SERVED="claude-opus-5-5" review_seat "$T/policy.yaml"
    [ "$status" -ne 0 ]
    [[ "$output" == *"a required review needs the routed claude-opus-5-6"* ]]
    ! grep -q "STATUS: pass" "$T/out.md.verdict"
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
