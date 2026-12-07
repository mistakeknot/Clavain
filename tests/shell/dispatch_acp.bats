#!/usr/bin/env bats
# Engine "acp" (crosslab-neon, gemini-4-neon): confined, read-only cross-lab
# review seat. Everything here is offline: a fake launcher and a fake ACP agent
# stand in for the confined `agy acp`, and a fake `bb` serves the push counters.
# No test starts a model, a bb thread or a network connection.

bats_require_minimum_version 1.5.0

setup() {
    load test_helper
    DISPATCH="$BATS_TEST_DIRNAME/../../scripts/dispatch.sh"
    FIX="$BATS_TEST_DIRNAME/fixtures"
    T="$(mktemp -d)"
    mkdir -p "$T/bin" "$T/log" "$T/state"
    R="$T/repo"; git init -q -b main "$R"
    git -C "$R" config user.email t@t; git -C "$R" config user.name t
    echo a > "$R/a.txt"; git -C "$R" add a.txt; git -C "$R" commit -qm base
    BASE="$(git -C "$R" rev-parse HEAD)"
    echo b > "$R/b.txt"; git -C "$R" add b.txt; git -C "$R" commit -qm head
    HEAD_SHA="$(git -C "$R" rev-parse HEAD)"
    HASH="$(sha256sum "$BATS_TEST_DIRNAME/../../config/routing.yaml" | awk '{print $1}')"
    # The routing-decision store is not under test; a stub ic accepts the records.
    printf '#!/usr/bin/env bash\nexit 0\n' > "$T/bin/ic"; chmod +x "$T/bin/ic"
    export PATH="$T/bin:$PATH"
    RECEIPT="$T/reviews/o__r/7-$HEAD_SHA.json"

    # fake bb: `push-notifications counts --thread T --json`; call N prints $T/counts.N
    cat > "$T/bin/bb" <<EOF
#!/usr/bin/env bash
echo "\$*" >> "$T/log/bb-calls"
n=\$(wc -l < "$T/log/bb-calls")
[[ "\$1 \$2 \$3 \$4 \$5" == "push-notifications counts --thread fixture-thread --json" ]] || exit 2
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
    export CLAVAIN_ACP_BB_BIN="$T/bin/bb"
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
        --resolved-route-json "{\"policy_hash\":\"$HASH\"}" \
        --resolved-profile-json '{"profile_ref":"crosslab-neon"}' \
        --to acp --model gemini-4-neon --reasoning-effort medium --service-tier standard \
        --producer-identity "$producer" -C "$R" -o "$T/out.md" \
        --repo o/r --repo-id R_abc123 --pr 7 --head "$HEAD_SHA" --base "$BASE" "$@" "review the change"
}
no_receipt() { [[ -z "$(find "$T/reviews" -name '*.json' 2>/dev/null)" ]]; }
no_agent() { [[ ! -e "$T/log/prompt" ]]; }
no_launch() { [[ ! -e "$T/log/launcher-calls" ]]; }

# ---- 1. the engine runs and writes the normal review receipt ----

@test "acp: a clean review writes a google receipt with engine, model and 0/0/0 push counts" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    grep -q '^VERDICT: PASS$' "$T/out.md"
    [ -f "$RECEIPT" ]
    jq -e '.kind == "cross-lab-review-receipt" and .role == "cross-lab-review" and .verdict == "PASS"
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
    real="$(cd "$R" && pwd -P)"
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

@test "acp: an unlisted verdict word gets no usable receipt" {
    CLAVAIN_ACP_FAKE_VERDICT=APPROVE run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    [ "$(jq -r .verdict "$RECEIPT")" = UNKNOWN ]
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
    [ "$(jq -r .failure_class "$T/out.md.acp-evidence.json")" = confinement_probe_failed ]
}

@test "acp: a nonzero push count before the run fails closed before the agent starts" {
    echo '{"question":1,"turn-end":0,"error":0}' > "$T/counts.1"
    run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt; no_agent; no_launch
    [ "$(jq -r .failure_class "$T/out.md.acp-evidence.json")" = push_count_nonzero ]
}

@test "acp: a nonzero push count after the run fails closed for each kind" {
    for kind in question turn-end error; do
        rm -f "$T/log/bb-calls" "$T/log/prompt" "$T/out.md"
        jq -n --arg k "$kind" '{question:0,"turn-end":0,error:0} | .[$k] = 1' > "$T/counts.2"
        run_seat claude-opus-5-5
        [ "$status" -ne 0 ]
        no_receipt
        [ ! -s "$T/out.md" ]
        [ "$(jq -c .push_counts_after "$T/out.md.acp-evidence.json" | jq -r --arg k "$kind" '.[$k]')" = 1 ]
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
    CLAVAIN_ACP_BB_BIN="$T/bin/absent" run_seat claude-opus-5-5
    [ "$status" -ne 0 ]; no_receipt; no_agent
    unset BB_THREAD_ID
    run_seat claude-opus-5-5
    [ "$status" -ne 0 ]; no_receipt; no_agent; no_launch
    [ "$(jq -r .failure_class "$T/out.md.acp-evidence.json")" = push_count_unavailable ]
}

@test "acp: a timeout fails closed, leaves no receipt and no running agent" {
    CLAVAIN_ACP_FAKE_MODE=hang CLAVAIN_ACP_TIMEOUT=2 run_seat claude-opus-5-5
    [ "$status" -ne 0 ]
    no_receipt
    [ ! -s "$T/out.md" ]
    [ "$(jq -r .failure_class "$T/out.md.acp-evidence.json")" = timeout ]
    [ -z "$(pgrep -f 'acp-fake-agent.py acp --disable-telemetry' || true)" ]
}

@test "acp: dispatch selects gemini-4-neon on the wire before the prompt and the receipt carries the selection" {
    run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    [ "$(jq -c . "$T/log/set_model")" = '{"modelId":"gemini-4-neon","sessionId":"s1"}' ]
    [ "$(sed -n '1,4p' "$T/log/events" | tr '\n' ' ')" = 'initialize session/new session/set_model session/prompt ' ]
    [ "$(cat "$T/log/model_at_prompt")" = gemini-4-neon ]
    jq -e '.model_selection.method == "session/set_model" and .confirmed != false' "$T/out.md.acp-evidence.json"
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
# status alone never yields a counted receipt.
write_acp_receipt() {
    source "$BATS_TEST_DIRNAME/../../scripts/lib-review-receipt.sh"
    RR_REPO=o/r RR_REPO_ID=R_abc123 RR_PR=7 RR_HEAD="$HEAD_SHA" RR_BASE="$BASE"
    PRODUCER_IDENTITY=claude-opus-5-5 MODEL=gemini-4-neon ENGINE=acp ACP_EVIDENCE_FILE="$T/ev.json"
    RESOLVED_ROUTE_JSON="{\"policy_hash\":\"$HASH\"}" CAPACITY_SUBSTITUTE_JSON=""
    printf 'Findings: none\n\nVERDICT: PASS\n' > "$T/rev.md"
    _review_receipt_prepare "$R"
    _review_receipt_write "$T/rev.md" 0
}
good_evidence() {
    jq -n '{schema:"clavain.acp-review-evidence.v1",engine:"acp",model:"gemini-4-neon",outcome:"ok",
      confinement_probe:"pass",push_counts_before:{question:0,"turn-end":0,error:0},
      push_counts_after:{question:0,"turn-end":0,error:0},
      model_selection:{method:"session/set_model",session_id:"s1",model_id:"gemini-4-neon",
        default_model_id:"gemini-default",available_model_ids:["gemini-4-neon","gemini-default"],confirmed:true}}'
}

@test "acp receipt: good evidence is copied into the receipt" {
    good_evidence > "$T/ev.json"
    run write_acp_receipt
    [ "$status" -eq 0 ]
    jq -e '.engine == "acp" and .model == "gemini-4-neon" and .push_counts_before.question == 0' "$RECEIPT"
    jq -e '.model_selection.method == "session/set_model" and .model_selection.model_id == "gemini-4-neon"' "$RECEIPT"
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
    for n in 1 2 3 4 5 6 7 8 9 10 11; do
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
    for n in 1 2 3 4 5 6 7 8 9 10 11 12 13; do
        cp "$T/e$n.json" "$T/ev.json"
        run write_acp_receipt
        [ "$status" -ne 0 ]
        no_receipt
    done
}

@test "acp receipt: a missing or symlinked evidence file leaves no receipt" {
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
    jq -e 'has("engine") | not' "$RECEIPT"
    jq -e 'has("push_counts_before") | not' "$RECEIPT"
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
    jq -e '.approvals == {approved:2,denied:4}' "$T/out.md.acp-evidence.json"
}

# ---- 5b. the bundled launcher with real bwrap (still offline: the agent is a stand-in) ----

@test "acp: through the bundled launcher an agent sees a read-only repository, no host home and a clean environment" {
    command -v bwrap >/dev/null || skip "bwrap not installed"
    mkdir -p "$T/home/.gemini/antigravity-cli" "$T/home/.ssh"
    echo secret > "$T/home/.ssh/marker"; echo token > "$T/home/.gemini/antigravity-cli/antigravity-oauth-token"
    cat > "$T/agy" <<'AGENT'
#!/usr/bin/env python3
import json, os, sys
def send(o): print(json.dumps(o), flush=True)
for line in sys.stdin:
    m = json.loads(line); r = m.get("id"); k = m.get("method")
    if k == "initialize": send({"jsonrpc": "2.0", "id": r, "result": {"protocolVersion": 1}})
    elif k == "session/new":
        cwd = m["params"]["cwd"]
        send({"jsonrpc": "2.0", "id": r, "result": {"sessionId": "s", "models": {"currentModelId": "other",
              "availableModels": [{"modelId": "other"}, {"modelId": "gemini-4-neon"}]}}})
    elif k == "session/set_model":
        send({"jsonrpc": "2.0", "id": r, "result": {}} if m["params"] == {"sessionId": "s", "modelId": "gemini-4-neon"}
             else {"jsonrpc": "2.0", "id": r, "error": {"code": -32602, "message": "bad model"}})
    elif k == "session/prompt":
        out = []
        try: open(os.path.join(cwd, "agent-wrote-this"), "w").close(); out.append("workspace-writable")
        except OSError: out.append("workspace-readonly")
        try: open(os.path.join(cwd, "a.txt"), "a").close(); out.append("file-writable")
        except OSError: out.append("file-readonly")
        out.append("ssh-visible" if os.path.exists(os.path.expanduser("~/.ssh")) else "ssh-hidden")
        out.append("env-secret" if any(w in n for n in os.environ for w in ("KEY", "TOKEN", "SECRET")) else "env-clean")
        out.append("read-ok" if open(os.path.join(cwd, "a.txt")).read() == "a\n" else "read-bad")
        text = "Confinement: " + ",".join(out) + "\n\nVERDICT: PASS\n"
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
        send({"jsonrpc": "2.0", "id": r, "result": {"stopReason": "end_turn"}})
AGENT
    chmod +x "$T/agy"
    export HOME="$T/home" CLAVAIN_ACP_AGY="$T/agy" CLAVAIN_ACP_AGY_HOME="$T/home/.gemini"
    unset CLAVAIN_ACP_LAUNCHER
    run --separate-stderr "$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh" --workspace "$R" --probe
    [ "$status" -eq 0 ] || skip "bwrap cannot create the sandbox here"
    SOME_TOKEN=leak-me run_seat claude-opus-5-5
    [ "$status" -eq 0 ]
    grep -q 'Confinement: workspace-readonly,file-readonly,ssh-hidden,env-clean,read-ok' "$T/out.md"
    [ ! -e "$R/agent-wrote-this" ]
    [ -f "$RECEIPT" ]
    [ "$(cat "$T/home/.ssh/marker")" = secret ]
}

@test "acp: the bundled launcher refuses agy without --disable-telemetry and its probe fails on a writable repository" {
    command -v bwrap >/dev/null || skip "bwrap not installed"
    mkdir -p "$T/home/.gemini/antigravity-cli"
    export HOME="$T/home" CLAVAIN_ACP_AGY=/bin/true CLAVAIN_ACP_AGY_HOME="$T/home/.gemini"
    L="$BATS_TEST_DIRNAME/../../scripts/confine-agy-review.sh"
    run --separate-stderr "$L" --workspace "$R" -- acp
    [ "$status" -eq 65 ]
    run --separate-stderr "$L" --workspace "$R" --probe
    [ "$status" -eq 0 ] || skip "bwrap cannot create the sandbox here"
    # A bwrap wrapper that mounts the repository writable must fail the probe.
    cat > "$T/bin/bwrap-rw" <<'WRAPPER'
#!/usr/bin/env bash
args=("$@")
for i in "${!args[@]}"; do
  if [[ "${args[$i]}" == --ro-bind && "${args[$((i+1))]}" == "${args[$((i+2))]}" && "${args[$((i+1))]}" == */repo ]]; then
    args[$i]=--bind
  fi
done
exec bwrap "${args[@]}"
WRAPPER
    chmod +x "$T/bin/bwrap-rw"
    CLAVAIN_ACP_BWRAP="$T/bin/bwrap-rw" run --separate-stderr "$L" --workspace "$R" --probe
    [ "$status" -ne 0 ]
    [[ "$output" == *"CONFINE-PROBE: FAIL workspace writable"* ]]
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
