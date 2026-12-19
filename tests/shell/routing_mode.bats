#!/usr/bin/env bats
# Sylveste-0pk: mode toggles must never rewrite the doctrine phases.

setup() {
    REPO="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    TMP="$(mktemp -d)"
    cp "$REPO/config/routing.yaml" "$TMP/routing.yaml"
    export ROUTING_FILE="$TMP/routing.yaml"
    SCRIPT="$REPO/scripts/routing-mode.sh"
}

teardown() { rm -rf "$TMP"; }

phase_model() {  # $1 = phase name → value of its model: line
    awk -v p="    $1:" '$0==p{f=1;next} f&&/^      model:/{print $2;exit} f&&/^    [a-z]/{exit}' "$ROUTING_FILE"
}

phase_cat() {    # $1 = phase, $2 = category → value
    awk -v p="    $1:" -v c="        $2:" '$0==p{f=1;next} f&&index($0,c)==1{print $2;exit} f&&/^    [a-z]/{exit}' "$ROUTING_FILE"
}

@test "baseline fixture carries the doctrine entries" {
    [ "$(phase_model strategized)" = "opus" ]
    [ "$(phase_model planned)" = "opus" ]
    [ "$(phase_cat planned research)" = "haiku" ]
}

@test "economy leaves brainstorm/strategized/planned on opus and moves executing to sonnet" {
    run bash "$SCRIPT" economy
    [ "$status" -eq 0 ]
    [ "$(phase_model strategized)" = "opus" ]
    [ "$(phase_model planned)" = "opus" ]
    [ "$(phase_model brainstorm)" = "opus" ]
    [ "$(phase_model executing)" = "sonnet" ]
    [ "$(phase_model shipping)" = "sonnet" ]
    grep -q '^    model: sonnet' "$ROUTING_FILE"
}

@test "quality sets non-doctrine phases to inherit but keeps the dose guard on planned" {
    run bash "$SCRIPT" quality
    [ "$status" -eq 0 ]
    [ "$(phase_model executing)" = "inherit" ]
    [ "$(phase_cat executing review)" = "inherit" ]
    [ "$(phase_model planned)" = "opus" ]
    [ "$(phase_cat planned research)" = "haiku" ]
    [ "$(phase_cat planned review)" = "sonnet" ]
    grep -q '^    model: opus' "$ROUTING_FILE"
}

@test "economy after quality restores executing to sonnet and never touched the doctrine rows" {
    bash "$SCRIPT" quality >/dev/null
    bash "$SCRIPT" economy >/dev/null
    [ "$(phase_model executing)" = "sonnet" ]
    [ "$(phase_model strategized)" = "opus" ]
    diff <(awk '/^    (brainstorm|strategized|planned):/,/^    [a-z-]*:$/' "$REPO/config/routing.yaml" | grep -E 'model:|research:|review:|synthesis:') \
         <(awk '/^    (brainstorm|strategized|planned):/,/^    [a-z-]*:$/' "$ROUTING_FILE"      | grep -E 'model:|research:|review:|synthesis:')
}

@test "dispatch section is untouched by either mode" {
    awk '/^dispatch:/,0' "$ROUTING_FILE" > "$TMP/dispatch-before.yaml"
    bash "$SCRIPT" quality >/dev/null; bash "$SCRIPT" economy >/dev/null
    awk '/^dispatch:/,0' "$ROUTING_FILE" > "$TMP/dispatch-after.yaml"
    cmp "$TMP/dispatch-before.yaml" "$TMP/dispatch-after.yaml"
}

@test "routing-mode --help exits 0, status filters subagents only, invalid args exit 2, missing file exits 1, awk failure cleans temp file (M5)" {
    run bash "$SCRIPT" --help
    [ "$status" -eq 0 ]
    [[ "$output" == *"usage: routing-mode.sh"* ]]

    run bash "$SCRIPT" status
    [ "$status" -eq 0 ]
    [[ "$output" == *"defaults:"* ]]
    # status MUST NOT leak lines from the dispatch section (M5)
    run bash -c 'bash "$1" status | grep -q "^[[:space:]]*dispatch:"' _ "$SCRIPT"
    [ "$status" -eq 1 ]

    run bash "$SCRIPT" bogus
    [ "$status" -eq 2 ]

    run env ROUTING_FILE="$TMP/missing.yaml" bash "$SCRIPT" status
    [ "$status" -eq 1 ]

    # Empty subagents section and missing subagents section both exit 0 under pipefail
    printf 'subagents:\ndispatch:\n  tier: fast\n' > "$TMP/empty-sub.yaml"
    run env ROUTING_FILE="$TMP/empty-sub.yaml" bash "$SCRIPT" status
    [ "$status" -eq 0 ]
    [ -z "$output" ]

    printf 'dispatch:\n  tier: fast\n' > "$TMP/no-sub.yaml"
    run env ROUTING_FILE="$TMP/no-sub.yaml" bash "$SCRIPT" status
    [ "$status" -eq 0 ]
    [ -z "$output" ]

    # Failing awk in rewrite_phases exits non-zero and leaves zero temp files in TMPDIR (M5)
    local fail_bin="$TMP/fail-bin" fail_tmp="$TMP/fail-tmp"
    mkdir -p "$fail_bin" "$fail_tmp"
    cat > "$fail_bin/awk" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
    chmod +x "$fail_bin/awk"
    run env PATH="$fail_bin:$PATH" TMPDIR="$fail_tmp" bash "$SCRIPT" economy
    [ "$status" -ne 0 ]
    [ -z "$(ls -A "$fail_tmp")" ]
}
