#!/usr/bin/env bats
# Exercise the role walk, final prompt assembly and Codex launch without a provider.
setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    mkdir -p "$T/bin" "$T/work" "$T/holds"
    chmod 700 "$T/holds"
    git -C "$T/work" init -q
    export T PATH="$T/bin:$PATH" CLAVAIN_BB_DIRECT_POOL=0 CLAVAIN_POOL_HEADROOM=0
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_DISPATCH_RECEIPT_FILE="$T/ledger"
    export CLAVAIN_ROUTING_POLICY="$ROOT/config/routing.yaml"
    export CLAVAIN_DECISION_CONTEXT="$T/context.json"
    echo '{"reasons":[],"rationale":"offline validator fixture"}' > "$T/context.json"
    jq -cn --arg h "$(sha256sum "$CLAVAIN_ROUTING_POLICY" | cut -d' ' -f1)" \
        '{policy_hash:$h,producer_model:"claude-opus-5-5",requested_role:"validation",
          profile_ref:"validation-sol",profile:{backend:"codex",model:"gpt-6.1-sol",reasoning_effort:"medium"},
          fallback_chain:[]}' > "$T/route"
    cat > "$T/bin/ic" <<'FAKE'
#!/usr/bin/env bash
case "$*" in
    *"route capabilities"*) echo '{"capabilities":["dispatch_models","role_effort_minimums","producer_lab_exclusion"]}' ;;
    *"route dispatch"*) cat "$T/route" ;;
esac
FAKE
    cat > "$T/bin/codex" <<'FAKE'
#!/usr/bin/env bash
if [[ "$1" == --version ]]; then echo 'codex-cli 0.160.0'; exit; fi
[[ "$1" == exec ]] || exit 1
printf '%s\0' "$@" > "$T/args"
cat > "$T/received"
printf 'VERDICT: CLEAN\n' > "$T/out"
echo '{"type":"turn.completed"}'
FAKE
    chmod +x "$T/bin/"*
    python3 -c 'print("λ" * 80000 + " END-OF-FIXTURE\n")' > "$T/prompt"
}

dispatch() {
    bash "$ROOT/scripts/dispatch.sh" --role validation --producer-identity claude-opus-5-5 \
        -s read-only -C "$T/work" -o "$T/out" "$@"
}

@test "Codex validation streams a large prompt and delivers the exact receipt bytes" {
    dispatch --prompt-file "$T/prompt"
    tr '\0' '\n' < "$T/args" | grep -Fx -- -
    run grep -aq END-OF-FIXTURE "$T/args"
    [ "$status" -eq 1 ]
    grep -q END-OF-FIXTURE "$T/received"
    jq -es --arg h "$(sha256sum "$T/received" | cut -d' ' -f1)" \
        'any(.[]; .role=="validation" and .final_prompt_sha256==$h and .final_prompt_bytes>131071)' "$T/ledger"
}

@test "Codex hold and submit bind the same oversized prompt" {
    dispatch --prompt-file "$T/prompt" --hold-prompt "$T/holds/p"
    [ ! -e "$T/received" ]
    digest="$(sha256sum "$T/holds/p.manifest.json" | cut -d' ' -f1)"
    dispatch --submit-held "$T/holds/p" --held-manifest-sha256 "$digest"
    cmp "$T/holds/p" "$T/received"
    jq -e --arg h "$(sha256sum "$T/received" | cut -d' ' -f1)" '.prompt_sha256==$h' "$T/holds/p.manifest.json"
}

@test "changing one byte of an oversized held prompt prevents launch" {
    dispatch --prompt-file "$T/prompt" --hold-prompt "$T/holds/p"
    digest="$(sha256sum "$T/holds/p.manifest.json" | cut -d' ' -f1)"
    sed -i 's/END-OF-FIXTURE/END-OF-FIXTURX/' "$T/holds/p"
    run dispatch --submit-held "$T/holds/p" --held-manifest-sha256 "$digest"
    [ "$status" -eq 2 ]
    [[ "$output" == *"prompt hash mismatch"* ]]
    [ ! -e "$T/received" ]
}

@test "small Codex validation prompts stay on argv with empty stdin" {
    echo small-fixture > "$T/prompt"
    dispatch --prompt-file "$T/prompt"
    grep -aq small-fixture "$T/args"
    [ ! -s "$T/received" ]
}
