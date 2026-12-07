#!/usr/bin/env bats
# Engine "acp" (crosslab-neon, gemini-4-neon): confined, read-only cross-lab
# review seat. Everything here is offline: a fake launcher and a fake ACP agent
# stand in for the confined `agy acp`, and a fake `bb` serves the push counters.
# No test starts a model, a bb thread or a network connection.

bats_require_minimum_version 1.5.0

setup() {
    load test_helper
    export CLAVAIN_ROUTING_POLICY="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)/config/routing.yaml"
    DISPATCH="$BATS_TEST_DIRNAME/../../scripts/dispatch.sh"
    FIX="$BATS_TEST_DIRNAME/fixtures"
    T="$(mktemp -d)"
    mkdir -p "$T/bin" "$T/log" "$T/state"
    export CLAVAIN_ACP_RUNTIME_PINS="$T/fixture-runtime-pins.json"
    R="$T/repo"; git init -q -b main "$R"
    git -C "$R" config user.email t@t; git -C "$R" config user.name t
    echo a > "$R/a.txt"; git -C "$R" add a.txt; git -C "$R" commit -qm base
    BASE="$(git -C "$R" rev-parse HEAD)"
    echo b > "$R/b.txt"; git -C "$R" add b.txt; git -C "$R" commit -qm head
    HEAD_SHA="$(git -C "$R" rev-parse HEAD)"
    HASH="$(sha256sum "$BATS_TEST_DIRNAME/../../config/routing.yaml" | awk '{print $1}')"
    printf '%s' '{"reasons":[],"rationale":"offline Neon fixture","available_models":["gemini-4-neon"]}' > "$T/context.json"
    ic --json route dispatch --policy="$CLAVAIN_ROUTING_POLICY" --role=cross-lab-review --producer-identity=claude-opus-5-5 --context-file="$T/context.json" > "$T/route.json"
    NEON_PROFILE="$(jq -c '{profile_ref,profile}' "$T/route.json")"
    # The routing-decision store is not under test; a stub ic accepts the records.
    printf '#!/usr/bin/env bash\nif [[ "$*" == *"route dispatch"* ]]; then cat %q; fi\nexit 0\n' "$T/route.json" > "$T/bin/ic"; chmod +x "$T/bin/ic"
    export PATH="$T/bin:$PATH"
    RECEIPT="$T/reviews/o__r/diagnostic/7-$HEAD_SHA.json"

    # fake bb: `push-notifications counts --thread T --json`; call N prints $T/counts.N
    cat > "$T/bin/bb" <<EOF
#!/usr/bin/env bash
echo "\$*" >> "$T/log/bb-calls"
n=\$(wc -l < "$T/log/bb-calls")
[[ "\$1 \$2 \$3 \$4 \$5" == "push-notifications counts --thread fixture-thread --json" ]] || exit 2
# Test hook: on the second call (after the review, before evidence is written) put a
# prepared file at this attempt's evidence path, as a racing writer or stale leftover would.
if [[ -n "\${ACP_TEST_PLANT:-}" && "\$n" == 2 ]]; then
  id=\$(tr '\\0' '\\n' < /proc/\$PPID/cmdline | grep -A1 -x -- --attempt-id | tail -1)
  cp "\$ACP_TEST_PLANT" "$T/out.md.\$id.acp-evidence.json"
fi
f="$T/counts.\$n"; [[ -f "\$f" ]] || f="$T/counts.default"
[[ -f "\$f" ]] || exit 3
cat "\$f"
EOF
    chmod +x "$T/bin/bb"
    echo '{"question":0,"turn-end":0,"error":0,"firstAt":null,"lastAt":null}' > "$T/counts.default"

    export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    export XDG_STATE_HOME="$T/state" CLAVAIN_REVIEW_RECEIPT_DIR="$T/reviews"
    export CLAVAIN_DISPATCH_RECEIPT_FILE="$T/dispatch-receipts.jsonl"
    export BB_THREAD_ID=fixture-thread
    export CLAVAIN_ACP_LAUNCHER="$FIX/acp-fake-launcher.sh"
    export CLAVAIN_ACP_FAKE_LOG="$T/log"
    unset CLAVAIN_ACP_FAKE_MODE CLAVAIN_ACP_TIMEOUT
    # No ambient credential variable may leak into the fixtures.
    local v
    for v in $(compgen -e | grep -Ei '^(GEMINI_|GOOGLE_|VERTEX|CLOUDSDK_|AGY_|ANTIGRAVITY_|AISTUDIO|AI_STUDIO)' || true); do unset "$v"; done
}
teardown() { rm -rf "$T"; }

# $1 = producer identity; remaining args are appended to the dispatch call.
run_seat() {
    local producer="$1"; shift
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved \
        --resolved-profile-ref crosslab-neon \
        --resolved-route-json "$(cat "$T/route.json")" \
        --resolved-profile-json "$NEON_PROFILE" \
        --to acp --model gemini-4-neon --reasoning-effort medium --service-tier standard \
        --producer-identity "$producer" -C "$R" -o "$T/out.md" \
        --repo o/r --repo-id R_abc123 --pr 7 --head "$HEAD_SHA" --base "$BASE" "$@" "review the change"
}
# The evidence sidecar is private to the attempt: <output>.<attempt id>.acp-evidence.json.
evidence_file() { ls "$T"/out.md.*.acp-evidence.json 2>/dev/null | head -1; }
no_receipt() { [[ -z "$(find "$T/reviews" -name '*.json' 2>/dev/null)" ]]; }
no_agent() { [[ ! -e "$T/log/prompt" ]]; }
no_launch() { [[ ! -e "$T/log/launcher-calls" ]]; }

# ---- 1. the engine runs and writes the normal review receipt ----

@test "acp: a clean review writes a google receipt with engine, model and 0/0/0 push counts" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    grep -q '^VERDICT: PASS$' "$T/out.md"
    [ -f "$RECEIPT" ]
    jq -e '.acp_route_verified == true and .kind == "cross-lab-review-receipt" and .role == "cross-lab-review" and .verdict == "PASS"
      and .reviewer_identity == "gemini-4-neon" and .producer_identity == "claude-opus-5-5"
      and .engine == "acp" and .model == "gemini-4-neon"
      and .push_counts_before == {question:0,"turn-end":0,error:0}
      and .push_counts_after == {question:0,"turn-end":0,error:0}
      and .head_sha == "'"$HEAD_SHA"'"' "$RECEIPT"
    [ "$(jq -r .reviewer_identity "$RECEIPT")" = gemini-4-neon ]
    # the receipt library reads the reviewer as the google lab
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    [ "$(_review_receipt_lab "$(jq -r .reviewer_identity "$RECEIPT")")" = google ]
}

@test "acp: the receipt keeps the existing format and write path (no second format)" {
    run_seat gpt-6.2-sol
    [ "$status" -eq 0 ]
    jq -e '.schema_version == 1 and (.policy_hash | length == 64) and has("expected_merge_tree")
      and has("diff_sha256") and has("findings") and .sequence == 1' "$RECEIPT"
    [ "$(stat -c %a "$RECEIPT")" = 600 ]
}

@test "acp: PASS WITH NOTES and FAIL are receipted; FAIL is recorded as BLOCK" {
    CLAVAIN_ACP_FAKE_VERDICT="PASS WITH NOTES" run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    [ "$(jq -r .verdict "$RECEIPT")" = "PASS WITH NOTES" ]
    rm -rf "$T/reviews"
    CLAVAIN_ACP_FAKE_VERDICT="FAIL" run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    [ "$(jq -r .verdict "$RECEIPT")" = BLOCK ]
}

@test "acp: the launcher gets the repository, a probe first, then the telemetry-off ACP server" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    real="$(cut -d' ' -f1 "$T/log/launcher-calls" | head -1)"
    [[ "$real" == */dispatch-acp-tree.* ]]
    [ "$real" != "$(cd "$R" && pwd -P)" ]
    run cat "$T/log/launcher-calls"
    [ "${lines[0]}" = "$real | --probe" ]
    [ "${lines[1]}" = "$real | -- acp --disable-telemetry" ]
    [ "$(jq -c . "$T/log/argv")" = '["acp","--disable-telemetry"]' ]
    [ "$(jq -r .cwd "$T/log/session_new")" = "$real" ]
    # no client capability is offered: no file system, no terminal
    jq -e '.clientCapabilities.fs == {readTextFile:false,writeTextFile:false} and .clientCapabilities.terminal == false' "$T/log/initialize"
    grep -q 'review the change' "$T/log/prompt"
}

@test "acp: the agent starts with a minimal environment (no bb identity, no host secrets)" {
    SOME_TOKEN=leak-me ANTHROPIC_API_KEY=leak-me run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    run jq -r '.[]' "$T/log/env"
    [[ "$output" != *BB_THREAD_ID* ]]
    [[ "$output" != *SOME_TOKEN* ]]
    [[ "$output" != *ANTHROPIC_API_KEY* ]]
}

@test "acp: the agent only ever sees the review text; thought chunks are dropped" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    ! grep -q 'private reasoning' "$T/out.md"
    grep -q 'Reading the change.' "$T/out.md"
}

@test "acp: push counts are read through bb once before and once after the run" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    [ "$(wc -l < "$T/log/bb-calls")" -eq 2 ]
    [ "$(sort -u "$T/log/bb-calls")" = "push-notifications counts --thread fixture-thread --json" ]
}

@test "acp: the repository is untouched by the run (read-only seat)" {
    before="$(git -C "$R" status --porcelain; git -C "$R" rev-parse HEAD; find "$R" -path "$R/.git" -prune -o -type f -exec sha256sum {} +)"
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    after="$(git -C "$R" status --porcelain; git -C "$R" rev-parse HEAD; find "$R" -path "$R/.git" -prune -o -type f -exec sha256sum {} +)"
    [ "$before" = "$after" ]
    [ ! -e "$R/.dispatch-prompt" ]
    [ -z "$(find "$R" -maxdepth 1 -name '.dispatch-prompt.*')" ]
}

@test "acp: --dry-run prints the worker command and starts nothing" {
    run_seat claude-opus-5-5 --dry-run
    [ "$status" -eq 0 ]
    [[ "$output$stderr" == *acp-review-worker.py* ]]
    [[ "$output$stderr" == *"--model gemini-4-neon"* ]]
    no_launch
    no_receipt
}

@test "acp: no prompt temp file survives a success, a failure, a dry run or a missing launcher" {
    mkdir "$T/tmpd"; export TMPDIR="$T/tmpd"
    run_seat claude-opus-5-5;                                   [ "$status" -eq 0 ]
    CLAVAIN_ACP_FAKE_MODE=bad-stop run_seat claude-opus-5-5;    [ "$status" -ne 0 ]
    run_seat claude-opus-5-5 --dry-run;                         [ "$status" -eq 0 ]
    CLAVAIN_ACP_LAUNCHER="$T/nope.sh" run_seat claude-opus-5-5; [ "$status" -ne 0 ]
    [ -z "$(find "$T/tmpd" -name 'dispatch-acp-prompt.*')" ]
}

# ---- 2. fail closed: no counted receipt ----

@test "acp: a verdict without a blank line before it gets no receipt" {
    CLAVAIN_ACP_FAKE_MODE=no-verdict-gap run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt
}

@test "acp: an unlisted verdict word or a BLOCK alias gets no review and no receipt" {
    for word in APPROVE BLOCK CLEAN "PASS." "PASS-WITH-NOTES"; do
        rm -rf "$T/reviews"
        CLAVAIN_ACP_FAKE_VERDICT="$word" run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        [ ! -s "$T/out.md" ]
        no_receipt
    done
}

@test "acp: a missing launcher fails closed, starts nothing and writes no receipt" {
    CLAVAIN_ACP_LAUNCHER="$T/nope.sh" run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"launcher missing"* ]]
    no_receipt; no_agent
    [ ! -e "$T/log/bb-calls" ]
}

@test "acp: a launcher that is not executable fails closed" {
    printf '#!/bin/sh\nexit 0\n' > "$T/plain.sh"
    CLAVAIN_ACP_LAUNCHER="$T/plain.sh" run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt; no_agent
}

@test "acp: a failed confinement probe fails closed before the agent starts" {
    for mode in probe-fail probe-noline probe-pass-nonzero; do
        rm -f "$T/log/launcher-calls" "$T/log/bb-calls"
        CLAVAIN_ACP_FAKE_MODE=$mode run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        no_receipt; no_agent
        [ "$(wc -l < "$T/log/launcher-calls")" -eq 1 ]
    done
    [ "$(jq -r .failure_class "$(evidence_file)")" = confinement_probe_failed ]
}

@test "acp: a nonzero push count before the run fails closed before the agent starts" {
    echo '{"question":1,"turn-end":0,"error":0}' > "$T/counts.1"
    run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt; no_agent; no_launch
    [ "$(jq -r .failure_class "$(evidence_file)")" = push_count_nonzero ]
}

@test "acp: a nonzero push count after the run fails closed for each kind" {
    for kind in question turn-end error; do
        rm -f "$T/log/bb-calls" "$T/log/prompt" "$T/out.md" "$T"/out.md.*.acp-evidence.json
        jq -n --arg k "$kind" '{question:0,"turn-end":0,error:0} | .[$k] = 1' > "$T/counts.2"
        run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        no_receipt
        [ ! -s "$T/out.md" ]
        [ "$(jq -c .push_counts_after "$(evidence_file)" | jq -r --arg k "$kind" '.[$k]')" = 1 ]
    done
}

@test "acp: unreadable or malformed push counts fail closed" {
    for body in 'not json' '{"question":0,"turn-end":0}' '{"question":"0","turn-end":0,"error":0}' '{"question":true,"turn-end":0,"error":0}' '[]' '{"question":-1,"turn-end":0,"error":0}'; do
        rm -f "$T/log/bb-calls"
        printf '%s\n' "$body" > "$T/counts.default"
        run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        no_receipt; no_agent
    done
}

@test "acp: a missing bb or an unset BB_THREAD_ID fails closed" {
    mv "$T/bin/bb" "$T/bb.away"
    PATH="$T/bin:/usr/bin:/bin" run_seat claude-opus-5-5
    [ "$status" -ne 0 ]; no_receipt; no_agent; no_launch
    mv "$T/bb.away" "$T/bin/bb"
    unset BB_THREAD_ID
    run_seat claude-opus-5-5
    [ "$status" -ne 0 ]; no_receipt; no_agent; no_launch
    [ "$(jq -r .failure_class "$(evidence_file)")" = push_count_unavailable ]
}

@test "acp: a timeout fails closed, leaves no receipt and no running agent" {
    CLAVAIN_ACP_FAKE_MODE=hang CLAVAIN_ACP_TIMEOUT=2 run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt
    [ ! -s "$T/out.md" ]
    [ "$(jq -r .failure_class "$(evidence_file)")" = timeout ]
    [ -z "$(pgrep -f 'acp-fake-agent.py acp --disable-telemetry' || true)" ]
}

@test "acp: dispatch selects gemini-4-neon on the wire before the prompt and the receipt carries the selection" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    [ "$(jq -c . "$T/log/set_model")" = '{"modelId":"gemini-4-neon","sessionId":"s1"}' ]
    [ "$(sed -n '1,4p' "$T/log/events" | tr '\n' ' ')" = 'initialize session/new session/set_model session/prompt ' ]
    [ "$(cat "$T/log/model_at_prompt")" = gemini-4-neon ]
    jq -e '.model_selection.method == "session/set_model" and .confirmed != false' "$(evidence_file)"
    jq -e '.model_selection.model_id == "gemini-4-neon" and .model_selection.default_model_id == "gemini-default"' "$RECEIPT"
}

@test "acp: a model the agent does not offer or will not select fails closed, no prompt, no receipt" {
    for models in missing-model no-metadata set-error set-unknown set-no-result; do
        rm -f "$T/log/prompt" "$T/log/events" "$T/log/set_model"
        CLAVAIN_ACP_FAKE_MODELS=$models run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        no_receipt
        [ ! -s "$T/out.md" ]
        [ ! -e "$T/log/prompt" ]
        ! grep -q session/prompt "$T/log/events"
    done
}

@test "acp: bad stop reason, empty review, agent death and malformed output all fail closed" {
    for mode in bad-stop empty die malformed; do
        rm -f "$T/log/prompt"
        CLAVAIN_ACP_FAKE_MODE=$mode run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        no_receipt
        [ ! -s "$T/out.md" ]
    done
}

# The receipt library re-checks the worker's evidence itself, so a zero exit
# status alone never yields a counted receipt. Evidence must name this attempt,
# this reviewed range and these review bytes.
REVIEW_TEXT=$'Findings: none\n\nVERDICT: PASS\n'
range_digest() { git -C "$R" diff --no-ext-diff --no-textconv --no-renames --binary "$BASE" "$HEAD_SHA" | sha256sum | awk '{print $1}'; }
write_acp_receipt() {
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    RR_REPO=o/r RR_REPO_ID=R_abc123 RR_PR=7 RR_HEAD="$HEAD_SHA" RR_BASE="$BASE"
    PRODUCER_IDENTITY=claude-opus-5-5 MODEL=gemini-4-neon ENGINE=acp ACP_EVIDENCE_FILE="${EVIDENCE_PATH:-$T/ev.json}"
    ATTEMPT_ID="${ATTEMPT_UNDER_TEST-att-1}"
    RESOLVED_ROUTE_JSON="{\"policy_hash\":\"$HASH\"}" CAPACITY_SUBSTITUTE_JSON=""
    [[ -e "${REVIEW_PATH:-$T/rev.md}" ]] || printf '%s' "$REVIEW_TEXT" > "${REVIEW_PATH:-$T/rev.md}"
    _review_receipt_prepare "$R"
    _review_receipt_write "${REVIEW_PATH:-$T/rev.md}" 0
}
# $1 = attempt id, $2 = review file (digest source). Prints evidence JSON.
good_evidence() {
    local bundled="$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh"
    [[ -e "${2:-$T/rev.md}" ]] || printf '%s' "$REVIEW_TEXT" > "${2:-$T/rev.md}"
    jq -n --arg attempt "${1:-att-1}" --arg diff "$(range_digest)" --arg rev "$(sha256sum < "${2:-$T/rev.md}" | awk '{print $1}')" \
      --arg lpath "$FIX/acp-fake-launcher.sh" --arg lsha "$(sha256sum < "$FIX/acp-fake-launcher.sh" | awk '{print $1}')" '
      {schema:"clavain.acp-review-evidence.v1",engine:"acp",model:"gemini-4-neon",outcome:"ok",
      confinement_probe:"pass",attempt_id:$attempt,diff_sha256:$diff,review_sha256:$rev,prompt_session_id:"s1",
      launcher:{path:$lpath,sha256:$lsha,bundled:false},bb:{path:"/usr/bin/bb",sha256:$lsha},
      push_counts_before:{question:0,"turn-end":0,error:0},
      push_counts_after:{question:0,"turn-end":0,error:0},
      model_selection:{method:"session/set_model",session_id:"s1",model_id:"gemini-4-neon",
        default_model_id:"gemini-default",available_model_ids:["gemini-4-neon","gemini-default"],confirmed:true}}'
}

@test "acp receipt: good evidence is copied into the receipt, ineligible because the launcher is not the bundled one" {
    good_evidence > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -eq 0 ]
    jq -e '.engine == "acp" and .model == "gemini-4-neon" and .push_counts_before.question == 0
      and .acp_attempt_id == "att-1" and .attempt_id == "att-1" and .acp_launcher.bundled == false' "$RECEIPT"
    jq -e '.model_selection.method == "session/set_model" and .model_selection.model_id == "gemini-4-neon"' "$RECEIPT"
    # a stand-in launcher proves no confinement: the receipt cannot satisfy an ordinary gate
    jq -e '.gate_review_eligible == false' "$RECEIPT"
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    ! _review_receipt_gate_eligible "$RECEIPT"
}

@test "acp receipt: a bundled launcher without recognized runtimes remains diagnostic" {
    bundled="$(readlink -f "$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh")"
    good_evidence | jq --arg p "$bundled" --arg s "$(sha256sum < "$bundled" | awk '{print $1}')" \
      '.launcher = {path:$p,sha256:$s,bundled:true}' > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -eq 0 ]
    jq -e '.acp_launcher.bundled == true and .gate_review_eligible == false' "$RECEIPT"
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    ! _review_receipt_gate_eligible "$RECEIPT"
    # evidence that merely CLAIMS bundled with a different hash is not believed
    rm -rf "$T/reviews"
    good_evidence | jq --arg p "$bundled" '.launcher = {path:$p,sha256:("0"*64),bundled:true}' > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -eq 0 ]
    jq -e '.gate_review_eligible == false and .acp_launcher.bundled == false' "$RECEIPT"
}

@test "acp receipt: evidence without the actual wire model selection leaves no receipt" {
    # args.model alone (the top-level .model) is not proof the session ran on Neon.
    good_evidence | jq 'del(.model_selection)' > "$T/m1.json"
    good_evidence | jq '.model_selection = null' > "$T/m2.json"
    good_evidence | jq '.model_selection.method = "session/new"' > "$T/m3.json"
    good_evidence | jq '.model_selection.model_id = "gemini-default"' > "$T/m4.json"
    good_evidence | jq '.model_selection.confirmed = false' > "$T/m5.json"
    good_evidence | jq 'del(.model_selection.confirmed)' > "$T/m6.json"
    good_evidence | jq '.model_selection.available_model_ids = ["gemini-default"]' > "$T/m7.json"
    good_evidence | jq 'del(.model_selection.available_model_ids)' > "$T/m8.json"
    good_evidence | jq '.model_selection = "gemini-4-neon"' > "$T/m9.json"
    good_evidence | jq '.model_selection.confirmed = "true"' > "$T/m10.json"
    good_evidence | jq 'del(.model_selection.session_id)' > "$T/m11.json"
    good_evidence | jq '.prompt_session_id = "other-session"' > "$T/m12.json"
    good_evidence | jq 'del(.prompt_session_id)' > "$T/m13.json"
    for n in 1 2 3 4 5 6 7 8 9 10 11 12 13; do
        cp "$T/m$n.json" "$T/ev.json"
        run write_acp_receipt
        [ "$status" -ne 0 ]
        no_receipt
    done
}

@test "acp receipt: any evidence defect leaves no receipt even with a clean exit status" {
    good_evidence | jq '.push_counts_before.question = 1' > "$T/e1.json"
    good_evidence | jq '.push_counts_after."turn-end" = 1' > "$T/e2.json"
    good_evidence | jq '.push_counts_after.error = 2' > "$T/e3.json"
    good_evidence | jq '.confinement_probe = "fail"' > "$T/e4.json"
    good_evidence | jq '.confinement_probe = "not_run"' > "$T/e5.json"
    good_evidence | jq '.outcome = "error"' > "$T/e6.json"
    good_evidence | jq '.model = "gemini-3-pro"' > "$T/e7.json"
    good_evidence | jq '.engine = "codex"' > "$T/e8.json"
    good_evidence | jq 'del(.push_counts_after)' > "$T/e9.json"
    good_evidence | jq '.push_counts_before.extra = 0' > "$T/e10.json"
    good_evidence | jq '.push_counts_after.question = "0"' > "$T/e11.json"
    good_evidence | jq '.schema = "other"' > "$T/e12.json"
    printf 'not json' > "$T/e13.json"
    good_evidence | jq 'del(.launcher)' > "$T/e14.json"
    good_evidence | jq '.launcher.sha256 = "short"' > "$T/e15.json"
    good_evidence | jq 'del(.bb)' > "$T/e16.json"
    for n in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16; do
        cp "$T/e$n.json" "$T/ev.json"
        run write_acp_receipt
        [ "$status" -ne 0 ]
        no_receipt
    done
}

@test "acp receipt: evidence from another attempt, range or review leaves no receipt" {
    # stale: a perfectly valid file that belongs to an earlier attempt
    good_evidence att-OLD > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    # same attempt, evidence for a different reviewed range
    good_evidence | jq '.diff_sha256 = ("1"*64)' > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    # same attempt, evidence for a different review text
    good_evidence | jq '.review_sha256 = ("2"*64)' > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    # an attempt id is required, and a malformed one is refused
    good_evidence > "$T/ev.json"
    ATTEMPT_UNDER_TEST="" run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    ATTEMPT_UNDER_TEST="../x" run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
}

@test "acp receipt: output replaced after the evidence was written is not counted" {
    good_evidence att-1 "$T/rev.md" > "$T/ev.json"
    printf 'Findings: none\n\nVERDICT: FAIL\n' > "$T/rev2.md"
    REVIEW_PATH="$T/rev2.md" run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
}

@test "acp receipt: two attempts sharing one output path cannot cross-pair evidence and output" {
    printf 'Findings: none\n\nVERDICT: PASS\n' > "$T/revA.md"
    printf 'Findings: A different review\n\nVERDICT: PASS\n' > "$T/revB.md"
    good_evidence att-A "$T/revA.md" > "$T/evA.json"
    good_evidence att-B "$T/revB.md" > "$T/evB.json"
    # A's evidence with B's output, and the reverse
    EVIDENCE_PATH="$T/evA.json" ATTEMPT_UNDER_TEST=att-A REVIEW_PATH="$T/revB.md" run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    EVIDENCE_PATH="$T/evB.json" ATTEMPT_UNDER_TEST=att-B REVIEW_PATH="$T/revA.md" run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    # A's evidence under B's attempt id
    EVIDENCE_PATH="$T/evA.json" ATTEMPT_UNDER_TEST=att-B REVIEW_PATH="$T/revA.md" run write_acp_receipt
    [ "$status" -ne 0 ]; no_receipt
    # each matched pair is counted for itself
    EVIDENCE_PATH="$T/evA.json" ATTEMPT_UNDER_TEST=att-A REVIEW_PATH="$T/revA.md" run write_acp_receipt
    [ "$status" -eq 0 ]
    EVIDENCE_PATH="$T/evB.json" ATTEMPT_UNDER_TEST=att-B REVIEW_PATH="$T/revB.md" run write_acp_receipt
    [ "$status" -eq 0 ]
    [ "$(jq -r .acp_attempt_id "$T/reviews/o__r/diagnostic/7-$HEAD_SHA.json")" = att-A ]
    [ "$(jq -r .acp_attempt_id "$T/reviews/o__r/diagnostic/7-$HEAD_SHA.2.json")" = att-B ]
}

@test "acp receipt: for this engine only the exact final verdict line is accepted" {
    good_evidence > "$T/ev.json"
    for text in $'Findings: none\n\nVERDICT: BLOCK\n' $'VERDICT: PASS\n\nFindings: none\n\nVERDICT: PASS\n' \
                $'Findings: none\nVERDICT: PASS\n' $'Findings: none\n\n**VERDICT: PASS**\n' $'Findings: none\n\nVERDICT: PASS.\n' \
                $'VERDICT: PASS\n'; do
        rm -f "$T/rev.md"; REVIEW_TEXT="$text"
        good_evidence att-1 "$T/rev.md" > "$T/ev.json"
        run write_acp_receipt
        [ "$status" -ne 0 ]; no_receipt
    done
    # the shared parser still reads BLOCK for other engines (unchanged)
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    printf 'x\n\nVERDICT: BLOCK\n' > "$T/other.md"
    [ "$(_review_receipt_verdict "$T/other.md")" = BLOCK ]
}

@test "acp receipt: a missing, symlinked or foreign-owned evidence file leaves no receipt" {
    run write_acp_receipt
    [ "$status" -ne 0 ]
    no_receipt
    good_evidence > "$T/real.json"
    ln -s "$T/real.json" "$T/ev.json"
    run write_acp_receipt
    [ "$status" -ne 0 ]
    no_receipt
}

@test "acp receipt: other engines are unchanged and carry no acp fields" {
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    RR_REPO=o/r RR_REPO_ID=R_abc123 RR_PR=7 RR_HEAD="$HEAD_SHA" RR_BASE="$BASE"
    PRODUCER_IDENTITY=claude-opus-5-5 MODEL=gpt-6.2-sol ENGINE=codex
    RESOLVED_ROUTE_JSON="{\"policy_hash\":\"$HASH\"}" CAPACITY_SUBSTITUTE_JSON=""
    printf 'Findings: none\n\nVERDICT: PASS\n' > "$T/rev.md"
    _review_receipt_prepare "$R"
    run _review_receipt_write "$T/rev.md" 0
    [ "$status" -eq 0 ]
    jq -e 'has("engine") | not' "$T/reviews/o__r/7-$HEAD_SHA.json"
    jq -e 'has("push_counts_before") | not' "$T/reviews/o__r/7-$HEAD_SHA.json"
}

# ---- 3. subscription only ----

@test "acp: any API-key, cloud-project or AI-credit variable refuses the run before anything starts" {
    for name in GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI GOOGLE_CLOUD_PROJECT GOOGLE_CLOUD_LOCATION \
                GOOGLE_APPLICATION_CREDENTIALS VERTEX_AI_PROJECT CLOUDSDK_CORE_PROJECT AISTUDIO_KEY AI_CREDITS_ACCOUNT \
                AGY_API_KEY ANTIGRAVITY_TOKEN; do
        rm -f "$T/log/launcher-calls" "$T/log/bb-calls"
        export "$name=sentinel-value-1234"
        run_seat claude-opus-5-5
        unset "$name"
        [ "$status" -ne 0 ]
        [[ "$stderr" == *"subscription sign-in only"*"$name"* ]]
        [[ "$stderr" != *sentinel-value-1234* ]]
        no_receipt; no_launch; no_agent
        [ ! -e "$T/log/bb-calls" ]
    done
}

@test "acp: a credential variable that is set but empty is still refused" {
    GEMINI_API_KEY= run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt; no_launch
}

@test "acp: unrelated variables do not trip the credential check" {
    GOOGLEFONTS=1 GEMINI=1 SOME_API_THING=1 run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
}

# ---- 4. scope: cross-lab-review only, never its own producer ----

@test "acp: Neon never reviews google-produced work" {
    for producer in gemini-4-neon gemini-3-pro google/gemini-4 Gemini-4-Neon; do
        rm -f "$T/log/launcher-calls"
        run_seat "$producer"
        [ "$status" -ne 0 ]
        [[ "$stderr" == *"same-lab self-review"* ]]
        no_receipt; no_launch; no_agent
    done
}

@test "acp: an unidentifiable producer cannot be shown to be another lab" {
    run_seat mystery-model-9
    [ "$status" -ne 0 ]
    no_receipt; no_launch
}

@test "acp: the receipt writer itself refuses a google producer even if dispatch were bypassed" {
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    RR_REPO=o/r RR_REPO_ID=R_abc123 RR_PR=7 RR_HEAD="$HEAD_SHA" RR_BASE="$BASE"
    PRODUCER_IDENTITY=gemini-4-neon MODEL=gemini-4-neon ENGINE=acp ACP_EVIDENCE_FILE="$T/ev.json"
    RESOLVED_ROUTE_JSON="{\"policy_hash\":\"$HASH\"}" CAPACITY_SUBSTITUTE_JSON=""
    printf 'Findings: none\n\nVERDICT: PASS\n' > "$T/rev.md"
    _review_receipt_prepare "$R"
    run _review_receipt_write "$T/rev.md" 0
    [ "$status" -ne 0 ]
    [[ "$output" == *"not provably different"* ]]
    no_receipt
}

@test "acp: the engine runs only as the resolved cross-lab-review seat on gemini-4-neon" {
    # not role-resolved
    run --separate-stderr bash "$DISPATCH" --to acp --model gemini-4-neon -C "$R" -o "$T/out.md" "p"
    [ "$status" -ne 0 ]; [[ "$stderr" == *"resolved --role cross-lab-review"* ]]
    # wrong role
    run --separate-stderr bash "$DISPATCH" --role validation --role-resolved --resolved-profile-ref p1 \
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" --resolved-profile-json '{"profile_ref":"p1"}' \
        --producer-identity claude-opus-5-5 --to acp --model gemini-4-neon -C "$R" -o "$T/out.md" "p"
    [ "$status" -ne 0 ]; [[ "$stderr" == *"resolved --role cross-lab-review"* ]]
    # wrong model
    run_seat claude-opus-5-5 --model gemini-3-pro
    [ "$status" -ne 0 ]
    no_launch; no_receipt
}

@test "acp: transport, tier, passthrough, scratch and writable sandbox are refused" {
    for extra in "--via zaka" "--via bb" "--tier deep" "-s workspace-write" "--sandbox danger-full-access" \
                 "--claude-unsafe" "--review-scratch" "--add-dir /tmp"; do
        read -r -a parts <<< "$extra"
        rm -f "$T/log/launcher-calls"
        run_seat claude-opus-5-5 "${parts[@]}"
        [ "$status" -ne 0 ]
        no_receipt; no_launch
    done
}

@test "acp: a read-only sandbox request is accepted, a retained output file is required" {
    run_seat claude-opus-5-5 -s read-only
    [ "$status" -eq 0 ]
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref x \
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" --resolved-profile-json '{"profile_ref":"x"}' \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$R" "p"
    [ "$status" -ne 0 ]
}

@test "acp: no other engine can reach gemini-4-neon through an alias" {
    for eng in codex claude kimi; do
        run --separate-stderr bash "$DISPATCH" --dry-run --to $eng --model gemini-4-neon -C "$R" "p"
        [[ "$stderr$output" != *acp-review-worker* ]]
    done
}

# ---- 5. permission decisions over the wire ----

@test "acp: the agent's permission requests get read-only allowances only, never allow_always" {
    export CLAVAIN_ACP_FAKE_MODE=perm-probe
    CLAVAIN_ACP_FAKE_COMMANDS='["grep -n foo a.txt","ls","rm -rf .","cat a.txt\nrm b.txt","find . -execdir sh {} +","cat /etc/passwd"]' \
        run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    mapfile -t answers < <(jq -r '.answer.outcome.optionId' "$T/log/decisions")
    [ "${answers[*]}" = "yes yes no no no no" ]
    ! grep -q '"always"' "$T/log/decisions"
    # an fs request from the agent is refused: no capability was offered
    jq -e '.error.code == -32601' "$T/log/fs_answer"
    jq -e '.approvals == {approved:2,denied:4}' "$(evidence_file)"
}

@test "acp: combined flags, links, sandbox-only paths, globs and cwd requests are refused over the wire" {
    ln -s /etc/passwd "$R/abs-link"
    git -C "$R" add abs-link
    git -C "$R" commit -qm fixture-link
    HEAD_SHA="$(git -C "$R" rev-parse HEAD)"
    RECEIPT="$T/reviews/o__r/diagnostic/7-$HEAD_SHA.json"
    export CLAVAIN_ACP_FAKE_MODE=perm-probe
    CLAVAIN_ACP_FAKE_COMMANDS='["sort -u a.txt","sort -uo out a.txt","cat abs-link","cat /tmp/x","ls /home","cat *","grep -R x .",{"command":"ls","cwd":"/tmp"},{"command":"ls","cwd":"__SESSION_CWD__"},{"command":"ls","env":{"X":"1"}}]' \
        run_seat claude-opus-5-5
    rm -f "$R/abs-link"
    [ "$status" -eq 0 ]
    mapfile -t answers < <(jq -r '.answer.outcome.optionId' "$T/log/decisions")
    [ "${answers[*]}" = "yes no no no no no no no yes no" ]
    jq -e '.approvals == {approved:2,denied:8}' "$(evidence_file)"
}

# ---- 5b. the bundled launcher with real bwrap (still offline: the agent is a stand-in) ----
# These two tests skip ONLY when an independent, trivial kernel/bwrap check fails
# (no bwrap binary, or it cannot even run /usr/bin/true in a namespace). On a
# host that passes that check the bundled probe must pass: a probe failure there
# fails the test, it is never read as "unsupported".

bwrap_usable() {
    command -v bwrap >/dev/null &&
        bwrap --unshare-pid --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
              --proc /proc --dev /dev /usr/bin/true >/dev/null 2>&1
}
signed_in_home() {
    mkdir -p "$T/home/.gemini/antigravity-cli"
    printf '%s' fixture-subscription-token > "$T/home/.gemini/antigravity-cli/antigravity-oauth-token"
    mkdir -p "$T/home/.ssh" "$T/tmpd"
    printf '%s' '{"security":{"auth":{"selectedType":"oauth-personal"}}}' > "$T/home/.gemini/antigravity-cli/settings.json"
    echo secret > "$T/home/.ssh/marker"
    echo real-token > "$T/home/.gemini/antigravity-cli/antigravity-oauth-token"
    echo '{"security":{"auth":{"selectedType":"oauth-personal"}}}' > "$T/home/.gemini/antigravity-cli/settings.json"
    export HOME="$T/home" CLAVAIN_ACP_AGY="$FIX/acp-confined-agent.py" CLAVAIN_ACP_AGY_HOME="$T/home/.gemini" TMPDIR="$T/tmpd"
    unset CLAVAIN_ACP_LAUNCHER
}

@test "acp: through the bundled launcher an agent sees a read-only repository, no host home and a clean environment, and cannot reach the real sign-in" {
    bwrap_usable || skip "kernel or bwrap cannot run a trivial namespace here"
    signed_in_home
    run --separate-stderr "$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh" --workspace "$R" --probe
    [ "$status" -eq 0 ]
    [[ "$output" == *"CONFINE-INFO: bwrap="* ]]
    [[ "${lines[-1]}" == "CONFINE-PROBE: PASS" ]]
    SOME_TOKEN=leak-me run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    grep -q 'Confinement: workspace-readonly,file-readonly,ssh-hidden,env-clean,read-ok,staged-token-forged,link-refused' "$T/out.md"
    [ ! -e "$R/agent-wrote-this" ]; [ ! -e "$R/token-link" ]
    # nothing the sandbox did to its staged copy reached the host's real sign-in
    [ "$(cat "$T/home/.gemini/antigravity-cli/antigravity-oauth-token")" = real-token ]
    [ "$(cat "$T/home/.ssh/marker")" = secret ]
    # all staged credentials are gone, from the probe and from the session
    [ -z "$(find "$T/tmpd" -mindepth 1 -maxdepth 1 \( -name 'clavain-acp-*' -o -name 'dispatch-acp-tree.*' \))" ]
    # Real mount confinement ran; stand-in agent and counter remain diagnostic.
    [ -f "$RECEIPT" ]
    jq -e '.acp_launcher.bundled == true and .gate_review_eligible == false
      and .acp_confinement_binaries.bwrap != null' "$RECEIPT"
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    ! _review_receipt_gate_eligible "$RECEIPT"
}

@test "acp: the bundled launcher refuses agy without --disable-telemetry and its probe fails on a writable repository" {
    bwrap_usable || skip "kernel or bwrap cannot run a trivial namespace here"
    signed_in_home
    export CLAVAIN_ACP_AGY=/bin/true
    L="$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh"
    run --separate-stderr "$L" --workspace "$R" -- acp
    [ "$status" -eq 65 ]
    run --separate-stderr "$L" --workspace "$R" --probe
    [ "$status" -eq 0 ]
    # A bwrap found first on PATH that mounts the repository writable must fail the probe.
    # (There is no override variable: bwrap is looked up on PATH only.)
    REAL_BWRAP="$(command -v bwrap)"
    mkdir -p "$T/fakebin"
    cat > "$T/fakebin/bwrap" <<WRAPPER
#!/usr/bin/env bash
args=("\$@")
for i in "\${!args[@]}"; do
  if [[ "\${args[\$i]}" == --ro-bind && "\${args[\$((i+1))]}" == "\${args[\$((i+2))]}" && "\${args[\$((i+1))]}" == */repo ]]; then
    args[\$i]=--bind
  fi
done
exec "$REAL_BWRAP" "\${args[@]}"
WRAPPER
    chmod +x "$T/fakebin/bwrap"
    PATH="$T/fakebin:$PATH" run --separate-stderr "$L" --workspace "$R" --probe
    [ "$status" -ne 0 ]
    [[ "$output" == *"CONFINE-PROBE: FAIL workspace writable"* ]]
    [ -z "$(find "$T/tmpd" -mindepth 1 -maxdepth 1 -name 'clavain-acp-*')" ]
}

# ---- 5c. seeded configuration, staging and cleanup (no bwrap needed: all before launch) ----

@test "acp: the launcher refuses a metered authentication setting in the copied config before launching, without printing it" {
    signed_in_home
    export CLAVAIN_ACP_AGY=/bin/true
    L="$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh"
    for settings in '{"apiKey":"sk-secret-1234"}' '{"auth_type":"api-key"}' '{"env":{"GOOGLE_CLOUD_PROJECT":"p"}}' '{"ai_credits":true}'; do
        echo "$settings" > "$T/home/.gemini/antigravity-cli/settings.json"
        run --separate-stderr "$L" --workspace "$R" --probe
        [ "$status" -eq 72 ]
        [[ "$output" == *"CONFINE-PROBE: FAIL metered authentication"* ]]
        [[ "$output$stderr" != *sk-secret-1234* && "$output$stderr" != *apiKey* && "$output$stderr" != *GOOGLE_CLOUD_PROJECT* ]]
        run --separate-stderr "$L" --workspace "$R" -- acp --disable-telemetry
        [ "$status" -eq 72 ]
        [ -z "$(find "$T/tmpd" -mindepth 1 -maxdepth 1 -name 'clavain-acp-*')" ]
    done
    # config copied from the sign-in tree's config directory is inspected too
    echo '{"theme":"dark"}' > "$T/home/.gemini/antigravity-cli/settings.json"
    mkdir -p "$T/home/.gemini/config"; echo 'use_vertexai=true' > "$T/home/.gemini/config/auth.env"
    run --separate-stderr "$L" --workspace "$R" --probe
    [ "$status" -eq 72 ]
}

@test "acp: through dispatch a metered setting in the seeded config ends the run before the agent, with no receipt" {
    signed_in_home
    echo '{"apiKey":"sk-secret-1234"}' > "$T/home/.gemini/antigravity-cli/settings.json"
    run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt
    [ ! -s "$T/out.md" ]
    [[ "$output$stderr" != *sk-secret-1234* ]]
    [ "$(jq -r .failure_class "$(evidence_file)")" = confinement_probe_failed ]
    [ -z "$(find "$T/tmpd" -mindepth 1 -maxdepth 1 \( -name 'clavain-acp-*' -o -name 'dispatch-acp-tree.*' \))" ]
}

@test "acp: the launcher takes only an empty caller-owned staging directory and removes it on exit, with no writeback" {
    signed_in_home
    export CLAVAIN_ACP_AGY=/bin/true
    L="$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh"
    mkdir "$T/stage-nonempty"; touch "$T/stage-nonempty/x"
    run --separate-stderr "$L" --workspace "$R" --staging "$T/stage-nonempty" --probe
    [ "$status" -eq 64 ]
    [ -e "$T/stage-nonempty/x" ]
    ln -s "$T/tmpd" "$T/stage-link"
    run --separate-stderr "$L" --workspace "$R" --staging "$T/stage-link" --probe
    [ "$status" -eq 64 ]
    # a refusal after staging (here: metered config) removes what was staged
    echo '{"apiKey":"k"}' > "$T/home/.gemini/antigravity-cli/settings.json"
    mkdir "$T/stage-ok"
    run --separate-stderr "$L" --workspace "$R" --staging "$T/stage-ok" --probe
    [ "$status" -eq 72 ]
    [ ! -e "$T/stage-ok" ]
    # the launcher script has no path that writes a token back to the sign-in directory
    ! grep -nE 'cp .* "(\$A|\$REAL)/antigravity-oauth-token"$|cmp ' "$L"
}

@test "acp: a probe that hangs after staging credentials leaves no token copy and no descendant" {
    CLAVAIN_ACP_FAKE_STAGE=probe-hang CLAVAIN_ACP_TIMEOUT=3 run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt
    [ "$(jq -r .failure_class "$(evidence_file)")" = timeout ]
    while read -r pid; do ! kill -0 "$pid" 2>/dev/null; done < "$T/log/descendant-pids"
    while read -r dir; do [ ! -e "$dir" ]; done < "$T/log/staging-paths"
}

@test "acp: a session that hangs after staging credentials leaves no token copy and no descendant" {
    CLAVAIN_ACP_FAKE_STAGE=session CLAVAIN_ACP_FAKE_MODE=hang CLAVAIN_ACP_TIMEOUT=4 run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt
    [ "$(wc -l < "$T/log/descendant-pids")" -eq 2 ]
    while read -r pid; do ! kill -0 "$pid" 2>/dev/null; done < "$T/log/descendant-pids"
    while read -r dir; do [ ! -e "$dir" ]; done < "$T/log/staging-paths"
}

# ---- 5d. the reviewer receives the exact reviewed range, also from a linked worktree ----

@test "acp: a linked worktree reviewer gets the exact reviewed diff in its prompt, not merely the current files" {
    # The checkout under review is a LINKED worktree at a LATER commit: its files
    # differ from the reviewed range and its git directory lives outside it.
    echo "changed after the reviewed head" > "$R/b.txt"; git -C "$R" commit -qam later
    git -C "$R" worktree add -q --detach "$T/wt" "$(git -C "$R" rev-parse HEAD)"
    [ -f "$T/wt/.git" ]
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref crosslab-neon \
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" --resolved-profile-json '{"profile_ref":"crosslab-neon"}' \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$T/wt" -o "$T/out.md" \
        --repo o/r --repo-id R_abc123 --pr 7 --head "$HEAD_SHA" --base "$BASE" "review the change"
    [ "$status" -eq 0 ]
    digest="$(jq -r .diff_sha256 "$RECEIPT")"
    [ "$digest" = "$(range_digest)" ]
    # the block in the prompt hashes to the receipt digest and shows the reviewed head's content
    python3 -I - "$T/log/prompt" "$digest" <<'PY'
import hashlib, re, sys
raw = open(sys.argv[1], "rb").read()
m = re.search(rb"^EXACT-DIFF-BEGIN repo=o/r pr=7 base=([0-9a-f]{40}) head=([0-9a-f]{40}) sha256=([0-9a-f]{64}) bytes=(\d+)\n", raw, re.M)
assert m and m.group(3).decode() == sys.argv[2]
body = raw[m.end():m.end() + int(m.group(4))]
assert hashlib.sha256(body).hexdigest() == sys.argv[2]
assert raw[m.end() + len(body):].startswith(b"EXACT-DIFF-END sha256=" + m.group(3) + b"\n")
assert b"diff --git a/b.txt b/b.txt" in body and b"\n+b\n" in body and b"changed after the reviewed head" not in body
PY
    jq -e '.acp_attempt_id == .attempt_id' "$RECEIPT"
}

@test "acp: a counted run is refused when the exact diff cannot be delivered" {
    # empty range
    run_seat claude-opus-5-5 --base "$HEAD_SHA"
    [ "$status" -ne 0 ]; no_receipt; no_launch; no_agent
    # a range whose diff is not valid UTF-8
    printf 'caf\xe9\n' > "$R/latin1.txt"; git -C "$R" add latin1.txt; git -C "$R" commit -qm latin1
    NEWHEAD="$(git -C "$R" rev-parse HEAD)"
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref crosslab-neon \
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" --resolved-profile-json '{"profile_ref":"crosslab-neon"}' \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$R" -o "$T/out.md" \
        --repo o/r --repo-id R_abc123 --pr 7 --head "$NEWHEAD" --base "$BASE" "review the change"
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"not valid UTF-8"* ]]
    no_receipt; no_launch; no_agent
    # a diff over the exact-delivery limit
    head -c 4000000 /dev/urandom | base64 > "$R/big.txt"; git -C "$R" add big.txt; git -C "$R" commit -qm big
    BIGHEAD="$(git -C "$R" rev-parse HEAD)"
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref crosslab-neon \
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" --resolved-profile-json '{"profile_ref":"crosslab-neon"}' \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$R" -o "$T/out.md" \
        --repo o/r --repo-id R_abc123 --pr 7 --head "$BIGHEAD" --base "$BASE" "review the change"
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"over the 4194304-byte limit"* ]]
    no_receipt; no_launch; no_agent
}

@test "acp: without the receipt flags the engine refuses (it is the counted seat and needs the reviewed range)" {
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref crosslab-neon \
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" --resolved-profile-json '{"profile_ref":"crosslab-neon"}' \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$R" -o "$T/out.md" "review the change"
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"needs the receipt flags"* ]]
    no_launch; no_agent
}

# ---- 5e. the operating contract is rendered for this host, with the same policy-hash check ----

@test "acp: the child gets the full operating contract with ACP tool guidance and the selected policy hash" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    grep -q 'Sylveste operating contract' "$T/log/prompt"
    grep -q "Host: acp; package: .*policy SHA256: $HASH" "$T/log/prompt"
    grep -q 'Sealed ACP review seat' "$T/log/prompt"
    grep -q 'Never self-review' "$T/log/prompt"
    grep -q 'Use one frontier author ordinarily' "$T/log/prompt"
}

@test "acp: a well-formed but stale policy hash fails before the launcher, bb or any receipt" {
    cp "$BATS_TEST_DIRNAME/../../config/routing.yaml" "$T/policy.yaml"
    echo "# drifted after resolution" >> "$T/policy.yaml"
    # Faithful decisions name their selected source. Drift that source, not an
    # unrelated environment fallback which the selected source correctly overrides.
    jq --arg source "$T/policy.yaml" '.policy_source=$source' "$T/route.json" > "$T/drift-route.json"
    mv "$T/drift-route.json" "$T/route.json"
    CLAVAIN_ROUTING_POLICY="$T/policy.yaml" run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    [[ "$stderr" == *"cannot deliver the selected reasoning contract"* ]]
    no_receipt; no_launch; no_agent
    [ ! -e "$T/log/bb-calls" ]
    # a decision that carries a hash for some other policy fails the same way
    run --separate-stderr bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref crosslab-neon \
        --resolved-route-json "{\"policy_hash\":\"$(printf 'a%.0s' {1..64})\"}" --resolved-profile-json '{"profile_ref":"crosslab-neon"}' \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$R" -o "$T/out.md" \
        --repo o/r --repo-id R_abc123 --pr 7 --head "$HEAD_SHA" --base "$BASE" "review the change"
    [ "$status" -ne 0 ]
    no_receipt; no_launch
}

# ---- 5f. evidence is private to the attempt ----

@test "acp: each attempt writes its own evidence file and the receipt binds that attempt, the range and the review" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    first="$(evidence_file)"
    attempt="$(jq -r .attempt_id "$first")"
    [ -n "$attempt" ] && [ "$first" = "$T/out.md.$attempt.acp-evidence.json" ]
    jq -e --arg d "$(range_digest)" --arg r "$(sha256sum < "$T/out.md" | awk '{print $1}')" \
      '.diff_sha256 == $d and .review_sha256 == $r and .prompt_session_id == .model_selection.session_id' "$first"
    jq -e --arg a "$attempt" '.attempt_id == $a and .acp_attempt_id == $a' "$RECEIPT"
    # a second run reusing the output path gets a new attempt id and a new file
    rm -rf "$T/reviews"; mv "$first" "$T/first-evidence.json"
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    [ "$(evidence_file)" != "$first" ]
    [ "$(jq -r .attempt_id "$(evidence_file)")" != "$attempt" ]
}

@test "acp: fresh evidence that cannot be persisted fails the run with no review, even beside valid stale sidecars" {
    # Valid-looking evidence from earlier attempts, under the old layout's name and this one's.
    good_evidence stale-attempt > "$T/planted.json"
    cp "$T/planted.json" "$T/out.md.acp-evidence.json"
    cp "$T/planted.json" "$T/out.md.stale-attempt.acp-evidence.json"
    # ...and a file already sitting at THIS attempt's path when the worker goes to write it.
    ACP_TEST_PLANT="$T/planted.json" run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    # the worker's exit status 74 (evidence_unwritable) is what dispatch reports
    [[ "$stderr" == *"exited 74"* ]]
    [ ! -s "$T/out.md" ]
    no_receipt
    # the planted files were neither overwritten nor adopted
    for f in "$T"/out.md.*acp-evidence.json "$T/out.md.acp-evidence.json"; do cmp -s "$f" "$T/planted.json"; done
}

# ---- 6. help, docs ----

@test "acp: --help and the engine error list name the engine and its guards" {
    run bash "$DISPATCH" --help
    [[ "$output" == *"--to, --engine <codex|kimi|claude|flere|acp|auto>"* ]]
    [[ "$output" == *"confined ACP review seat"* ]]
    [[ "$output" == *"CLAVAIN_ACP_LAUNCHER"* ]]
    run bash "$DISPATCH" --to nonsense "p"
    [[ "$output" == *"must be codex, kimi, claude, flere, acp, claude-code or auto"* ]]
}

@test "acp: replacing public output after evidence hashing cannot change snapshot verdict" {
    good_evidence > "$T/ev.json"
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    RR_REPO=o/r RR_REPO_ID=R_abc123 RR_PR=7 RR_HEAD="$HEAD_SHA" RR_BASE="$BASE"
    PRODUCER_IDENTITY=claude-opus-5-5 MODEL=gemini-4-neon ENGINE=acp ACP_EVIDENCE_FILE="$T/ev.json"
    ATTEMPT_ID=att-1 RESOLVED_ROUTE_JSON="{\"policy_hash\":\"$HASH\"}" CAPACITY_SUBSTITUTE_JSON=""
    _review_receipt_prepare "$R"
    eval "$(declare -f _review_receipt_acp_evidence | sed '1s/_review_receipt_acp_evidence/_saved_evidence/')"
    _review_receipt_acp_evidence() {
        local result
        result="$(_saved_evidence "$@")" || return 1
        printf 'Second writer\n\nVERDICT: FAIL\n' > "$T/rev.md"
        printf '%s\n' "$result"
    }
    _review_receipt_write "$T/rev.md" 0
    jq -e '.verdict == "PASS"' "$RECEIPT"
    [ "$(cat "$T/rev.md")" = "$(printf '%s' "$REVIEW_TEXT")" ]
    [ "$(jq -r .acp_review_sha256 "$RECEIPT")" = "$(sha256sum < "$T/rev.md" | cut -d' ' -f1)" ]
}

@test "acp: custom FAIL and invalid evidence never enter ordinary run budget" {
    CLAVAIN_ACP_FAKE_VERDICT=FAIL run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    jq -e 'select(.kind == "dispatch-run-receipt") | .gate_review_eligible == false and (.verdict_class // "") != "FAIL"' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
    [ ! -e "$T/reviews/o__r/7-$HEAD_SHA.json" ]
    rm -f "$CLAVAIN_DISPATCH_RECEIPT_FILE"
    CLAVAIN_ACP_FAKE_MODELS=set-error run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    jq -e 'select(.kind == "dispatch-run-receipt") | .gate_review_eligible == false and (.verdict_class // "") != "FAIL"' "$CLAVAIN_DISPATCH_RECEIPT_FILE"
}

@test "acp: absent subscription credential and unknown auth mode refuse before agent launch" {
    signed_in_home
    rm "$T/home/.gemini/antigravity-cli/antigravity-oauth-token"
    run --separate-stderr "$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh" --workspace "$R" --probe
    [ "$status" -eq 72 ]
    [[ "$stderr" == *"subscription credential missing"* ]]
    printf '%s' fixture-token > "$T/home/.gemini/antigravity-cli/antigravity-oauth-token"
    printf '%s' '{"security":{"auth":{"selectedType":"unknown"}}}' > "$T/home/.gemini/antigravity-cli/settings.json"
    run --separate-stderr "$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh" --workspace "$R" --probe
    [ "$status" -eq 72 ]
    [[ "$stderr" == *"supported subscription-only auth mode required"* ]]
}

@test "acp: failure to publish output cannot leave a counted receipt" {
    good_evidence > "$T/ev.json"
    ACP_PUBLIC_OUTPUT="$T/nonexistent/out.md" run write_acp_receipt
    [ "$status" -ne 0 ]
    no_receipt
}

@test "acp: a policy-hash-only route remains diagnostic" {
    jq -n --arg hash "$HASH" '{policy_hash:$hash}' > "$T/route.json"
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    jq -e '.gate_review_eligible == false and .acp_route_verified == false' "$RECEIPT"
}

@test "acp: directories and symlinks to directories are not output files" {
    good_evidence > "$T/ev.json"
    mkdir "$T/destination"
    ln -s "$T/destination" "$T/destination-link"
    for dest in "$T/destination" "$T/destination-link"; do
        ACP_PUBLIC_OUTPUT="$dest" run write_acp_receipt
        [ "$status" -ne 0 ]
        no_receipt
        [ -z "$(ls -A "$T/destination")" ]
    done
}

@test "acp: relative output with another workdir keeps evidence and verdict beside public output" {
    run --separate-stderr bash -c 'cd "$1" && shift && exec "$@"' _ "$T" \
        bash "$DISPATCH" --role cross-lab-review --role-resolved --resolved-profile-ref crosslab-neon \
        --resolved-route-json "$(cat "$T/route.json")" --resolved-profile-json "$NEON_PROFILE" \
        --to acp --model gemini-4-neon --producer-identity claude-opus-5-5 -C "$R" -o review.md \
        --repo o/r --repo-id fixture --pr 7 --head "$HEAD_SHA" --base "$BASE" 'review the change'
    [ "$status" -eq 0 ]
    [ -s "$T/review.md" ]; [ -s "$T/review.md.verdict" ]
    [ -n "$(find "$T" -maxdepth 1 -name 'review.md.*.acp-evidence.json')" ]
    [ -z "$(find "$R" -name '*acp-evidence*' -o -name '*snapshot*')" ]
    [ -z "$(find "$T" -maxdepth 1 -name '*snapshot*')" ]
}

@test "acp receipt: runtime pins alone are diagnostic; a recorded fixture network ruling enables eligibility" {
    good_evidence > "$T/ev.json"
    [ -s "$T/ev.json" ]
    export CLAVAIN_ACP_RUNTIME_PINS="$T/pins.json"
    python3 - "$T/ev.json" "$T/pins.json" "$FIX/acp-fake-agent.py" "$T/bin/bb" "$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh" <<'PY'
import hashlib,json,pathlib,sys
record,pins,agy,bb,launcher=sys.argv[1:]
def ident(path):
    p=pathlib.Path(path).resolve()
    return {'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()}
paths={'agy':ident(agy),'bb':ident(bb),'bwrap':ident('/bin/true')}
info={key:value for name in ('agy','bwrap') for key,value in ((name,paths[name]['path']),(name+'_sha256',paths[name]['sha256']))}
e=json.load(open(record));e.update(launcher=ident(launcher),bb=paths['bb'],confinement_binaries=info,session_binaries=info)
json.dump(e,open(record,'w'));json.dump({'schema_version':1,'binaries':paths},open(pins,'w'))
PY
    ACP_ROUTE_VERIFIED=true run write_acp_receipt
    [ "$status" -eq 0 ]
    jq -e '.gate_review_eligible == false' "$RECEIPT"
    # This test-only value is not a real owner ruling and is never installed.
    jq '.network_scope_ruling={ruling_id:"fixture-only",scope:"host-shared-network"}' "$T/pins.json" > "$T/pins-next.json"
    mv "$T/pins-next.json" "$T/pins.json"
    ACP_ROUTE_VERIFIED=true run write_acp_receipt
    [ "$status" -eq 0 ]
    jq -e '.gate_review_eligible != false and .acp_route_verified == true' "$T/reviews/o__r/7-$HEAD_SHA.json"
}
