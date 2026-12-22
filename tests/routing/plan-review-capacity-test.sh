#!/usr/bin/env bash
# mk-esex: a foundational plan review must degrade, not block, when the
# preferred other-lab reviewer is out of capacity. capacity-fallback-test.sh
# covers what `ic route dispatch` RESOLVES; this covers what dispatch.sh
# actually RUNS: --role plan-review under a Codex usage-limit failure, driven
# through the real dispatch walk (quota_exhausted -> next declared fallback).
#
# Invariants pinned here (reasoning-routing.md "Use one frontier author" and
# reasoning-routing-operations.md "Scope correction"):
#   - Opus 5.5 and Astra are the only plan-review seats; each
#     reviews the other lab's plans. Only a third lab's plan can degrade from
#     one to the other.
#   - No leg of the walk ever reviews with a model from the producer's lab.
#   - When no other lab is left, review stays blocked (non-zero exit).
set -euo pipefail
unset CLAVAIN_ROUTING_POLICY CLAVAIN_DECISION_CONTEXT CLAVAIN_POLICY_PROFILE CLAVAIN_SELECTED_ROOT

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

command -v ic >/dev/null 2>&1 || { echo "SKIP: ic not on PATH" >&2; exit 0; }
command -v jq >/dev/null 2>&1 || { echo "SKIP: jq not on PATH" >&2; exit 0; }

TMP_ROOT="$(mktemp -d)" || exit 1
TMP_ROOT="$(cd "$TMP_ROOT" && pwd -P)" || exit 1
trap 'rm -rf "$TMP_ROOT"' EXIT
mkdir -p "$TMP_ROOT/bin" "$TMP_ROOT/work"
git -C "$TMP_ROOT/work" init -q
git -C "$TMP_ROOT/work" -c user.email=test@example.com -c user.name=test commit -q --allow-empty -m init
# A re-check bead could only be filed from a project with its own .beads, so
# give the fixture one: "no bd call" below then means dispatch chose not to.
mkdir -p "$TMP_ROOT/work/.beads"

fail() {
  echo "FAIL: $1" >&2
  exit 1
}

# Fake codex: every model reports the Codex usage-limit error unless
# FAKE_CODEX_MODE=success. --version answers FAKE_CODEX_VERSION (default new
# enough for every declared minimum_codex_version), so a test can simulate an
# old Codex CLI and exercise the insufficient_codex_version pre-run skip. On
# success, real codex writes its answer to the file named by -o directly (not
# to stdout — dispatch.sh passes -o "$OUTPUT"), so the fixture does too;
# otherwise OUTPUT stays empty.
cat > "$TMP_ROOT/bin/codex" <<'FAKE_CODEX'
#!/usr/bin/env bash
if [[ "${1:-}" == "--version" ]]; then
  echo "codex-cli ${FAKE_CODEX_VERSION:-0.177.1}"
  exit 0
fi
model="" outfile=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "-m" ]] && model="${args[$((i+1))]:-}"
  [[ "${args[$i]}" == "-o" ]] && outfile="${args[$((i+1))]:-}"
done
printf '%s\n' "$model" >> "$FAKE_CODEX_LOG"
# dispatch.sh passes the Codex prompt as the last argument before its
# trailing --json (stdin is /dev/null), so log that the way the fake claude
# logs its stdin.
prompt=""
for a in "$@"; do [[ "$a" == --json ]] || prompt="$a"; done
if [[ -n "${FAKE_CODEX_PROMPT_LOG:-}" ]]; then
  { printf '%s' "$prompt"; printf '\n<<<END-OF-PROMPT>>>\n'; } >> "$FAKE_CODEX_PROMPT_LOG"
fi
if [[ "${FAKE_CODEX_MODE:-quota}" == success ]]; then
  [[ -z "$outfile" ]] || printf '%s\n' "${FAKE_CODEX_ANSWER:-VERDICT: CLEAN}" > "$outfile"
  echo '{"type":"task_complete","last_agent_message":"VERDICT: CLEAN"}'
  exit 0
fi
if [[ "${FAKE_CODEX_MODE:-quota}" == rate429 ]]; then
  # A pooled Codex lane whose own client already retried and gave up
  #: classifies rate_limited, distinct from the model-level
  # usage_limit_exceeded quota case below.
  echo '{"type":"error","message":"exceeded retry limit, last status: 429 Too Many Requests"}'
  echo '{"type":"turn.failed","error":{"message":"exceeded retry limit, last status: 429 Too Many Requests"}}'
  exit 1
fi
echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
FAKE_CODEX

# Fake claude: logs the --model it was given and its full stdin prompt
# (FAKE_CLAUDE_PROMPT_LOG; B1's re-check paragraph is verified there — real
# Claude receives the prompt via stdin, never argv). A model listed in
# FAKE_CLAUDE_QUOTA answers the way the Claude CLI's stream-json reports a
# subscription limit: error "rate_limit" plus the limit text, exit 1.
# Otherwise it answers with FAKE_CLAUDE_ANSWER (default "VERDICT: CLEAN") as
# a real stream-json result event, so dispatch's claude-response.py renders
# it into OUTPUT — required for B3 to parse a "## Re-check" section back out.
cat > "$TMP_ROOT/bin/claude" <<'FAKE_CLAUDE'
#!/usr/bin/env bash
model=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "--model" ]] && model="${args[$((i+1))]:-}"
done
printf '%s\n' "$model" >> "$FAKE_CLAUDE_LOG"
stdin_prompt="$(cat)"
if [[ -n "${FAKE_CLAUDE_PROMPT_LOG:-}" ]]; then
  { printf '%s' "$stdin_prompt"; printf '\n<<<END-OF-PROMPT>>>\n'; } >> "$FAKE_CLAUDE_PROMPT_LOG"
fi
if [[ " ${FAKE_CLAUDE_QUOTA:-} " == *" $model "* ]]; then
  text="You've hit your weekly limit · resets Sep 26, 7pm (UTC)"
  jq -cn --arg t "$text" '{type:"assistant",message:{content:[{type:"text",text:$t}]},error:"rate_limit"}'
  jq -cn --arg t "$text" '{type:"result",subtype:"success",is_error:true,result:$t}'
  exit 1
fi
jq -cn --arg t "${FAKE_CLAUDE_ANSWER:-VERDICT: CLEAN}" '{type:"result",subtype:"success",is_error:false,result:$t}'
FAKE_CLAUDE

# Fake bd: logs every call except a --help probe, so a test can show that a
# review filed nothing, without touching the real tracker.
cat > "$TMP_ROOT/bin/bd" <<'FAKE_BD'
#!/usr/bin/env bash
for a in "$@"; do
  if [[ "$a" == --help ]]; then
    echo "      --silent    Output only the issue ID (for scripting)"
    exit 0
  fi
done
{ printf '<<<BD-CALL>>>\n'; printf '%s\x1f' "$@"; printf '\n'; } >> "$FAKE_BD_LOG"
for a in "$@"; do
  if [[ "$a" == --silent ]]; then
    echo "fake-42"
    exit 0
  fi
done
echo "✓ Created issue: fake-42 — placeholder title"
FAKE_BD
chmod +x "$TMP_ROOT/bin/codex" "$TMP_ROOT/bin/claude" "$TMP_ROOT/bin/bd"

# With LEGACY_IC=1 this answers a review route like an ic from before lab
# exclusion: it asks the real ic for a third lab's route and puts the real
# producer back, so a same-lab seat can reach dispatch's launch check.
REAL_IC="$(command -v ic)"
cat > "$TMP_ROOT/bin/ic" <<EOF
#!/usr/bin/env bash
[[ -n "\${LEGACY_IC:-}" && "\$*" == *"route dispatch"* ]] || exec "$REAL_IC" "\$@"
EOF
cat >> "$TMP_ROOT/bin/ic" <<'EOF'
args=(); producer=""; take=""
for a in "$@"; do
  if [[ -n "$take" ]]; then producer="$a"; take=""; args+=(kimi-code/k3); continue; fi
  case "$a" in
    --producer-identity=*) producer="${a#*=}"; args+=(--producer-identity=kimi-code/k3) ;;
    --producer-identity) take=1; args+=("$a") ;;
    *) args+=("$a") ;;
  esac
done
EOF
cat >> "$TMP_ROOT/bin/ic" <<EOF
out="\$("$REAL_IC" "\${args[@]}")" || { rc=\$?; printf '%s\n' "\$out"; exit "\$rc"; }
jq --arg p "\$producer" '.producer_identity=\$p | .producer_model=\$p | .validator_relationship="different-model"' <<< "\$out"
EOF
chmod +x "$TMP_ROOT/bin/ic"
export PATH="$TMP_ROOT/bin:$PATH"
export CODEX_HOME="$TMP_ROOT/codex-home" CLAUDE_CONFIG_DIR="$TMP_ROOT/claude-home"
export FAKE_CODEX_LOG="$TMP_ROOT/codex.log"
export FAKE_CLAUDE_LOG="$TMP_ROOT/claude.log"
export FAKE_CLAUDE_PROMPT_LOG="$TMP_ROOT/claude-prompt.log"
export FAKE_CODEX_PROMPT_LOG="$TMP_ROOT/codex-prompt.log"
export FAKE_BD_LOG="$TMP_ROOT/bd.log"
export CLAVAIN_CONTEXT_GATEWAY_MODE=off
export CLAVAIN_BB_DIRECT_POOL=0
export CLAVAIN_ROUTING_POLICY="${PLAN_REVIEW_TEST_POLICY:-$ROOT/config/routing.yaml}"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true

CONTEXT_FILE="$TMP_ROOT/context.json"
printf '%s\n' '{"reasons":["foundational-invariants"],"rationale":"plan-review capacity degradation coverage","domain":"routing policy","investigation_active":false}' > "$CONTEXT_FILE"

# Runs one plan review; leaves the exit code in $rc and stderr in $TMP_ROOT/err.
# workdir defaults to $TMP_ROOT/work; beads_dir_override is forwarded as
# CLAVAIN_RECHECK_BEADS_DIR verbatim (blank by default). Both are ordinary
# function arguments, never read from the ambient shell environment, so a
# caller of this whole test script exporting CLAVAIN_RECHECK_BEADS_DIR (e.g.
# zklw sets it to /home/mk/hub) cannot leak into a block that didn't ask for
# it — only an explicit third argument opts a block into the override path.
run_review() {
  local producer="$1" workdir="${2:-$TMP_ROOT/work}" beads_dir_override="${3-}"
  : > "$FAKE_CODEX_LOG"; : > "$FAKE_CLAUDE_LOG"; : > "$FAKE_CLAUDE_PROMPT_LOG"; : > "$FAKE_CODEX_PROMPT_LOG"; : > "$FAKE_BD_LOG"
  rm -f "$TMP_ROOT/answer.md.recheck.md"
  (cd "$workdir" && ic init >/dev/null 2>&1) || true
  rc=0
  CLAVAIN_RECHECK_BEADS_DIR="$beads_dir_override" \
  bash "$ROOT/scripts/dispatch.sh" --role "${REVIEW_ROLE:-plan-review}" --producer-identity "$producer" \
    --context-file "$CONTEXT_FILE" -C "$workdir" -o "$TMP_ROOT/answer.md" \
    "review the plan" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
}

never_reviewed_by() {
  local label="$1" model="$2"
  if grep -qx -- "$model" "$FAKE_CODEX_LOG" "$FAKE_CLAUDE_LOG" 2>/dev/null; then
    fail "$label: the producer's own model $model reviewed its plan (codex: $(paste -sd' ' "$FAKE_CODEX_LOG"); claude: $(paste -sd' ' "$FAKE_CLAUDE_LOG"))"
  fi
}

# Prints the context_json of the most recent terminal (completed/failed)
# `ic route record` receipt from this run's dispatch(es), so a test can
# assert on capacity_substitute/recheck_items/recheck_source the way a real
# receipt consumer would. `_record_role_routing_decision` runs `ic route
# record`/`ic route list` with cwd=$WORKDIR ("-C $TMP_ROOT/work" here); an
# unrecognized project directory like a throwaway mktemp resolves to a
# shared fallback store also used by OTHER concurrent test/integration runs
# on this machine (not a per-directory db) — --agent/--model/--limit are
# accepted but silently ignored by the installed `ic`, so filter client-side
# on project_dir (recorded from that same cwd) to isolate this run's own
# rows. One dispatch call writes a terminal record per attempted candidate
# (e.g. Astra's quota_exhausted, then the one that actually finished the
# review) — sort by row id (insertion order) and take the LAST terminal
# record to land on the outcome the caller actually saw.
latest_receipt() {
  (cd "$TMP_ROOT/work" && ic route list --json 2>/dev/null) |
    jq -c --arg dir "$TMP_ROOT/work" '
      [.[] | select(.project_dir == $dir)] | sort_by(.id) |
      [.[] | (.context_json | fromjson) | select(.state == "completed" or .state == "failed")] | .[-1] // empty'
}

# Astra-authored plan: Opus 5.5 reviews; Astra must never review itself.
run_review gpt-6.3-astra
[[ "$rc" == 0 ]] || fail "Astra producer: expected success, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "Astra producer: expected claude-opus-5-5, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "Astra producer: Codex should never have been invoked, got: $(cat "$FAKE_CODEX_LOG")"
never_reviewed_by "Astra producer" gpt-6.3-astra

# Opus-authored plan: Astra is the only distinct reviewer, reached after the
# pre-walk producer_model_conflict exclusion of review-opus.
FAKE_CODEX_MODE=success run_review claude-opus-5-5
[[ "$rc" == 0 ]] || fail "Opus producer: expected success, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Opus producer: expected gpt-6.3-astra, got: $(cat "$FAKE_CODEX_LOG")"
never_reviewed_by "Opus producer" claude-opus-5-5

# Sonnet-produced plans go to Astra. When Astra is out of quota the review
# holds: Opus is from the producer's own lab and must not run.
FAKE_CODEX_MODE=success run_review claude-sonnet-5-5
[[ "$rc" == 0 ]] || fail "Sonnet producer: expected success, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Sonnet producer: expected Astra"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "Sonnet producer: same-lab Opus ran"
run_review claude-sonnet-5-5
[[ "$rc" != 0 ]] || fail "Sonnet producer, Astra out: expected a blocked review, got success"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Sonnet producer, Astra out: expected one Astra attempt"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "Sonnet producer, Astra out: a Claude model reviewed Claude work: $(cat "$FAKE_CLAUDE_LOG")"

# Sol-produced plan, Opus out of Claude quota: Astra is from Sol's lab, so the
# review holds after the one Opus attempt.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.1-sol
[[ "$rc" != 0 ]] || fail "Sol producer, Opus out: expected a blocked review, got success"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "Sol producer, Opus out: expected one claude-opus-5-5 attempt, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "Sol producer, Opus out: an OpenAI model reviewed OpenAI work: $(cat "$FAKE_CODEX_LOG")"
grep -q "quota_exhausted" "$TMP_ROOT/err" || fail "Sol producer, Opus out: the Opus quota failure left no record on stderr"

# A third lab's plan (Kimi), Opus out of Claude quota: the walk must continue to
# Astra. Before mk-esex the Claude limit classified as terminal_error and the
# fallback was suppressed, so this review blocked.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review kimi-code/k3
[[ "$rc" == 0 ]] || fail "Kimi producer, Opus out: expected review to degrade to Astra, got exit $rc: $(grep '^dispatch:' "$TMP_ROOT/err" | tail -3)"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "Kimi producer, Opus out: expected one claude-opus-5-5 attempt first, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Kimi producer, Opus out: expected the fallback gpt-6.3-astra, got: $(cat "$FAKE_CODEX_LOG")"

echo "PASS: plan review degrades to another lab's frontier model, or holds when only the producer's lab is left"

# Cross-lab review of Sol work, Opus out of quota. crosslab-opus and the
# validation-opus seat it reaches through validation-sol are both Opus 5.5;
# once that seat failed on capacity the walk must not retry it
# under the second profile_ref. The Kimi adapter cannot enforce the reasoning
# effort that its review seat states, so the review holds.
REVIEW_ROLE=cross-lab-review FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.1-sol
[[ "$rc" != 0 ]] || fail "cross-lab, Opus out: expected a blocked review, got success"
[[ "$(paste -sd' ' "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] \
  || fail "cross-lab, Opus out: expected one Opus attempt, got: $(paste -sd' ' "$FAKE_CLAUDE_LOG")"
grep -q "reuses claude/claude-opus-5-5, already unavailable" "$TMP_ROOT/err" \
  || fail "cross-lab, Opus out: the repeated Opus seat was not skipped by name"
grep -q "Kimi adapter cannot enforce reasoning effort; governed role unsupported" "$TMP_ROOT/err" \
  || fail "cross-lab, Opus out: Kimi was not refused for its missing effort control: $(tail -5 "$TMP_ROOT/err")"
never_reviewed_by "cross-lab, Opus out" gpt-6.1-sol

echo "PASS: a seat that failed on capacity is not retried under another profile_ref"

# Opus-authored plan, Codex out: no distinct frontier seat is left, so the
# review blocks (fail-closed) and never falls through to Opus itself.
run_review claude-opus-5-5
[[ "$rc" != 0 ]] || fail "Opus producer, Codex out: expected a blocked review (non-zero exit), got success"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Opus producer, Codex out: expected one gpt-6.3-astra attempt, got: $(cat "$FAKE_CODEX_LOG")"
grep -q "quota_exhausted" "$TMP_ROOT/err" || fail "Opus producer, Codex out: the Astra quota failure left no record on stderr"
never_reviewed_by "Opus producer, Codex out" claude-opus-5-5

# Same, with Codex 429 (exhausted retries, not model-level quota): per
# mk-nh6v this classifies rate_limited and gets the same single account-pool
# retry (none available here: CLAVAIN_BB_DIRECT_POOL=0), then blocks.
FAKE_CODEX_MODE=rate429 run_review claude-opus-5-5
[[ "$rc" != 0 ]] || fail "Opus producer, Codex 429: expected a blocked review (non-zero exit), got success"
grep -q "rate_limited" "$TMP_ROOT/err" || fail "Opus producer, Codex 429: the Astra 429 failure left no record on stderr"
never_reviewed_by "Opus producer, Codex 429" claude-opus-5-5

# Astra-authored plan, Opus out: Astra is the producer, so nothing is left.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.3-astra
[[ "$rc" != 0 ]] || fail "Astra producer, Opus out: expected a blocked review (non-zero exit), got success"
never_reviewed_by "Astra producer, Opus out" gpt-6.3-astra

echo "PASS: plan review stays blocked rather than self-reviewing when no distinct frontier model is available"

# --- A same-lab route never launches, whoever resolved it ---------------
#
# LEGACY_IC (above) hands dispatch a same-lab route after a capacity failure.
# dispatch used to run it as a provisional "capacity substitute" with a
# re-check bead. The review launch check now refuses it, so nothing from the
# producer's lab can write a verdict.
refused_same_lab() {
  local label="$1"
  [[ "$rc" != 0 ]] || fail "$label: expected a refusal, got success"
  grep -q "review launch refused" "$TMP_ROOT/err" || fail "$label: no refusal on stderr: $(tail -5 "$TMP_ROOT/err")"
  [[ ! -s "$FAKE_CODEX_LOG" ]] || fail "$label: an OpenAI model reviewed OpenAI work: $(cat "$FAKE_CODEX_LOG")"
  [[ ! -s "$FAKE_BD_LOG" ]] || fail "$label: unexpectedly called bd: $(cat "$FAKE_BD_LOG")"
  [[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "$label: unexpectedly wrote a re-check sidecar"
}
LEGACY_IC=1 FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.1-sol
refused_same_lab "same-lab fallback after a quota failure"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "same-lab fallback: expected one Opus attempt first, got: $(cat "$FAKE_CLAUDE_LOG")"

echo "PASS: a same-lab fallback is refused at launch, with no verdict and no re-check bead"

# Kimi producer, Opus out of quota: the walk reaches Astra (openai), a
# different lab than the producer (moonshot) — not a capacity substitute.
# No re-check paragraph, no sidecar, no bead, even though this is also a
# fallback-walk review.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review kimi-code/k3
[[ "$rc" == 0 ]] || fail "cross-lab (not substitute): expected review to degrade to Astra, got exit $rc"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "cross-lab (not substitute): expected the fallback gpt-6.3-astra, got: $(cat "$FAKE_CODEX_LOG")"
grep -q "capacity-substitute" "$FAKE_CODEX_PROMPT_LOG" 2>/dev/null && fail "cross-lab (not substitute): the Astra prompt unexpectedly carried the re-check paragraph"
[[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "cross-lab (not substitute): unexpectedly wrote a recheck sidecar"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "cross-lab (not substitute): unexpectedly filed a bd create call"
receipt="$(latest_receipt)"
[[ "$(jq -r '.capacity_substitute' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt capacity_substitute was not null: $receipt"
[[ "$(jq -r '.recheck_items' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt recheck_items was not null: $receipt"
[[ "$(jq -r '.recheck_source' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt recheck_source was not null: $receipt"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt recheck_bead was not null: $receipt"
# P3 (round-2 review finding 7): _dispatch_ic_version used to be recorded
# only inside an already-marked capacity_substitute; this receipt is the
# opposite case (capacity_substitute is null, asserted above) and must
# still carry a non-null ic_version, since that field's own stated purpose
# is auditing whether an old `ic` explains a review that was NOT flagged.
[[ "$(jq -r '.ic_version' <<< "$receipt")" != "null" ]] || fail "cross-lab (not substitute): receipt ic_version was null on an unmarked review receipt: $receipt"

echo "PASS: a different-lab fallback review is not treated as a capacity substitute, and still records ic_version"

# review-opus is excluded pre-walk by ic (available_models omits Opus:
# model_unavailable), and review-astra is from the Sol producer's lab. ic
# holds the review; a legacy ic that offers Astra anyway is refused at launch.
jq -c '. + {available_models: ["gpt-6.3-astra"]}' "$CONTEXT_FILE" > "$TMP_ROOT/context-no-opus.json"
FAKE_CODEX_MODE=success CONTEXT_FILE="$TMP_ROOT/context-no-opus.json" run_review gpt-6.1-sol
[[ "$rc" != 0 && ! -s "$FAKE_CODEX_LOG" && ! -s "$FAKE_CLAUDE_LOG" ]] || fail "pre-walk exclusion only: expected a held review with no reviewer run, got exit $rc"
LEGACY_IC=1 FAKE_CODEX_MODE=success CONTEXT_FILE="$TMP_ROOT/context-no-opus.json" run_review gpt-6.1-sol
refused_same_lab "same-lab seat after a pre-walk exclusion"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "same-lab seat after a pre-walk exclusion: review-opus should never have been launched"

# review-opus is excluded pre-walk with fallback_reason=producer_model_conflict
# (producer is also claude-opus-5-5) and review-astra is skipped pre-run via
# insufficient_codex_version (an old Codex CLI, never actually invoked). No
# candidate remains, so the review blocks without running any reviewer.
FAKE_CODEX_VERSION="0.100.0" run_review claude-opus-5-5
[[ "$rc" != 0 ]] || fail "producer_model_conflict plus version skip: expected a blocked review, got success"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "producer_model_conflict plus version skip: review-astra should never have been actually attempted, got: $(cat "$FAKE_CODEX_LOG")"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "producer_model_conflict plus version skip: no Claude reviewer should have run, got: $(cat "$FAKE_CLAUDE_LOG")"
grep -q "requires Codex >=" "$TMP_ROOT/err" || fail "producer_model_conflict plus version skip: expected the insufficient_codex_version pre-run skip recorded on stderr: $(cat "$TMP_ROOT/err")"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "producer_model_conflict plus version skip: unexpectedly filed a bd create call"

echo "PASS: a pre-walk exclusion never opens a same-lab review; producer_model_conflict plus a version skip blocks"

# mk-dabt: a producer_model_conflict exclusion alone, with the walk completing
# on review-astra and no operational failure, leaves capacity_substitute null.
FAKE_CODEX_MODE=success run_review claude-opus-5-5
[[ "$rc" == 0 ]] || fail "producer_model_conflict alone: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "producer_model_conflict alone: expected review-astra to actually review, got: $(cat "$FAKE_CODEX_LOG")"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "producer_model_conflict alone: review-opus should never have been reached, got: $(cat "$FAKE_CLAUDE_LOG")"
never_reviewed_by "producer_model_conflict alone" claude-opus-5-5
[[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "producer_model_conflict alone: unexpectedly wrote a recheck sidecar"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "producer_model_conflict alone: unexpectedly filed a bd create call"
receipt="$(latest_receipt)"
[[ "$(jq -r '.capacity_substitute' <<< "$receipt")" == "null" ]] || fail "producer_model_conflict alone: receipt capacity_substitute was not null: $receipt"

echo "PASS: mk-dabt: a producer_model_conflict exclusion alone is not a capacity substitute"

# --- mk-c66x: a stale .recheck.md must not survive a reused OUTPUT path ----
#
# dispatch.sh resets OUTPUT and OUTPUT.verdict for every fresh attempt (see
# "Role output paths are fresh attempt artifacts" above the main dispatch
# loop) but, before this fix, never touched OUTPUT.recheck.md. A stale
# sidecar left by an EARLIER attempt that reused the same -o path (a retry,
# or two unrelated dispatch.sh invocations sharing one OUTPUT) survived
# untouched into an attempt that itself files nothing this time — here, an
# explicit "None." — silently misleading anyone who reads the sidecar
# expecting it to reflect only the current attempt. Seed the stale file
# directly (run_review's own `rm -f` before each call would otherwise mask
# exactly the bug this covers) and invoke dispatch.sh the same way run_review
# does.
: > "$FAKE_CODEX_LOG"; : > "$FAKE_CLAUDE_LOG"; : > "$FAKE_CLAUDE_PROMPT_LOG"; : > "$FAKE_BD_LOG"
printf '# Re-check by the other lab\n\n- stale item from a previous attempt at this OUTPUT path\n' > "$TMP_ROOT/answer.md.recheck.md"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true
rc=0
CLAVAIN_RECHECK_BEADS_DIR="" CLAVAIN_BEAD_ID="bd-parent-stale" \
  FAKE_CLAUDE_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\nNone.\n')" \
  bash "$ROOT/scripts/dispatch.sh" --role plan-review --producer-identity gpt-6-sol \
  --context-file "$CONTEXT_FILE" -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" \
  "review the plan" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
[[ "$rc" == 0 ]] || fail "stale recheck sidecar: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "stale recheck sidecar: a stale .recheck.md from a prior attempt at this OUTPUT path survived an attempt that itself filed nothing: $(cat "$TMP_ROOT/answer.md.recheck.md" 2>/dev/null)"

echo "PASS: mk-c66x: a stale .recheck.md sidecar does not survive a reused OUTPUT path"

# --- A 3-seat fixture policy, independent of the real seat list ----------
#
#   - fixture-seat-a: the producer's lab, and also unavailable.
#   - fixture-seat-b: the producer's lab, available. It must not review.
#   - fixture-seat-c: another lab. It reviews.
FIXTURE_POLICY="$TMP_ROOT/fixture-routing.yaml"
cat > "$FIXTURE_POLICY" <<'FIXTURE_YAML'
reasoning:
  frontier_models: [gpt-9-fixture-a, gpt-9-fixture-b, claude-9-fixture-c]
  frontier_reasons: [unresolved-success-criteria, foundational-invariants, broad-consequences, difficult-verification, capability-failure]
  dual_review_reasons: [foundational-invariants, broad-consequences]
  strikes: 2
dispatch:
  models:
    gpt-9-fixture-a: {lab: openai, backend: codex, efforts: [high], status: active}
    gpt-9-fixture-b: {lab: openai, backend: codex, efforts: [high], status: active}
    claude-9-fixture-c: {lab: anthropic, backend: claude, efforts: [high], status: active}
  roles:
    plan-review: fixture-seat-a
  tiers:
    fixture-seat-a:
      role: plan-review
      backend: codex
      model: gpt-9-fixture-a
      reasoning_effort: high
      service_tier: standard
      fallbacks: [fixture-seat-b]
    fixture-seat-b:
      role: plan-review
      backend: codex
      model: gpt-9-fixture-b
      reasoning_effort: high
      service_tier: standard
      fallbacks: [fixture-seat-c]
    fixture-seat-c:
      role: plan-review
      backend: claude
      model: claude-9-fixture-c
      reasoning_effort: high
      service_tier: standard
FIXTURE_YAML

jq -c '. + {available_models: ["gpt-9-fixture-b", "claude-9-fixture-c"]}' "$CONTEXT_FILE" > "$TMP_ROOT/context-fixture.json"
CLAVAIN_ROUTING_POLICY="$FIXTURE_POLICY" CONTEXT_FILE="$TMP_ROOT/context-fixture.json" FAKE_CODEX_MODE=success run_review gpt-9-fixture-a
[[ "$rc" == 0 ]] || fail "3-seat fixture policy: expected seat-c to review, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "3-seat fixture policy: a seat from the producer's lab ran: $(cat "$FAKE_CODEX_LOG")"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-9-fixture-c" ]] || fail "3-seat fixture policy: expected claude-9-fixture-c, got: $(cat "$FAKE_CLAUDE_LOG")"
LEGACY_IC=1 CLAVAIN_ROUTING_POLICY="$FIXTURE_POLICY" CONTEXT_FILE="$TMP_ROOT/context-fixture.json" FAKE_CODEX_MODE=success run_review gpt-9-fixture-a
refused_same_lab "3-seat fixture policy, legacy ic"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "3-seat fixture policy, legacy ic: a refusal must not fall through to another launch"

echo "PASS: 3-seat fixture policy: both same-lab seats are skipped and the other lab reviews; a legacy same-lab route is refused"
