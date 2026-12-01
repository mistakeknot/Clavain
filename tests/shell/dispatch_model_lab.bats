#!/usr/bin/env bats
# _dispatch_model_lab mirrors intercore's modelLab. A gemini- producer identity
# is a google-lab producer, so a google reviewer is never counted as cross-lab
# for it. Bead mk-1nvre.10.
setup() {
    ROOT="$BATS_TEST_DIRNAME/../.."
    source <(sed -n '/^_dispatch_model_lab() {/,/^}/p' "$ROOT/scripts/dispatch.sh")
}

@test "gemini- identities map to the google lab" {
    [ "$(_dispatch_model_lab gemini-4-neon)" = google ]
    [ "$(_dispatch_model_lab gemini-3-pro)" = google ]
}

@test "existing labs are unchanged" {
    [ "$(_dispatch_model_lab gpt-5.5)" = openai ]
    [ "$(_dispatch_model_lab claude-sonnet-5-5)" = anthropic ]
    [ "$(_dispatch_model_lab kimi-k3)" = moonshot ]
}

@test "unrecognized identities stay unknown" {
    [ -z "$(_dispatch_model_lab gemini)" ]
    [ -z "$(_dispatch_model_lab mystery-1)" ]
}
