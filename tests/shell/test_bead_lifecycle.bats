#!/usr/bin/env bats
# Tests for bead lifecycle reliability — bead_claim, bead_release,
# sprint_close_parent_if_done. Mocks bd to avoid real beads DB.

setup() {
    load test_helper

    TEST_PROJECT="$(mktemp -d)"
    mkdir -p "$TEST_PROJECT/.beads"
    export SPRINT_LIB_PROJECT_DIR="$TEST_PROJECT"
    export HOME="$TEST_PROJECT"

    mkdir -p "$TEST_PROJECT/.claude/plugins/cache"
    export INTERPHASE_ROOT=""
    export INTERLOCK_ROOT=""

    unset _SPRINT_LOADED _GATES_LOADED _PHASE_LOADED _DISCOVERY_LOADED _LIB_LOADED

    BD_CALL_LOG="$TEST_PROJECT/bd_calls.log"
    export BD_CALL_LOG

    CLOSE_GATE_LOG="$TEST_PROJECT/close_gate_calls.log"
    export CLOSE_GATE_LOG
    unset CLOSE_GATE_BLOCK_BEAD
    export SPRINT_CLOSE_GATE="$TEST_PROJECT/bead-close-gate"
    cat > "$SPRINT_CLOSE_GATE" <<'GATEEOF'
#!/usr/bin/env bash
set -euo pipefail
echo "gate $*" >> "$CLOSE_GATE_LOG"
if [[ "${CLOSE_GATE_BLOCK_BEAD:-}" == "$1" ]]; then
    exit 1
fi
bd close "$1" --reason="${2:-}"
GATEEOF
    chmod +x "$SPRINT_CLOSE_GATE"

    # State store for mock bd set-state / bd state
    BD_STATE_DIR="$TEST_PROJECT/bd_state"
    mkdir -p "$BD_STATE_DIR"
    export BD_STATE_DIR
}

teardown() {
    rm -rf "$TEST_PROJECT" 2>/dev/null || true
    unset -f bd 2>/dev/null || true
}

_source_sprint_lib() {
    unset _SPRINT_LOADED _GATES_LOADED _PHASE_LOADED _DISCOVERY_LOADED _LIB_LOADED
    source "$HOOKS_DIR/lib-sprint.sh"
}

# ═══════════════════════════════════════════════════════════════════
# Mock bd that tracks calls and simulates set-state / state
# ═══════════════════════════════════════════════════════════════════

_mock_bd_with_state() {
    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            set-state)
                local bead_id="$2"
                local kv="$3"
                local key="${kv%%=*}"
                local val="${kv#*=}"
                mkdir -p "$BD_STATE_DIR/$bead_id"
                echo "$val" > "$BD_STATE_DIR/$bead_id/$key"
                ;;
            state)
                local bead_id="$2"
                local key="$3"
                if [[ -f "$BD_STATE_DIR/$bead_id/$key" ]]; then
                    cat "$BD_STATE_DIR/$bead_id/$key"
                else
                    echo "(no ${key} state set)"
                fi
                ;;
            update)
                # bead_claim/bead_release write claim state via
                # `bd update <id> --add-label "dimension:value"` (real bd's
                # `bd state` reads state dimensions back out of labels — see
                # `bd state --help`). Persist each --add-label pair into the
                # same $BD_STATE_DIR backing store the `state` case above
                # reads from, so claim/release round-trip correctly.
                local bead_id="$2"
                shift 2
                while [[ $# -gt 0 ]]; do
                    case "$1" in
                        --add-label)
                            local kv="$2"
                            local key="${kv%%:*}"
                            local val="${kv#*:}"
                            mkdir -p "$BD_STATE_DIR/$bead_id"
                            echo "$val" > "$BD_STATE_DIR/$bead_id/$key"
                            shift 2
                            ;;
                        --remove-label)
                            shift 2
                            ;;
                        --claim)
                            shift
                            ;;
                        *)
                            shift
                            ;;
                    esac
                done
                ;;
            close)
                echo "closed $2" >> "$BD_CALL_LOG"
                ;;
            show)
                # Override per-test via BD_SHOW_OUTPUT
                if [[ -n "${BD_SHOW_OUTPUT:-}" ]]; then
                    echo "$BD_SHOW_OUTPUT"
                fi
                ;;
        esac
        return 0
    }
    export -f bd
}

# ═══════════════════════════════════════════════════════════════════
# bead_claim tests
# ═══════════════════════════════════════════════════════════════════

@test "bead_claim: first claim succeeds" {
    _mock_bd_with_state
    _source_sprint_lib

    run bead_claim "iv-test1" "session-abc"
    assert_success

    # Verify state was set
    [[ "$(cat "$BD_STATE_DIR/iv-test1/claimed_by")" == "session-abc" ]]
    [[ -n "$(cat "$BD_STATE_DIR/iv-test1/claimed_at")" ]]
}

@test "bead_claim: same session re-claim is idempotent" {
    _mock_bd_with_state
    _source_sprint_lib

    bead_claim "iv-test2" "session-abc"
    run bead_claim "iv-test2" "session-abc"
    assert_success
}

@test "bead_claim: different session gets conflict" {
    # Mock bd update --claim to fail with "already claimed" on second call
    local claim_count_file="$TEST_PROJECT/claim_count"
    echo "0" > "$claim_count_file"
    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            set-state)
                local bead_id="$2" kv="$3"
                local key="${kv%%=*}" val="${kv#*=}"
                mkdir -p "$BD_STATE_DIR/$bead_id"
                echo "$val" > "$BD_STATE_DIR/$bead_id/$key"
                ;;
            state)
                local bead_id="$2" key="$3"
                if [[ -f "$BD_STATE_DIR/$bead_id/$key" ]]; then
                    cat "$BD_STATE_DIR/$bead_id/$key"
                else
                    echo "(no ${key} state set)"
                fi
                ;;
            update)
                local count
                count=$(cat "$claim_count_file")
                echo $(( count + 1 )) > "$claim_count_file"
                if (( count >= 1 )); then
                    echo "already claimed by another agent" >&2
                    return 1
                fi
                return 0
                ;;
        esac
        return 0
    }
    export -f bd
    _source_sprint_lib

    bead_claim "iv-test3" "session-abc"

    run bead_claim "iv-test3" "session-xyz"
    assert_failure
    assert_output --partial "already claimed"
}

@test "bead_claim: stale claim (>2h) gets overridden" {
    _mock_bd_with_state
    _source_sprint_lib

    bead_claim "iv-test4" "session-old"

    # Set claimed_at to 3 hours ago
    local three_hours_ago=$(( $(date +%s) - 10800 ))
    echo "$three_hours_ago" > "$BD_STATE_DIR/iv-test4/claimed_at"

    run bead_claim "iv-test4" "session-new"
    assert_success

    # Verify new session owns the claim
    [[ "$(cat "$BD_STATE_DIR/iv-test4/claimed_by")" == "session-new" ]]
}

# Helper: create a fake bd executable on PATH that refuses unattributed claims
_install_policy_fake_bd() {
    local bin_dir="$TEST_PROJECT/fake_bin"
    mkdir -p "$bin_dir"
    cat > "$bin_dir/bd" <<'FAKEBD'
#!/usr/bin/env bash
set -euo pipefail
echo "bd $*" >> "$BD_CALL_LOG"
actor=""
args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --actor) actor="$2"; shift 2 ;;
        --actor=*) actor="${1#--actor=}"; shift ;;
        *) args+=("$1"); shift ;;
    esac
done
cmd="${args[0]:-}"
case "$cmd" in
    state)
        bead_id="${args[1]}"
        key="${args[2]}"
        if [[ -f "$BD_STATE_DIR/$bead_id/$key" ]]; then
            cat "$BD_STATE_DIR/$bead_id/$key"
        else
            echo "(no ${key} state set)"
        fi
        ;;
    update)
        bead_id="${args[1]}"
        has_claim=0
        for tok in "${args[@]:2}"; do
            [[ "$tok" == "--claim" ]] && has_claim=1
        done
        if [[ "$has_claim" -eq 1 ]]; then
            if [[ -n "${FAKE_CLAIM_ERROR:-}" ]]; then
                echo "$FAKE_CLAIM_ERROR" >&2
                exit 1
            fi
            tid="${actor:-${T3CODE_THREAD_ID:-${BB_THREAD_ID:-}}}"
            if [[ ! "$tid" =~ ^(thr_[a-z0-9]{10}|[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$ ]]; then
                echo "Claim needs thread id. Pass --actor or set T3CODE_THREAD_ID/BB_THREAD_ID." >&2
                exit 1
            fi
        fi
        i=2
        while [[ $i -lt ${#args[@]} ]]; do
            case "${args[$i]}" in
                --add-label)
                    kv="${args[$((i+1))]}"
                    key="${kv%%:*}"
                    val="${kv#*:}"
                    mkdir -p "$BD_STATE_DIR/$bead_id"
                    echo "$val" > "$BD_STATE_DIR/$bead_id/$key"
                    i=$((i+2))
                    ;;
                --remove-label)
                    i=$((i+2))
                    ;;
                *)
                    i=$((i+1))
                    ;;
            esac
        done
        ;;
esac
FAKEBD
    chmod +x "$bin_dir/bd"
    export PATH="$bin_dir:$PATH"
}

@test "bead_claim: succeeds under claim policy when thread env is set" {
    _install_policy_fake_bd
    _source_sprint_lib

    unset BB_THREAD_ID BD_ACTOR BEADS_ACTOR
    export T3CODE_THREAD_ID="11111111-1111-4111-8111-111111111111"
    run bead_claim "iv-policy1" "session-t3"
    assert_success
    [[ "$(cat "$BD_STATE_DIR/iv-policy1/claimed_by")" == "session-t3" ]]

    unset T3CODE_THREAD_ID
    export BB_THREAD_ID="thr_test000002"
    run bead_claim "iv-policy2" "session-bb"
    assert_success
    [[ "$(cat "$BD_STATE_DIR/iv-policy2/claimed_by")" == "session-bb" ]]
}

@test "bead_claim: propagates missing thread id refusal immediately without lock-contention retry" {
    _install_policy_fake_bd
    _source_sprint_lib

    unset T3CODE_THREAD_ID BB_THREAD_ID BD_ACTOR BEADS_ACTOR
    run bead_claim "iv-policy3" "session-unattributed"
    [ "$status" -eq 2 ]
    assert_output --partial "Claim needs thread id"
    [[ "$output" != *"lock contention"* ]]

    # Must not retry a policy refusal as lock contention.
    local update_calls
    update_calls=$(grep -c "^bd update iv-policy3 --claim" "$BD_CALL_LOG")
    [[ "$update_calls" -eq 1 ]]
}

@test "bead_claim: a missing issue named wf-lock is not contention" {
    _install_policy_fake_bd
    _source_sprint_lib
    export FAKE_CLAIM_ERROR='no issue found matching "wf-lock"'
    run bead_claim "wf-lock" "session-lock"
    [ "$status" -eq 2 ]
    assert_output --partial "$FAKE_CLAIM_ERROR"
    [[ "$(grep -c -- '--claim' "$BD_CALL_LOG")" -eq 1 ]]
}

@test "bead_claim: still retries genuine lock contention" {
    local attempt_file="$TEST_PROJECT/lock_attempts"
    echo "0" > "$attempt_file"
    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            state) echo "(no ${3} state set)" ;;
            update)
                local count
                count=$(cat "$attempt_file")
                echo $(( count + 1 )) > "$attempt_file"
                if (( count == 0 )); then
                    echo "database is locked" >&2
                    return 1
                fi
                return 0
                ;;
        esac
    }
    export -f bd
    _source_sprint_lib

    run bead_claim "iv-lock1" "session-lock"
    assert_success
    [[ "$(cat "$attempt_file")" -eq 2 ]]
}

# ═══════════════════════════════════════════════════════════════════
# Self-dispatch refusal propagation (lib-dispatch.sh + auto-stop-actions.sh)
# ═══════════════════════════════════════════════════════════════════

@test "dispatch_attempt_claim: stops immediately on policy refusal, refunds cap, and propagates stderr" {
    _assert_dispatch_refused "Claim needs thread id"
}

@test "dispatch_attempt_claim: lock file permission errors refund the reservation" {
    export FAKE_CLAIM_ERROR="open tracker lock file: permission denied"
    _assert_dispatch_refused "$FAKE_CLAIM_ERROR"
}

_assert_dispatch_refused() {
    _install_policy_fake_bd
    unset _DISPATCH_LOADED _SPRINT_LOADED _GATES_LOADED _PHASE_LOADED _DISCOVERY_LOADED _LIB_LOADED
    source "$HOOKS_DIR/lib-dispatch.sh"

    local cap_file="$TEST_PROJECT/dispatch_cap"
    echo "0" > "$cap_file"
    export DISPATCH_LOG="$TEST_PROJECT/dispatch-log.jsonl"

    intercore_remote_authority() { return 1; }
    _dispatch_review_pressure() { echo "0"; }
    _dispatch_counter_get() {
        if [[ "$1" == "dispatch_count" ]]; then
            cat "$cap_file"
        else
            echo "0"
        fi
    }
    intercore_state_set() {
        if [[ "$1" == "dispatch_count" ]]; then
            echo "$3" | jq -r '.count' > "$cap_file"
        fi
        return 0
    }
    discovery_scan_beads() {
        echo '[{"id":"iv-c1","score":90},{"id":"iv-c2","score":80},{"id":"iv-c3","score":70}]'
    }
    dispatch_rescore() { echo "$1"; }

    unset T3CODE_THREAD_ID BB_THREAD_ID BD_ACTOR BEADS_ACTOR
    run dispatch_attempt_claim "session-self"
    [ "$status" -eq 2 ]
    assert_output --partial "$1"

    # Must stop after the first refusal (1 bd update --claim, not 6).
    local claim_calls
    claim_calls=$(grep -c -- "--claim" "$BD_CALL_LOG")
    [[ "$claim_calls" -eq 1 ]]

    # Must log claim_refused, never race_lost or exhausted, and refund cap to 0.
    grep -q '"outcome":"claim_refused"' "$DISPATCH_LOG"
    ! grep -q '"outcome":"race_lost"' "$DISPATCH_LOG"
    ! grep -q '"outcome":"exhausted"' "$DISPATCH_LOG"
    [[ "$(cat "$cap_file")" -eq 0 ]]
}

@test "dispatch_attempt_claim: succeeds under policy when thread env is set" {
    _install_policy_fake_bd
    unset _DISPATCH_LOADED _SPRINT_LOADED _GATES_LOADED _PHASE_LOADED _DISCOVERY_LOADED _LIB_LOADED
    source "$HOOKS_DIR/lib-dispatch.sh"

    local cap_file="$TEST_PROJECT/dispatch_cap"
    echo "0" > "$cap_file"
    export DISPATCH_LOG="$TEST_PROJECT/dispatch-log.jsonl"

    intercore_remote_authority() { return 1; }
    _dispatch_review_pressure() { echo "0"; }
    _dispatch_counter_get() {
        if [[ "$1" == "dispatch_count" ]]; then
            cat "$cap_file"
        else
            echo "0"
        fi
    }
    intercore_state_set() {
        if [[ "$1" == "dispatch_count" ]]; then
            echo "$3" | jq -r '.count' > "$cap_file"
        fi
        return 0
    }
    discovery_scan_beads() {
        echo '[{"id":"iv-c1","score":90},{"id":"iv-c2","score":80}]'
    }
    dispatch_rescore() { echo "$1"; }

    unset BB_THREAD_ID BD_ACTOR BEADS_ACTOR
    export T3CODE_THREAD_ID="11111111-1111-4111-8111-111111111111"
    run dispatch_attempt_claim "session-self"
    assert_success
    assert_output "iv-c1|90"
    [[ "$(cat "$cap_file")" -eq 1 ]]
}

@test "auto-stop-actions: surfaces self-dispatch claim refusal instead of hiding it" {
    local fake_bin="$TEST_PROJECT/fake_bin"
    mkdir -p "$fake_bin"

    # Fake bd: empty WIP list, 3 ready candidates, refuses --claim without thread id.
    cat > "$fake_bin/bd" <<'FAKEBD'
#!/usr/bin/env bash
set -euo pipefail
echo "bd $*" >> "$BD_CALL_LOG"
case "${1:-}" in
    list)
        if [[ "$*" == *"--status=in_progress"* ]]; then
            echo '[]'
        else
            echo '[{"id":"iv-sd1","title":"One","priority":1,"status":"open"},{"id":"iv-sd2","title":"Two","priority":2,"status":"open"},{"id":"iv-sd3","title":"Three","priority":3,"status":"open"}]'
        fi
        ;;
    dep)
        echo '[]'
        ;;
    show)
        echo '{"labels":[]}'
        ;;
    state)
        echo "(no ${3:-state} state set)"
        ;;
    update)
        for tok in "$@"; do
            if [[ "$tok" == "--claim" ]]; then
                tid="${T3CODE_THREAD_ID:-${BB_THREAD_ID:-}}"
                if [[ ! "$tid" =~ ^(thr_[a-z0-9]{10}|[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$ ]]; then
                    echo "Claim needs thread id. Set T3CODE_THREAD_ID or BB_THREAD_ID." >&2
                    exit 1
                fi
            fi
        done
        ;;
esac
FAKEBD
    chmod +x "$fake_bin/bd"

    # Fake ic: healthy, tracks dispatch_count state, allows sentinels.
    local ic_state_dir="$TEST_PROJECT/ic_state"
    mkdir -p "$ic_state_dir"
    cat > "$fake_bin/ic" <<FAKEIC
#!/usr/bin/env bash
set -euo pipefail
case "\${1:-}" in
    health) exit 0 ;;
    sentinel) exit 0 ;;
    state)
        case "\${2:-}" in
            get)
                f="$ic_state_dir/\${3}_\${4}"
                if [[ -f "\$f" ]]; then cat "\$f"; exit 0; else exit 1; fi
                ;;
            set)
                cat > "$ic_state_dir/\${3}_\${4}"
                exit 0
                ;;
            list) exit 0 ;;
        esac
        ;;
esac
exit 0
FAKEIC
    chmod +x "$fake_bin/ic"

    local fake_interphase="$TEST_PROJECT/fake_interphase"
    mkdir -p "$fake_interphase/hooks"
    cat > "$fake_interphase/hooks/lib-discovery.sh" <<'DISCEOF'
discovery_scan_beads() {
    echo '[{"id":"iv-sd1","score":90,"status":"open"},{"id":"iv-sd2","score":80,"status":"open"},{"id":"iv-sd3","score":70,"status":"open"}]'
}
DISCEOF

    local transcript="$TEST_PROJECT/transcript.jsonl"
    printf '{"type":"assistant","message":{"content":"bd close iv-prev1 completed."}}\n' > "$transcript"
    mkdir -p "$TEST_PROJECT/.claude"
    touch "$TEST_PROJECT/.claude/clavain.no-goalcadence" "$TEST_PROJECT/.claude/clavain.no-autocompound" "$TEST_PROJECT/.claude/clavain.no-driftcheck"

    local hook_input
    hook_input=$(jq -n --arg sid "sess-stop-refusal" --arg tp "$transcript" '{session_id:$sid, transcript_path:$tp}')

    local out_file="$TEST_PROJECT/stop.out"
    local err_file="$TEST_PROJECT/stop.err"
    (
        cd "$TEST_PROJECT"
        unset T3CODE_THREAD_ID BB_THREAD_ID BD_ACTOR BEADS_ACTOR CLAUDE_CODE_ENTRYPOINT
        export PATH="$fake_bin:$PATH"
        export INTERPHASE_ROOT="$fake_interphase"
        export CLAVAIN_SELF_DISPATCH="true"
        export DISCOVERY_PROJECT_DIR="$TEST_PROJECT"
        export INTERCORE_BIN="$fake_bin/ic"
        bash "$HOOKS_DIR/auto-stop-actions.sh" <<< "$hook_input" >"$out_file" 2>"$err_file"
    )

    # Stop hook emits block JSON reporting the refusal AND stderr contains the refusal.
    grep -q "Self-dispatch halted: bead claim refused" "$out_file"
    grep -q "Claim needs thread id" "$out_file"
    grep -q "Claim needs thread id" "$err_file"

    # Only one refused claim attempt (not 6 retries).
    local claim_calls
    claim_calls=$(grep -c -- "--claim" "$BD_CALL_LOG")
    [[ "$claim_calls" -eq 1 ]]
}

# ═══════════════════════════════════════════════════════════════════
# bead_release tests
# ═══════════════════════════════════════════════════════════════════

@test "bead_release: clears claim state" {
    _mock_bd_with_state
    _source_sprint_lib

    export CLAUDE_SESSION_ID="session-abc"
    bead_claim "iv-test5" "session-abc"
    bead_release "iv-test5"

    # Verify state was cleared (sentinel values — bd rejects empty)
    [[ "$(cat "$BD_STATE_DIR/iv-test5/claimed_by")" == "released" ]]
    [[ "$(cat "$BD_STATE_DIR/iv-test5/claimed_at")" == "0" ]]
}

# ═══════════════════════════════════════════════════════════════════
# sprint_close_parent_if_done tests
# ═══════════════════════════════════════════════════════════════════

@test "sprint_close_parent_if_done: closes parent when all children done" {
    _source_sprint_lib

    # Mock bd show to return parent + all-closed children
    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            show)
                if [[ "$2" == "iv-child" ]]; then
                    cat <<'SHOWEOF'
iv-child: Child bead (OPEN, P2)
PARENT
  ↑ ✓ iv-parent: Parent epic
CHILDREN
SHOWEOF
                elif [[ "$2" == "iv-parent" ]]; then
                    cat <<'SHOWEOF'
iv-parent: Parent epic (OPEN, P1)
CHILDREN
  ↳ ✓ iv-child: Child bead
  ↳ ✓ iv-other: Other child
SHOWEOF
                fi
                ;;
            close)
                echo "closed $2" >> "$BD_CALL_LOG"
                ;;
        esac
        return 0
    }
    export -f bd

    run sprint_close_parent_if_done "iv-child"
    [ "$status" -eq 0 ]
    [ "$output" = "iv-parent" ]

    # Verify bd close was called on parent
    grep -q "closed iv-parent" "$BD_CALL_LOG"
    grep -q "gate iv-parent" "$CLOSE_GATE_LOG"
}

@test "sprint_close_parent_if_done: skips parent rejected by canonical gate" {
    _source_sprint_lib

    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            show)
                if [[ "$2" == "iv-child" ]]; then
                    cat <<'SHOWEOF'
iv-child: Child bead (OPEN, P2)
PARENT
  ↑ ✓ iv-parent: Parent epic
SHOWEOF
                elif [[ "$2" == "iv-parent" ]]; then
                    cat <<'SHOWEOF'
iv-parent: Parent epic (OPEN, P1)
CHILDREN
  ↳ ✓ iv-child: Child bead
SHOWEOF
                fi
                ;;
            close)
                echo "closed $2" >> "$BD_CALL_LOG"
                ;;
        esac
        return 0
    }
    export -f bd
    export CLOSE_GATE_BLOCK_BEAD="iv-parent"

    run sprint_close_parent_if_done "iv-child"
    [ "$status" -eq 0 ]
    [[ "$output" == *"skipped iv-parent"* ]]
    grep -q "gate iv-parent" "$CLOSE_GATE_LOG"
    run grep -q "closed iv-parent" "$BD_CALL_LOG"
    [ "$status" -ne 0 ]
}

@test "sprint_close_parent_if_done: keeps parent open when children remain" {
    _source_sprint_lib

    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            show)
                if [[ "$2" == "iv-child" ]]; then
                    cat <<'SHOWEOF'
iv-child: Child bead (OPEN, P2)
PARENT
  ↑ ✓ iv-parent: Parent epic
SHOWEOF
                elif [[ "$2" == "iv-parent" ]]; then
                    # One open child (○ = open)
                    cat <<'SHOWEOF'
iv-parent: Parent epic (OPEN, P1)
CHILDREN
  ↳ ✓ iv-child: Child bead
  ↳ ○ iv-other: Still open child
SHOWEOF
                fi
                ;;
            close)
                echo "closed $2" >> "$BD_CALL_LOG"
                ;;
        esac
        return 0
    }
    export -f bd

    run sprint_close_parent_if_done "iv-child"
    assert_success
    assert_output ""

    # Verify bd close was NOT called
    ! grep -q "closed iv-parent" "$BD_CALL_LOG" 2>/dev/null
}

@test "sprint_close_parent_if_done: no-op when bead has no parent" {
    _source_sprint_lib

    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            show)
                # No PARENT section
                cat <<'SHOWEOF'
iv-orphan: Orphan bead (OPEN, P2)
DESCRIPTION
  Some description
SHOWEOF
                ;;
        esac
        return 0
    }
    export -f bd

    run sprint_close_parent_if_done "iv-orphan"
    assert_success
    assert_output ""
}

@test "sprint_close_parent_if_done: skips already-closed parent" {
    _source_sprint_lib

    bd() {
        echo "bd $*" >> "$BD_CALL_LOG"
        case "$1" in
            show)
                if [[ "$2" == "iv-child" ]]; then
                    cat <<'SHOWEOF'
iv-child: Child bead (OPEN, P2)
PARENT
  ↑ ✓ iv-parent: Parent epic
SHOWEOF
                elif [[ "$2" == "iv-parent" ]]; then
                    # Parent already CLOSED
                    cat <<'SHOWEOF'
iv-parent: Parent epic (CLOSED, P1)
CHILDREN
  ↳ ✓ iv-child: Child bead
SHOWEOF
                fi
                ;;
            close)
                echo "closed $2" >> "$BD_CALL_LOG"
                ;;
        esac
        return 0
    }
    export -f bd

    run sprint_close_parent_if_done "iv-child"
    assert_success
    assert_output ""

    ! grep -q "closed iv-parent" "$BD_CALL_LOG" 2>/dev/null
}
