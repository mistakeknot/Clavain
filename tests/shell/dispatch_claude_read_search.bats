#!/usr/bin/env bats

setup() {
    load test_helper
    DISPATCH="$BATS_TEST_DIRNAME/../../scripts/dispatch.sh"
    export FIXTURE_POLICY="$(cd "$(dirname "$DISPATCH")/../config" && pwd)/routing.yaml"
    export FIXTURE_POLICY_HASH="$(sha256sum "$FIXTURE_POLICY" | cut -d ' ' -f 1)"
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN CODEX_POOL_AUTH_TOKEN
    mkdir -p "$BATS_TEST_TMPDIR/bin"
    # Never discover a live provider if a regression reaches launch.
    printf '#!/bin/sh\nexit 99\n' | tee "$BATS_TEST_TMPDIR/bin/claude" "$BATS_TEST_TMPDIR/bin/codex" >/dev/null
    chmod +x "$BATS_TEST_TMPDIR/bin/"*
    export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
}

@test "read/search refuses an installed but unusable bubblewrap before Claude starts" {
    printf '#!/bin/sh\nexit 1\n' > "$BATS_TEST_TMPDIR/bin/bwrap"
    chmod +x "$BATS_TEST_TMPDIR/bin/bwrap"
    decision="$(jq -cn --arg policy "$FIXTURE_POLICY" --arg hash "$FIXTURE_POLICY_HASH" \
        '{requested_role:"validation",policy_source:$policy,policy_hash:$hash}')"
    run bash "$DISPATCH" --role validation --role-resolved --to claude \
        --resolved-route-json "$decision" --claude-read-search "fixture"
    [ "$status" -eq 1 ]
    [[ "$output" == *'--claude-read-search requires Linux bubblewrap'* ]]
}

@test "read/search review carries the narrow policy into the guarded Claude command" {
    run bash "$DISPATCH" --dry-run --role validation --role-resolved --to claude \
        --claude-read-search "fixture"
    [ "$status" -eq 0 ]
    [[ "$output" == *'--tools Read\,Glob\,Grep'* ]]
    [[ "$output" == *'--allowedTools Read\,Glob\,Grep'* ]]
    [[ "$output" == *'--permission-mode dontAsk'* ]]
    [[ "$output" == *'--restricted --safe-mode'* ]]
    [[ "$output" == *"--setting-sources ''"* ]]
    [[ "$output" == *'--strict-mcp-config'* ]]
    [[ "$output" == *'claude_guard.py --read-search --'* ]]
    [[ "$output" != *'--allowedTools Bash'* ]]
}

@test "read/search refuses a fallback-eligible incompatible seat without starting the chain" {
    export HOME="$BATS_TEST_TMPDIR/home" CLAVAIN_REVIEW_RECEIPT_DIR="$BATS_TEST_TMPDIR/reviews"
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$BATS_TEST_TMPDIR/history.jsonl"
    export CLAVAIN_ROUTING_PRECHECK=0
    mkdir -p "$HOME"
    cat > "$BATS_TEST_TMPDIR/bin/ic" <<'EOF'
#!/bin/sh
jq -cn --arg policy "$FIXTURE_POLICY" --arg hash "$FIXTURE_POLICY_HASH" --arg backend "$FIXTURE_BACKEND" '
    {requested_role:"cross-lab-review",policy_source:$policy,policy_hash:$hash,
     profile_ref:"wrong-seat",profile:{backend:$backend,model:"fixture-model",minimum_codex_version:"999.0.0"},
     fallback_chain:[{profile_ref:"later-seat",profile:{backend:"claude",model:"claude-opus-5-5"}}]}'
EOF
    for provider in claude codex kimi; do
        cat > "$BATS_TEST_TMPDIR/bin/$provider" <<EOF
#!/bin/sh
echo '$provider' >> "$BATS_TEST_TMPDIR/launches"
exit 99
EOF
    done
    chmod +x "$BATS_TEST_TMPDIR/bin/"*
    for backend in codex kimi; do
        FIXTURE_BACKEND="$backend" run bash "$DISPATCH" --role cross-lab-review \
            --producer-identity gpt-6.2-sol --claude-read-search \
            -C "$BATS_TEST_TMPDIR" -o "$BATS_TEST_TMPDIR/report.md" "fixture"
        [ "$status" -eq 1 ]
        [[ "$output" == *"terminal class 'unsupported_adapter'; fallback suppressed"* ]]
        [[ "$output" != *"later-seat"* ]]
        [ ! -e "$BATS_TEST_TMPDIR/launches" ]
    done
}

@test "read/search rejects a replayed decision for a different role even without routing precheck" {
    export CLAVAIN_ROUTING_PRECHECK=0
    run bash "$DISPATCH" --dry-run --role validation --role-resolved --to claude \
        --resolved-route-json '{"requested_role":"deep-execution"}' --claude-read-search "fixture"
    [ "$status" -eq 1 ]
    [[ "$output" == *'requires a matching resolved review decision'* ]]
}

@test "usage-required read/search dispatch keeps accounting outside the synchronous guard" {
    export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$BATS_TEST_TMPDIR/usage.jsonl"
    run bash "$DISPATCH" --dry-run --role validation --role-resolved --to claude \
        --claude-read-search "fixture"
    [ "$status" -eq 0 ]
    [[ "$output" == *'claude_usage.py '*' -- python3 -B '*'claude_guard.py --read-search -- claude'* ]]
}

@test "read/search review receipts refuse a successful report without sandbox attestation" {
    test_report="$BATS_TEST_TMPDIR/review.md"
    printf 'VERDICT: PASS\n' > "$test_report"
    run bash -c '
        source "$(dirname "$1")/lib-review-receipt.sh"
        _claude_review_sandbox() { printf "%s" unconfirmed; }
        CLAUDE_READ_SEARCH=true PRODUCER_IDENTITY=gpt-6.2-sol MODEL=claude-opus-5-5
        CLAVAIN_REVIEW_RECEIPT_DIR="$3"
        RESOLVED_ROUTE_JSON="{\"policy_hash\":\"$(printf "0%.0s" {1..64})\"}"
        _review_receipt_write "$2" 0
    ' bash "$DISPATCH" "$test_report" "$BATS_TEST_TMPDIR/receipts"
    [ "$status" -eq 1 ]
    [[ "$output" == *'read/search sandbox did not attest'* ]]
    [ ! -e "$BATS_TEST_TMPDIR/receipts" ]
}

@test "read/search review refuses conflicting modes and incompatible seats" {
    for args in '--role validation --role-resolved --to codex' \
                '--role validation --role-resolved --to claude --no-tools' \
                '--role validation --role-resolved --to claude --claude-unsafe' \
                '--role validation --role-resolved --to claude --sandbox workspace-write' \
                '--role validation --role-resolved --to claude --tools=default' \
                '--role deep-execution --role-resolved --to claude' \
                '--to claude'; do
        # shellcheck disable=SC2086
        run bash "$DISPATCH" --dry-run --claude-read-search $args "fixture"
        [ "$status" -eq 1 ]
        [[ "$output" == *'--claude-read-search requires'* ]]
    done
}
