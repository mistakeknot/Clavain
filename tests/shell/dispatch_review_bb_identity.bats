#!/usr/bin/env bats

setup() {
    ROOT="$BATS_TEST_DIRNAME/../.."
    T="$BATS_TEST_TMPDIR"
    DISPATCH="$ROOT/scripts/dispatch.sh"
    mkdir -p "$T/bin" "$T/repo"
    git -C "$T/repo" init -q
    git -C "$T/repo" -c user.name=Test -c user.email=test@example.test \
        commit --allow-empty -qm base
    POLICY_HASH="$(sha256sum "$ROOT/config/routing.yaml" | cut -d' ' -f1)"
    export PATH="$T/bin:$PATH" BB_CLI="$T/bin/bb"
    for entry in ID=thr_fixture "STORAGE=$T/caller" FUTURE_CONTEXT=fixture-context; do
        export "BB_THREAD_$entry"
    done
    export BB_PROJECT_ID=proj_fixture BB_THREADING_FIXTURE=unrelated
    export BB_SERVER_URL=https://pool.example.test
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$T/receipts.jsonl" XDG_STATE_HOME="$T/state"
    unset CLAVAIN_BEAD_ID CLAVAIN_REQUIRE_USAGE CLAVAIN_REVIEW_EVENTS CLAVAIN_ROUTING_POLICY
    unset ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL CODEX_POOL_AUTH_TOKEN CODEX_OPENAI_BASE_URL
    export FIXTURE_DIR="$T"
    export SERVED_EVIDENCE="$ROOT/tests/fixtures/served-evidence.sh"
    export CODEX_HOME="$T/codex-home" CLAUDE_CONFIG_DIR="$T/claude-home"
    export FIXTURE_HOST_ID="$(jq -r '.allowed_host_ids[0]' "$ROOT/config/bb-integration.json")"
    printf '%s\n' thr_fixture "$T/caller" fixture-context proj_fixture unrelated > "$T/caller-env"
    cat > "$T/bin/record-fixture-env" <<'SH'
#!/bin/sh
for suffix in ID STORAGE FUTURE_CONTEXT; do
  printenv "BB_THREAD_$suffix" || printf '%s\n' unset
done
printf '%s\n' "${BB_PROJECT_ID-unset}" "${BB_THREADING_FIXTURE-unset}"
SH
    cat > "$T/bin/ic" <<'SH'
#!/bin/sh
case "$*" in
  *"route list"*) echo '[]' ;;
  *"route identity"*) echo '{"model_identity":"fixture"}' ;;
  *"route record"*) exit 0 ;;
  *) exit 3 ;;
esac
SH
    cat > "$T/bin/claude" <<'SH'
#!/bin/sh
record-fixture-env > "$FIXTURE_DIR/child"
# Like the real CLI, record the model that answered: a required review checks it.
model=
while [ "$#" -gt 0 ]; do
  [ "$1" != --model ] || model="$2"
  shift
done
"$SERVED_EVIDENCE" claude "$model"
printf '%s\n' '{"type":"result","is_error":false,"result":"VERDICT: PASS"}'
SH
    cat > "$T/bin/codex" <<'SH'
#!/bin/sh
case "$1" in
  sandbox|exec)
    record-fixture-env > "$FIXTURE_DIR/$1"
    if [ "$1" = exec ]; then
      model= output=
      while [ "$#" -gt 1 ]; do
        case "$1" in -m) model="$2" ;; -o) output="$2" ;; esac
        shift
      done
      [ -n "$output" ] || exit 2
      printf '%s\n' 'VERDICT: PASS' > "$output"
      "$SERVED_EVIDENCE" codex "$model"
      printf '%s\n' '{"type":"turn.completed"}'
    fi ;;
  *) echo 'codex-cli 9.9.9' ;;
esac
SH
    cat > "$T/bin/bb" <<'SH'
#!/bin/sh
record-fixture-env | cmp -s "$FIXTURE_DIR/caller-env" - || exit 2
case "$*" in
  'status --json') printf '{"thread":{"id":"thr_fixture","environment":{"hostId":"%s"}}}\n' "$FIXTURE_HOST_ID" ;;
  *) exit 3 ;;
esac
SH
    chmod +x "$T"/bin/*
}

teardown() {
    if [[ -S "$T/tmux.sock" ]]; then
        tmux -S "$T/tmux.sock" kill-server
    fi
}

start_zaka_tmux_fixture() {
    command -v tmux >/dev/null || skip 'tmux is required for the Zaka transport fixture'
    unset TMUX
    local -a server_env=(PATH="$PATH" FIXTURE_DIR="$T" BB_PROJECT_ID=proj_server BB_THREADING_FIXTURE=unrelated)
    local entry
    for entry in ID=thr_server "STORAGE=$T/server" FUTURE_CONTEXT=server-context; do
        server_env+=("BB_THREAD_$entry")
    done
    printf '%s\n' thr_server "$T/server" server-context proj_server unrelated > "$T/server-env"
    env -i "${server_env[@]}" tmux -S "$T/tmux.sock" -f /dev/null \
        new-session -d -s bootstrap sleep 30

    # Zaka's tmux adapter submits a new-session command through a client.
    # Only the fixture executable runs in the pane.
    cat > "$T/bin/zaka" <<'SH'
#!/bin/sh
case "$1" in
  spawn)
    [ "$2" = --agent ] || exit 2
    case "$3" in claude-code|kimi) ;; *) exit 2 ;; esac
    tmux -S "$FIXTURE_DIR/tmux.sock" new-session -d -s fixture-session \
        "$FIXTURE_DIR/bin/fixture-tmux-agent" "$3" || exit 2
    tmux -S "$FIXTURE_DIR/tmux.sock" wait-for fixture-captured || exit 2
    echo fixture-session ;;
  steer) exit 0 ;;
  *) exit 3 ;;
esac
SH
    cat > "$T/bin/fixture-tmux-agent" <<'SH'
#!/bin/sh
record-fixture-env > "$FIXTURE_DIR/tmux-env"
printf '%s\n' "$1" > "$FIXTURE_DIR/tmux-agent"
tmux -S "$FIXTURE_DIR/tmux.sock" wait-for -S fixture-captured
SH
    chmod +x "$T/bin/zaka" "$T/bin/fixture-tmux-agent"
    export CLAVAIN_ZAKA_BOOT_DELAY=0
}

dispatch_resolved() {
    local model=claude-opus-5-5 producer=gpt-6.1-sol effort=high
    case "$2" in
        codex) model=gpt-6.1-sol producer=claude-sonnet-5-5 ;;
        kimi) model=kimi-code/k3 effort= ;; # it cannot set an effort
    esac
    bash "$DISPATCH" --role "$1" --role-resolved --to "$2" --model "$model" ${effort:+--reasoning-effort "$effort"} \
        --producer-identity "$producer" \
        --resolved-route-json "{\"policy_hash\":\"$POLICY_HASH\",\"producer_model\":\"$producer\"}" \
        -C "$T/repo" -o "$T/out" "${@:3}"
}

dispatch_review() {
    dispatch_resolved "$@" 'Review fixture'
}

assert_isolated() {
    diff -u <(printf '%s\n' unset unset unset unset unrelated) "$1"
}

@test "Claude review child loses the caller identity while its receipt keeps the caller thread" {
    run dispatch_review plan-review claude
    [ "$status" -eq 0 ]
    assert_isolated "$T/child"
    jq -es 'last.thread_id == "thr_fixture"' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "Codex cross-lab review isolates both sandbox probe and provider process" {
    run dispatch_review cross-lab-review codex
    [ "$status" -eq 0 ]
    if [[ "$(uname -s)" == Linux ]]; then
        assert_isolated "$T/sandbox"
    fi
    assert_isolated "$T/exec"
}

@test "Tokenless pooled Claude review fails closed without launching child or invoking retired bb pool exec" {
    export CLAVAIN_BB_DIRECT_POOL=1
    export ANTHROPIC_BASE_URL="$BB_SERVER_URL/api/v1/plugins/account-pool/http"
    run dispatch_review plan-review claude
    [ "$status" -ne 0 ]
    [ ! -e "$T/pool" ]
    [ ! -e "$T/child" ]
    [[ "$output" == *"bb pool exec is retired on Stock BB 0.52.0"* ]]
}

@test "Zaka inherits no caller identity when spawning a review App Server" {
    cat > "$T/bin/zaka" <<'SH'
#!/bin/sh
case "$*" in
  'spawn --help') echo '-transport' ;;
  spawn*)
    record-fixture-env > "$FIXTURE_DIR/zaka"
    echo 'fixture-session' ;;
  steer*) exit 0 ;;
  'status fixture-session --json') printf '{"event_log":"%s/events.jsonl"}\n' "$FIXTURE_DIR" ;;
  *) exit 3 ;;
esac
SH
    chmod +x "$T/bin/zaka"
    run dispatch_review validation codex --via zaka
    [ "$status" -eq 0 ]
    assert_isolated "$T/zaka"
}

@test "Plain Claude child retains the caller identity" {
    run bash "$DISPATCH" --to claude --model claude-opus-5-5 -C "$T/repo" -o "$T/out" 'Fixture'
    [ "$status" -eq 0 ]
    diff -u "$T/caller-env" "$T/child"
}

@test "Plain Codex child retains the caller identity" {
    run bash "$DISPATCH" --to codex --model fixture -C "$T/repo" -o "$T/out" 'Fixture'
    [ "$status" -eq 0 ]
    diff -u "$T/caller-env" "$T/exec"
}

@test "Held Claude and Codex review submits isolate the provider and retain caller attribution" {
    mkdir -m 700 "$T/holds"
    printf '%s\n' 'Review fixture' > "$T/prompt"
    local -a route=(--resolved-profile-ref fixture --resolved-profile-json '{"profile_ref":"fixture"}'
                    --reasoning-effort high)
    local engine held marker
    for engine in claude codex; do
        held="$T/holds/$engine"
        marker=child
        [[ "$engine" != codex ]] || marker=exec
        run dispatch_resolved validation "$engine" "${route[@]}" --prompt-file "$T/prompt" --hold-prompt "$held"
        [ "$status" -eq 0 ]
        [ ! -e "$T/$marker" ]
        run dispatch_resolved validation "$engine" "${route[@]}" --submit-held "$held" \
            --held-manifest-sha256 "$(sha256sum "$held.manifest.json" | cut -d' ' -f1)"
        [ "$status" -eq 0 ]
        jq -e '.state == "completed:0"' "$held.state"
        assert_isolated "$T/$marker"
        jq -es 'last.thread_id == "thr_fixture"' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
    done
}

assert_tmux_review_refused() {
    if [[ -f "$T/tmux-env" ]]; then
        # Reaching the pane was unsafe even if dispatch eventually failed.
        diff -u <(printf '%s\n' unset unset unset unset unrelated) "$T/tmux-env"
    fi
    [ "$status" -ne 0 ]
    [[ "$output" == *'Zaka tmux transport cannot isolate BB identity for this review role'* ]]
    [ ! -e "$T/tmux-agent" ]
    tmux -S "$T/tmux.sock" has-session -t bootstrap
}

@test "Zaka Claude review refuses a pre-existing tmux server before spawning a pane" {
    start_zaka_tmux_fixture
    run dispatch_review validation claude --via zaka
    assert_tmux_review_refused
}

@test "Zaka Kimi review refuses a pre-existing tmux server before spawning a pane" {
    start_zaka_tmux_fixture
    run dispatch_review validation kimi --via zaka
    assert_tmux_review_refused
}

@test "Zaka non-review launch still uses the pre-existing tmux server environment" {
    start_zaka_tmux_fixture
    run bash "$DISPATCH" --to claude-code --via zaka -C "$T/repo" 'Fixture'
    [ "$status" -eq 0 ]
    [ "$(cat "$T/tmux-agent")" = claude-code ]
    diff -u "$T/server-env" "$T/tmux-env"
}

@test "Inherited pool transport cannot skip Claude review identity isolation" {
    DISPATCH_TRANSPORT=pool-exec run dispatch_review plan-review claude
    [ "$status" -eq 0 ]
    assert_isolated "$T/child"
    [ ! -e "$T/pool" ]
}
