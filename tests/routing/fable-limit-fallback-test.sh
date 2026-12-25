#!/usr/bin/env bash
# mk-6b3r5: replay the real Claude CLI's limit output through dispatch.sh and
# assert that the same work runs on Opus 5.6 at high. one-shot-author-test.sh
# covers what `ic` resolves; this covers what dispatch.sh runs. No model starts:
# claude and codex are fakes.
set -euo pipefail
unset CLAVAIN_ROUTING_POLICY CLAVAIN_DECISION_CONTEXT CLAVAIN_POLICY_PROFILE CLAVAIN_SELECTED_ROOT CLAVAIN_REQUIRE_USAGE

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
command -v ic >/dev/null 2>&1 || { echo "FAIL: real ic required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "FAIL: jq required" >&2; exit 1; }

TMP_ROOT="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$TMP_ROOT"' EXIT
mkdir -p "$TMP_ROOT/bin" "$TMP_ROOT/work" "$TMP_ROOT/state"
git -C "$TMP_ROOT/work" init -q
git -C "$TMP_ROOT/work" -c user.email=test@example.com -c user.name=test commit -q --allow-empty -m init
fail() { echo "FAIL: $1" >&2; exit 1; }

cat > "$TMP_ROOT/bin/codex" <<'FAKE_CODEX'
#!/usr/bin/env bash
if [[ "${1:-}" == "--version" ]]; then echo "codex-cli 0.177.1"; exit 0; fi
echo codex >> "$FAKE_LOG"
if [[ -n "${FAKE_CODEX_REFUSAL:-}" ]]; then
  jq -cn --arg m "$FAKE_CODEX_REFUSAL" '{type:"turn.failed",error:{message:$m}}'
  exit 1
fi
echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
FAKE_CODEX

# Logs "<model> <effort>". FAKE_FAILING_MODEL (Fable unless set) replays
# FAKE_FABLE_STREAM, output captured from the real CLI
# (tests/fixtures/claude-cli-errors), or fails with only FAKE_FABLE_STDERR; every
# other model succeeds. The CLI exits 1 on every error.
cat > "$TMP_ROOT/bin/claude" <<'FAKE_CLAUDE'
#!/usr/bin/env bash
model="" effort="" session=00000000-0000-4000-8000-000000000001
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "--model" ]] && model="${args[$((i+1))]:-}"
  [[ "${args[$i]}" == "--effort" ]] && effort="${args[$((i+1))]:-}"
  [[ "${args[$i]}" == "--session-id" ]] && session="${args[$((i+1))]:-}"
done
printf '%s %s\n' "$model" "$effort" >> "$FAKE_LOG"
cat >/dev/null
if [[ "$model" == "${FAKE_FAILING_MODEL:-claude-fable-5-2}" ]]; then
  if [[ -n "${FAKE_FABLE_STREAM:-}" ]]; then
    # The real CLI reports the session it was given.
    sed "s/\"session_id\":\"[^\"]*\"/\"session_id\":\"$session\"/g" "$FAKE_FABLE_STREAM"
  fi
  if [[ -n "${FAKE_FABLE_STDERR:-}" ]]; then printf '%s\n' "$FAKE_FABLE_STDERR" >&2; fi
  exit 1
fi
export FAKE_ANSWER_TEXT=$'CRITERION: none\nVERDICT: PASS'
"$RECORD_CLAUDE_SESSION" "$@"
jq -cn --arg t "$FAKE_ANSWER_TEXT" '{type:"result",subtype:"success",is_error:false,result:$t}'
FAKE_CLAUDE
chmod +x "$TMP_ROOT/bin/codex" "$TMP_ROOT/bin/claude"

export PATH="$TMP_ROOT/bin:$PATH"
export FAKE_LOG="$TMP_ROOT/launches.log"
export XDG_STATE_HOME="$TMP_ROOT/state" CLAUDE_CONFIG_DIR="$TMP_ROOT/claude-config"
export RECORD_CLAUDE_SESSION="$ROOT/tests/fixtures/claude-session/record.sh"
export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0 CLAVAIN_RECHECK_BEADS_DIR=""
export CLAVAIN_ROUTING_POLICY="$ROOT/config/routing.yaml"
printf '%s\n' '{"reasons":[],"rationale":"replayed Fable limit"}' > "$TMP_ROOT/routine.json"
printf '%s\n' '{"reasons":[],"rationale":"replayed Fable limit","scope":"fable-limit"}' > "$TMP_ROOT/scoped.json"
printf '%s\n' '{"reasons":[],"rationale":"replayed Fable limit","available_models":["claude-fable-5-2","claude-opus-5-6"]}' > "$TMP_ROOT/two-models.json"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true

FIXTURES="$ROOT/tests/fixtures/claude-cli-errors"
RECEIPTS="$TMP_ROOT/state/clavain/dispatch-receipts.jsonl"
run() { # Fable stream ("" for none), context, then dispatch arguments
  export FAKE_FABLE_STREAM="${1:+$FIXTURES/$1.jsonl}"
  local context="$2"; shift 2
  [[ -z "$FAKE_FABLE_STREAM" || -s "$FAKE_FABLE_STREAM" ]] || fail "missing fixture $FAKE_FABLE_STREAM"
  : > "$FAKE_LOG"; rm -f "$RECEIPTS"; rc=0
  bash "$ROOT/scripts/dispatch.sh" "$@" --context-file "$TMP_ROOT/$context.json" \
    -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" "do the work" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
  launches="$(paste -sd, "$FAKE_LOG")"
}

receipt() { # what it is, then the jq condition the last receipt must meet
  jq -se --arg policy "$(sha256sum "$CLAVAIN_ROUTING_POLICY" | cut -d' ' -f1)" \
    "(.[-1].policy_hash == \$policy) and ($2)" "$RECEIPTS" >/dev/null ||
    fail "$1 has the wrong receipt: $(tail -1 "$RECEIPTS")"
}

for limit in fable-limit weekly-limit session-limit; do
  run "$limit" routine --role one-shot-author
  [[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high,claude-opus-5-6 high" ]] ||
    fail "$limit must move the work to Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
  receipt "$limit" 'length == 2
    and (.[0] | .model == "claude-fable-5-2" and .outcome == "failed")
    and (.[1] | .role == "one-shot-author" and .model == "claude-opus-5-6" and .effort == "high"
      and .outcome == "completed" and .fallback_reason == "quota_exhausted")'
done

# Anything else is reported and stops after the one Fable launch.
stops() { # what it is, Fable stream
  local context
  for context in routine two-models; do
    run "$2" "$context" --role one-shot-author
    [[ "$rc" != 0 && "$launches" == "claude-fable-5-2 high" ]] ||
      fail "$1 must not start the fallback ($context), got exit $rc, launches '$launches'"
  done
}
# With only these two models available, a limit still moves the work.
run fable-limit two-models --role one-shot-author
[[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high,claude-opus-5-6 high" ]] ||
  fail "a limit must move the work when only Fable and Opus 5.6 are available, got exit $rc, launches '$launches'"
stops "a passing 429" throttled
stops "an overloaded server" overloaded
stops "a rejected login" login-rejected
stops "denied access" access-denied
stops "a bare nonzero exit" ""
export FAKE_FABLE_STDERR="Error: request timed out"
stops "a timeout" ""
# mk-e4mq2: no other model gets work that a login, an access rule or the
# provider's safety filter stopped.
export FAKE_FABLE_STDERR="This request was flagged for potentially high-risk cyber activity."
stops "a safety refusal" ""
receipt "a safety refusal" 'length == 1 and .[0].outcome == "failed"'
unset FAKE_FABLE_STDERR

# A measured run never swaps seats. Its usage cannot be reconciled with the CLI's
# zero-token error message, so it ends as an accounting error and the limit text
# stays in the raw event stream.
export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$TMP_ROOT/usage.jsonl"
stops "a measured run" fable-limit
unset CLAVAIN_REQUIRE_USAGE CLAVAIN_REVIEW_EVENTS
jq -se '.[-1] | .terminal and (.complete | not)' "$TMP_ROOT/usage.jsonl" >/dev/null ||
  fail "a measured run must end with incomplete usage: $(tail -1 "$TMP_ROOT/usage.jsonl")"
grep -qF "hit your Fable limit" "$TMP_ROOT"/usage.jsonl.*.raw.jsonl ||
  fail "a measured run must keep the limit message in its raw event stream"

# The opt-in plan review runs Opus 5.6 high for another lab's plan.
fable_limit_review() { # Opus stream ("" for none)
  run "$1" scoped --role plan-review --policy-profile fable-limit --producer-identity "${producer:-gpt-6.3-astra}"
}
fable_limit_review ""
[[ "$rc" == 0 && "$launches" == "claude-opus-5-6 high" ]] ||
  fail "fable-limit plan review must run Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
grep -qx "STATUS: pass" "$TMP_ROOT/answer.md.verdict" || fail "the plan review's verdict was not recorded"
receipt "fable-limit plan review" 'length == 1 and (.[0] | .role == "plan-review"
  and .model == "claude-opus-5-6" and .effort == "high" and .outcome == "completed"
  and .observed_model == "claude-opus-5-6" and .observed_effort == "high"
  and .policy_profile == "fable-limit" and .producer_identity == "gpt-6.3-astra"
  and .validator_relationship == "different-model")'

# Claude Code can answer with an older model without failing. That could be the
# model that wrote the plan, so the review must not count and nothing else runs.
uncounted() { # what it is; the FAKE_ANSWER_* settings are exported by the caller
  fable_limit_review ""
  [[ "$rc" != 0 && "$launches" == "claude-opus-5-6 high" ]] ||
    fail "$1 must fail after one launch, got exit $rc, launches '$launches'"
  grep -q "^STATUS: error" "$TMP_ROOT/answer.md.verdict" || fail "$1 must leave an error verdict"
  grep -q "reviewer_identity_unproven" "$TMP_ROOT/answer.md.verdict" || fail "$1 must name the reason"
  receipt "$1" 'length == 1 and .[0].outcome == "failed" and (.[0] | has("verdict_class") | not)'
}
export FAKE_ANSWER_MODEL=claude-opus-5-5
uncounted "a review answered by Opus 5.5"
unset FAKE_ANSWER_MODEL
export FAKE_ANSWER_EFFORT=medium
uncounted "a review answered at medium"
unset FAKE_ANSWER_EFFORT
export FAKE_ANSWER_NONE=1
uncounted "a review with no session record"
unset FAKE_ANSWER_NONE

# A stopped review reports its cause: it never moves on to its Astra fallback.
# Codex answers here, so a wrong walk shows up as a second launch.
export FAKE_FAILING_MODEL=claude-opus-5-6
stopped_review() { # what it is, Opus stream
  fable_limit_review "$2"
  [[ "$rc" != 0 && "$launches" == "claude-opus-5-6 high" ]] ||
    fail "$1 must stop the review after one launch, got exit $rc, launches '$launches'"
}
producer=gemini-4-neon
stopped_review "a rejected login" login-rejected
stopped_review "denied access" access-denied
export FAKE_FABLE_STDERR="This request was flagged for potentially high-risk cyber activity."
stopped_review "a safety refusal" ""
stopped_review "a safety refusal beside a limit" fable-limit
unset FAKE_FABLE_STDERR
# The same review does reach Astra on a plain limit, so the cases above prove a stop.
fable_limit_review fable-limit
[[ "$launches" == "claude-opus-5-6 high,codex" ]] ||
  fail "a limited Opus 5.6 review must move to Astra, got launches '$launches': $(tail -3 "$TMP_ROOT/err")"
unset FAKE_FAILING_MODEL
# For a Claude plan Astra reviews first. Its refusal stops the review; its limit
# is what moves the review to Opus 5.6.
producer=claude-opus-5-5
export FAKE_CODEX_REFUSAL="This request was flagged for potentially high-risk cyber activity."
fable_limit_review ""
[[ "$rc" != 0 && "$launches" == "codex" ]] ||
  fail "a review that Astra refused must stop, got exit $rc, launches '$launches'"
unset FAKE_CODEX_REFUSAL
fable_limit_review ""
[[ "$rc" == 0 && "$launches" == "codex,claude-opus-5-6 high" ]] ||
  fail "a limited Astra review must move to Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
unset producer

echo "PASS: a replayed Fable limit runs the same work on Opus 5.6 at high"
