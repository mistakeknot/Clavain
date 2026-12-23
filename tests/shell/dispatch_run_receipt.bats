#!/usr/bin/env bats
# A governed dispatch appends one attribution receipt (JSONL, schema_version 1)
# per run. It carries identifiers and counts only, and a failure to write it
# never changes the dispatch exit status.

setup() {
    # Each fixture selects its own policy and context, independent of its parent.
    unset CLAVAIN_ROUTING_POLICY CLAVAIN_DECISION_CONTEXT CLAVAIN_SELECTED_ROOT
    load test_helper
    ROOT="$BATS_TEST_DIRNAME/../.."
    DISPATCH="$ROOT/scripts/dispatch.sh"
    T="$(mktemp -d)"
    mkdir -p "$T/bin" "$T/repo"
    git -C "$T/repo" init -q
    printf 'x\n' > "$T/repo/f.txt"
    git -C "$T/repo" -c user.name=t -c user.email=t@t add f.txt
    git -C "$T/repo" -c user.name=t -c user.email=t@t commit -q -m base
    printf 'SECRET-PROMPT-TEXT\n' > "$T/prompt.md"
    printf '{"decision":"x"}\n' > "$T/ctx.json"
    POLICY_HASH="$(sha256sum "$ROOT/config/routing.yaml" | awk '{print $1}')"
    # Fake `ic` accepts every call; fake `claude` answers with one result event.
    printf '#!/usr/bin/env bash\nexit "${FAKE_IC_EXIT:-0}"\n' > "$T/bin/ic"
    cat > "$T/bin/claude" <<'FAKE'
#!/usr/bin/env bash
cat > /dev/null
if [[ -n "${FAKE_SLEEP:-}" ]]; then echo $$ > "$FAKE_PIDFILE"; sleep "$FAKE_SLEEP" & wait $!; fi
jq -cn --arg body "${FAKE_BODY:-done}" --argjson u "${FAKE_USAGE:-null}" '{type:"result",subtype:"success",is_error:false,result:$body} + (if $u then {usage:$u} else {} end)'
exit "${FAKE_EXIT:-0}"
FAKE
    chmod +x "$T/bin/ic" "$T/bin/claude"
    export PATH="$T/bin:$PATH"
    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$T/state/receipts.jsonl"
    unset CLAVAIN_BEAD_ID BB_THREAD_ID BB_ENVIRONMENT_ID BB_PROJECT_ID BB_CLI
    unset CLAUDE_SESSION_ID CODEX_THREAD_ID DISPATCH_SESSION_ID
}

teardown() { rm -rf "$T"; }

governed() {
    bash "$DISPATCH" --role validation --role-resolved --resolved-profile-ref p1 \
        --resolved-route-json "{\"policy_hash\":\"$POLICY_HASH\"}" \
        --resolved-profile-json '{"profile_ref":"p1"}' --producer-identity prod-model \
        --to claude --model m1 --reasoning-effort high -C "$T/repo" \
        --prompt-file "$T/prompt.md" -o "$T/out.md" "$@"
}

fake_bb_context() {
    git -C "$T/repo" switch -qc feature
    export BB_ENVIRONMENT_ID=env_fixture BB_PROJECT_ID=proj_fixture
    export FAKE_REPO_DIR="$T/repo"
    cat > "$T/bin/bb" <<'FAKE'
#!/usr/bin/env bash
case "$1 $2" in
    'environment show')
        jq -cn --arg path "$FAKE_REPO_DIR" \
            '{id:"env_fixture",projectId:"proj_fixture",path:$path,branchName:"feature",defaultBranch:"main"}'
        ;;
    'project show')
        jq -cn --arg project "${FAKE_PROJECT:-Product Suite}" \
            '{id:"proj_fixture",kind:"standard",name:$project}'
        ;;
    'pull-request show')
        jq -cn --arg url "${FAKE_PR_URL:-https://github.com/Example/Widget/pull/17}" \
            '{outcome:"available",pullRequest:{url:$url,number:17,headRefName:"feature",state:"open"}}'
        ;;
    *) exit 1 ;;
esac
FAKE
    chmod +x "$T/bin/bb"
}

@test "receipt binds reporting project and PR to the dispatch checkout without remote credentials" {
    fake_bb_context
    git -C "$T/repo" remote add origin \
        'https://fixture-user:fixture-password@github.com/Example/Widget.git?auth=fixture-query'
    run governed
    [ "$status" -eq 0 ]
    jq -e '.project == "Product Suite" and .repository == "Example/Widget" and .pr_number == 17' \
        "$CLAVAIN_DISPATCH_RECEIPT_FILE"
    ! grep -q 'fixture-password\|fixture-query\|github.com' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "a failure to record the launch is receipted with the checkout attribution" {
    git -C "$T/repo" remote add origin 'git@github.com:Example/Widget.git'
    FAKE_IC_EXIT=1 run governed
    [ "$status" -eq 1 ]
    [[ "$output" == *"cannot persist started routing decision"* ]]
    jq -e '.outcome == "failed" and .exit_code == 1 and .repository == "Example/Widget" and
        has("project") and .project == null and has("pr_number") and .pr_number == null' \
        "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "Personal and a PR on another repository do not supply attribution" {
    fake_bb_context
    git -C "$T/repo" remote add origin 'ssh://git@github.com/Example/Widget.git'
    FAKE_PROJECT=Personal FAKE_PR_URL=https://github.com/Other/Widget/pull/17 run governed
    [ "$status" -eq 0 ]
    jq -e '.project == null and .repository == "Example/Widget" and .pr_number == null' \
        "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "an unrelated BB checkout and multiple origin URLs leave attribution null" {
    fake_bb_context
    git -C "$T/repo" remote add origin 'git@github.com:Example/Widget.git'
    git -C "$T/repo" remote set-url --add origin 'git@github.com:Other/Widget.git'
    FAKE_REPO_DIR="$T" run governed
    [ "$status" -eq 0 ]
    jq -e 'has("project") and has("repository") and has("pr_number") and
        .project == null and .repository == null and .pr_number == null' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "a validated review target overrides the BB pull request as a repository and number pair" {
    fake_bb_context
    git -C "$T/repo" remote add origin 'git@github.com:Example/Widget.git'
    git -C "$T/repo" -c user.name=t -c user.email=t@t commit -q --allow-empty -m head
    head="$(git -C "$T/repo" rev-parse HEAD)"
    base="$(git -C "$T/repo" rev-parse HEAD^)"
    export CLAVAIN_REVIEW_RECEIPT_DIR="$T/reviews"

    for repo in Example/Widget Other/Widget; do
        FAKE_BODY=$'Findings: none\n\nVERDICT: PASS' run governed --role cross-lab-review \
            --producer-identity gpt-6.2-sol --model claude-opus-5-5 \
            --repo "$repo" --repo-id R_test --pr 23 --head "$head" --base "$base"
        [ "$status" -eq 0 ]
        receipt="$T/reviews/${repo//\//__}/23-$head.json"
        tail -1 "$CLAVAIN_DISPATCH_RECEIPT_FILE" | jq -e --slurpfile review "$receipt" --arg repo "$repo" '
            {project, repository, pr_number} == ($review[0] | {project, repository, pr_number}) and
            .repository == $repo and .pr_number == 23 and
            .project == (if $repo == "Example/Widget" then "Product Suite" else null end)
        '
    done
}

@test "a governed dispatch appends one receipt with the attribution fields" {
    CLAVAIN_DECISION_CONTEXT="$T/ctx.json" BB_THREAD_ID=thr_x CLAUDE_SESSION_ID=sess_1 \
        run governed --bead mk-test
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$T/state/receipts.jsonl")" -eq 1 ]
    r="$(cat "$T/state/receipts.jsonl")"
    [ "$(jq -r .schema_version <<< "$r")" = 1 ]
    [ "$(jq -r .role <<< "$r")" = validation ]
    [ "$(jq -r .backend <<< "$r")" = claude ]
    [ "$(jq -r .model <<< "$r")" = m1 ]
    [ "$(jq -r .effort <<< "$r")" = high ]
    [ "$(jq -r .producer_identity <<< "$r")" = prod-model ]
    [ "$(jq -r .bead_id <<< "$r")" = mk-test ]
    [ "$(jq -r .thread_id <<< "$r")" = thr_x ]
    [ "$(jq -r .session_id <<< "$r")" = sess_1 ]
    [ "$(jq -r .outcome <<< "$r")" = completed ]
    [ "$(jq -r .decision_context_sha256 <<< "$r")" = "$(sha256sum "$T/ctx.json" | awk '{print $1}')" ]
    jq -e '.started_at | test("^[0-9]{4}-.*Z$")' <<< "$r" >/dev/null
    jq -e '.ended_at | test("^[0-9]{4}-.*Z$")' <<< "$r" >/dev/null
}

@test "receipt holds no prompt text and absent bead and thread are null" {
    run governed
    [ "$status" -eq 0 ]
    r="$(cat "$T/state/receipts.jsonl")"
    [ "$(jq -r .bead_id <<< "$r")" = null ]
    [ "$(jq -r .thread_id <<< "$r")" = null ]
    [ "$(jq -r .decision_context_sha256 <<< "$r")" = null ]
    ! grep -q 'SECRET-PROMPT-TEXT' "$T/state/receipts.jsonl"
}

@test "run receipt emits a checked head and omits an unbound head" {
    run governed --round-head aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
    [ "$status" -eq 0 ]
    [ "$(jq -r .head_sha "$T/state/receipts.jsonl")" = aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ]
    run governed
    [ "$status" -eq 0 ]
    tail -1 "$T/state/receipts.jsonl" | jq -e 'has("head_sha") | not'
}

@test "a failed backend records outcome failed and keeps its exit status" {
    FAKE_EXIT=3 run governed
    [ "$status" -ne 0 ]
    [ "$(jq -r .outcome "$T/state/receipts.jsonl")" = failed ]
}

@test "an unwritable receipt location never changes the dispatch result" {
    printf 'file\n' > "$T/blocker"
    CLAVAIN_DISPATCH_RECEIPT_FILE="$T/blocker/sub/receipts.jsonl" run governed
    [ "$status" -eq 0 ]
}

@test "an ungoverned dispatch writes no receipt" {
    run bash "$DISPATCH" --to claude --model m1 -C "$T/repo" --prompt-file "$T/prompt.md" -o "$T/out.md"
    [ "$status" -eq 0 ]
    [ ! -e "$T/state/receipts.jsonl" ]
}

@test "the receipt directory is created 0700 and the file 0600 whatever the umask" {
    umask 022
    run governed
    [ "$status" -eq 0 ]
    [ "$(stat -c %a "$T/state")" = 700 ]
    [ "$(stat -c %a "$T/state/receipts.jsonl")" = 600 ]
}

@test "concurrent appends with very large records stay one valid JSON object per line" {
    source "$ROOT/scripts/lib-dispatch-audit.sh"
    ROLE=validation ENGINE=claude REASONING_EFFORT=high
    MODEL="$(head -c 24576 /dev/zero | tr '\0' 'm')"
    export ROLE ENGINE REASONING_EFFORT MODEL
    n=40
    for i in $(seq 1 $n); do
        ( _write_dispatch_run_receipt 0 ) &
    done
    wait
    [ "$(wc -l < "$T/state/receipts.jsonl")" -eq $n ]
    [ "$(jq -c . "$T/state/receipts.jsonl" | wc -l)" -eq $n ]
}

@test "a TERM-signalled run is receipted once as failed with the signal status" {
    FAKE_PIDFILE="$T/claude.pid" FAKE_SLEEP=30 governed >/dev/null 2>&1 &
    pid=$!
    for _ in $(seq 1 50); do [ -s "$T/claude.pid" ] && break; sleep 0.2; done
    [ -s "$T/claude.pid" ]
    pkill -TERM -P "$pid"
    kill -TERM "$(cat "$T/claude.pid")" 2>/dev/null || true
    wait "$pid" || true
    [ "$(wc -l < "$T/state/receipts.jsonl")" -eq 1 ]
    [ "$(jq -r .outcome "$T/state/receipts.jsonl")" = failed ]
    [ "$(jq -r .exit_code "$T/state/receipts.jsonl")" -ne 0 ]
}

@test "without flock no receipt is written, nothing is corrupted and the status is preserved" {
    mkdir -p "$T/nolock"
    for tool in bash jq date sha256sum awk sed head dirname mkdir sleep cat wc tr rm seq mktemp; do
        ln -s "$(command -v $tool)" "$T/nolock/$tool"
    done
    export ROOT
    run env PATH="$T/nolock" bash -c '
        command -v flock && exit 9
        source "$ROOT/scripts/lib-dispatch-audit.sh"
        ROLE=validation ENGINE=claude REASONING_EFFORT=high
        export ROLE ENGINE REASONING_EFFORT
        _write_dispatch_run_receipt 0 && exit 8
        exit 3
    '
    [ "$status" -eq 3 ]
    [ ! -s "$T/state/receipts.jsonl" ]
}

@test "TERM while the receipt append waits on the lock leaves exit status and receipt in agreement" {
    command -v flock >/dev/null
    mkdir -p "$T/state"
    ( exec 8>>"$T/state/receipts.jsonl.lock"; flock 8; sleep 8 ) &
    holder=$!
    sleep 0.5
    governed >/dev/null 2>&1 &
    pid=$!
    # The wrapper has finished the model run and blocks on the receipt lock.
    sleep 3
    pkill -TERM -P "$pid" -f dispatch.sh
    sleep 0.5
    kill "$holder" 2>/dev/null || true
    pkill -P "$holder" 2>/dev/null || true
    rc=0
    wait "$pid" || rc=$?
    [ "$(wc -l < "$T/state/receipts.jsonl")" -eq 1 ]
    [ "$(jq -r .exit_code "$T/state/receipts.jsonl")" -eq "$rc" ]
}

@test "a result without usage evidence is receipted as unavailable, not guessed" {
    run governed
    [ "$status" -eq 0 ]
    r="$(cat "$T/state/receipts.jsonl")"
    [ "$(jq -r .usage_status <<< "$r")" = unavailable ]
    [ "$(jq -r .tokens_cached_in <<< "$r")" = null ]
}

@test "claude provider usage lands in the receipt with its basis" {
    FAKE_USAGE='{"input_tokens":10,"output_tokens":5,"cache_read_input_tokens":30,"cache_creation_input_tokens":20}' run governed
    [ "$status" -eq 0 ]
    r="$(cat "$T/state/receipts.jsonl")"
    [ "$(jq -r .usage_status <<< "$r")" = complete ]
    [ "$(jq -r .usage_basis <<< "$r")" = claude-input-excludes-cache ]
    [ "$(jq -r .tokens_cached_in <<< "$r")" = 30 ]
    [ "$(jq -r .tokens_cache_write_in <<< "$r")" = 20 ]
    [ "$(jq -r .tokens_in <<< "$r")" = 10 ]
    [ "$(jq -r .tokens_out <<< "$r")" = 5 ]
}

@test "packaged codex dispatch appends observed identity from its captured provider events" {
    export CODEX_HOME="$T/codex"
    local tid=01a0f12b-4441-7732-b494-da5347122cea
    mkdir -p "$CODEX_HOME/sessions/2026/11/06"
    printf '{"type":"session_meta","payload":{"id":"%s"}}\n{"type":"turn_context","payload":{"model":"gpt-6.2-astra","effort":"high"}}\n{"type":"response_item","payload":{"type":"message","role":"assistant"}}\n' "$tid" > "$CODEX_HOME/sessions/2026/11/06/rollout-test-$tid.jsonl"
    cat > "$T/bin/codex" <<'FAKE'
#!/usr/bin/env bash
if [[ "$*" == *--version* ]]; then echo codex-test; exit; fi
printf '{"type":"thread.started","thread_id":"01a0f12b-4441-7732-b494-da5347122cea"}\n{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}\n'
FAKE
    chmod +x "$T/bin/codex"
    run bash "$DISPATCH" --role validation --role-resolved --resolved-profile-ref p1 \
        --resolved-route-json "{\"policy_hash\":\"$POLICY_HASH\"}" \
        --resolved-profile-json '{"profile_ref":"p1"}' --producer-identity prod-model \
        --to codex --model gpt-6.2-sol --reasoning-effort high -C "$T/repo" \
        --prompt-file "$T/prompt.md" -o "$T/out.md"
    [ "$status" -eq 0 ]
    [ "$(jq -r .observed_model "$T/state/receipts.jsonl")" = gpt-6.2-astra ]
    [ "$(jq -r .observed_model_matches_requested "$T/state/receipts.jsonl")" = false ]
    [ "$(jq -r .observed_thread_id "$T/state/receipts.jsonl")" = "$tid" ]
}

@test "final prompt hash and isolation are additive schema one evidence" {
    run governed
    [ "$status" -eq 0 ]
    jq -e '.schema_version == 1 and (.final_prompt_sha256 | test("^[a-f0-9]{64}$")) and .final_prompt_bytes > 0 and .tool_isolation.transport == "direct" and .context_gateway_mode == "off" and .context_gateway_invoked == true' "$T/state/receipts.jsonl" >/dev/null
}

@test "ordinary receipt bytes match main with experiment hooks loaded" {
    # Frozen main receipts were generated at the approved base, with the
    # deterministic inputs below: 0e6ae170bc9ebad1e633072eb3516e639d712eba.
    # They also work in shallow CI checkouts without a main tracking ref.
    sed -n '/^_experiment_receipt_fields() {/,/^}/p' "$DISPATCH" > "$T/experiment-hook.sh"
    # Load the real experiment hook; cmp checks key order and newlines as
    # well as values against the main-generated receipt bytes.
    printf '%s\n' '{"final_prompt_sha256":"fixture-prompt","policy_hash":"fixture-policy","executed_profile_ref":"p1","policy_profile":"default"}' > "$T/hold-fields.json"
    for entry in empty unset; do
        for held in false true; do
            for version in main current; do
                if [[ "$version" == main ]]; then
                    cp "$ROOT/tests/fixtures/dispatch-receipt-main-held-$held.jsonl" "$T/main.json"
                    continue
                fi
                lib="$ROOT/scripts/lib-dispatch-audit.sh"
                run bash -eu -c '
                    source "$1"
                    source "$2"
                    date() { printf "1700000000\n"; }
                    HOLD_FIELDS="$6"
                    _hold_receipt_fields() { cat "$HOLD_FIELDS"; }
                    ROLE=validation ENGINE=claude MODEL=m1 REASONING_EFFORT=high
                    PRODUCER_IDENTITY=fixture-producer STARTED_TS=1699999999
                    DISPATCH_ID=fixture-dispatch ATTEMPT_ID=fixture-attempt
                    CLAVAIN_BEAD_ID=mk-fixture BB_THREAD_ID="" DISPATCH_SESSION_ID=""
                    CLAVAIN_DECISION_CONTEXT="" CLAVAIN_REQUIRE_USAGE=0 CLAVAIN_REVIEW_EVENTS=""
                    SUMMARY_FILE="" PROVIDER_EVENTS="" VIA="" DISPATCH_RESULT_READY=false
                    HELD_MODE="$4"
                    if [[ "$3" == unset ]]; then unset EXPERIMENT_ENTRY; else EXPERIMENT_ENTRY=""; fi
                    _build_dispatch_run_receipt 0 > "$5"
                ' _ "$lib" "$T/experiment-hook.sh" "$entry" "$held" "$T/$version.json" "$T/hold-fields.json"
                [ "$status" -eq 0 ]
            done
            jq -e 'has("project") and has("repository") and has("pr_number")' "$T/current.json"
            jq -e 'has("changed_paths") and .changed_paths == null and .changed_paths_protected_modes == null' "$T/current.json"
            jq -c 'del(.project, .repository, .pr_number, .changed_paths, .changed_paths_protected_modes)' "$T/current.json" > "$T/legacy-fields.json"
            cmp -s "$T/main.json" "$T/legacy-fields.json"
        done
    done
}

# A fake claude that streams a whole session under the id dispatch gave it.
# $1 = the model that answers; $2 = optional session id to claim instead.
fake_claude_stream() {
    cat > "$T/bin/claude" <<EOF
#!/usr/bin/env bash
cat > /dev/null
sid=
while [ \$# -gt 0 ]; do [ "\$1" != --session-id ] || sid="\$2"; shift; done
echo "\$sid" >> "$T/sessions"
sid="${2:-\$sid}"
jq -cn --arg s "\$sid" '{type:"system",subtype:"init",session_id:\$s}'
jq -cn --arg s "\$sid" --arg m "$1" '{type:"assistant",parent_tool_use_id:null,session_id:\$s,message:{id:"m1",type:"message",role:"assistant",model:\$m,content:[{type:"text",text:"VERDICT: PASS"}]}}'
jq -cn --arg s "\$sid" '{type:"result",subtype:"success",is_error:false,session_id:\$s,result:"VERDICT: PASS"}'
EOF
    chmod +x "$T/bin/claude"
}

@test "observed model: each run starts its own session and its receipt names the model that answered" {
    fake_claude_stream claude-opus-5-5
    # No session, observation or failure inherited from the caller may be believed.
    export DISPATCH_CLAUDE_SESSION=01a0f12b-4441-7732-b494-da5347122cea
    export DISPATCH_CLAUDE_OBSERVATION='{"observed_model":"claude-opus-5-6","observed_model_matches_requested":true}'
    export DISPATCH_CLAUDE_CAPTURE_FAILURE='left over from another run'
    for _ in 1 2; do
        run governed --model claude-opus-5-6
        [ "$status" -eq 0 ]
    done
    [ "$(grep -cE '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' "$T/sessions")" -eq 2 ]
    [ "$(sort -u "$T/sessions" | wc -l)" -eq 2 ]
    ! grep -q 01a0f12b "$T/sessions"
    [ "$(jq -r '"\(.observed_model) \(.observed_model_matches_requested)"' "$CLAVAIN_DISPATCH_RECEIPT_FILE" | sort | uniq -c | tr -s ' ')" = " 2 claude-opus-5-5 false" ]
    [ "$(jq -r .observed_thread_id "$CLAVAIN_DISPATCH_RECEIPT_FILE" | sort)" = "$(sort "$T/sessions")" ]
}

@test "observed model: a run without --output is observed from an events file of its own" {
    fake_claude_stream claude-opus-5-6
    run bash "$DISPATCH" --role validation --role-resolved --resolved-profile-ref p1 \
        --resolved-route-json "{\"policy_hash\":\"$POLICY_HASH\"}" --resolved-profile-json '{"profile_ref":"p1"}' \
        --producer-identity prod-model --to claude --model claude-opus-5-6 --reasoning-effort high \
        -C "$T/repo" --prompt-file "$T/prompt.md"
    echo "$output"
    [ "$status" -eq 0 ]
    [ "$(jq -r '"\(.observed_model) \(.observed_model_matches_requested)"' "$CLAVAIN_DISPATCH_RECEIPT_FILE")" = "claude-opus-5-6 true" ]
}

@test "observed model: a run whose events could not be saved is unknown" {
    fake_claude_stream claude-opus-5-6
    real="$(command -v tee)"
    printf '#!/usr/bin/env bash\n"%s" "$@"\ncase "$*" in *provider-events*) exit 1;; esac\n' "$real" > "$T/bin/tee"
    chmod +x "$T/bin/tee"
    run governed --model claude-opus-5-6
    [ "$(jq -r '"\(.observed_model) \(.observed_model_matches_requested)"' "$CLAVAIN_DISPATCH_RECEIPT_FILE")" = "unknown null" ]
    [[ "$(jq -r .observed_reason "$CLAVAIN_DISPATCH_RECEIPT_FILE")" == *"recording the provider events"* ]]
}

@test "observed model: a run never adds to an events file that already exists" {
    fake_claude_stream claude-opus-5-6
    printf '#!/usr/bin/env bash\necho 00000000-0000-4000-8000-000000000000\n' > "$T/bin/uuidgen"
    chmod +x "$T/bin/uuidgen"
    run governed --model claude-opus-5-6
    [ "$status" -eq 0 ]
    run governed --model claude-opus-5-6
    [ "$status" -ne 0 ]
    [[ "$output" == *"cannot create a new provider events file"* ]]
    [ "$(wc -l < "$T/sessions")" -eq 1 ]
}

@test "observed model: a stream from some other session proves nothing" {
    fake_claude_stream claude-opus-5-6 01a0f12b-4441-7732-b494-da5347122cea
    run governed --model claude-opus-5-6
    [ "$status" -eq 0 ]
    [ "$(jq -r '"\(.observed_model) \(.observed_model_matches_requested)"' "$CLAVAIN_DISPATCH_RECEIPT_FILE")" = "unknown null" ]
    [[ "$(jq -r .observed_reason "$CLAVAIN_DISPATCH_RECEIPT_FILE")" == *"not from the session"* ]]
}
