#!/usr/bin/env bats

setup() {
    load test_helper
    DISPATCH="$BATS_TEST_DIRNAME/../../scripts/dispatch.sh"
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    mkdir -p "$BATS_TEST_TMPDIR/bin"
    # Never discover a live provider if a regression reaches launch.
    printf '#!/bin/sh\nexit 99\n' | tee "$BATS_TEST_TMPDIR/bin/claude" "$BATS_TEST_TMPDIR/bin/codex" >/dev/null
    chmod +x "$BATS_TEST_TMPDIR/bin/"*
    export PATH="$BATS_TEST_TMPDIR/bin:$PATH"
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
