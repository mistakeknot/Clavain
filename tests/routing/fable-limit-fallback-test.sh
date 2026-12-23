#!/usr/bin/env bash
# mk-6b3r5: replay the Claude CLI's real Fable limit message through dispatch.sh
# and assert that the same work runs on Opus 5.6 at high. one-shot-author-test.sh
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
echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
FAKE_CODEX

# Logs "<model> <effort>". Fable answers with FAKE_FABLE_TEXT as a rate_limit
# error (or FAKE_FABLE_ERROR, plus FAKE_FABLE_ERRORS on the result), the shape the
# CLI's stream-json uses; every other model succeeds. Token counts are included
# so that a measured run can reconcile them.
cat > "$TMP_ROOT/bin/claude" <<'FAKE_CLAUDE'
#!/usr/bin/env bash
model="" effort=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "--model" ]] && model="${args[$((i+1))]:-}"
  [[ "${args[$i]}" == "--effort" ]] && effort="${args[$((i+1))]:-}"
done
printf '%s %s\n' "$model" "$effort" >> "$FAKE_LOG"
cat >/dev/null
if [[ "$model" == claude-fable-5-2 ]]; then
  jq -cn --arg m "$model" '{type:"system",subtype:"init",model:$m}'
  [[ "${FAKE_FABLE_ERROR:-}" == none ]] ||
    jq -cn --arg m "$model" --arg t "$FAKE_FABLE_TEXT" --arg e "${FAKE_FABLE_ERROR:-rate_limit}" \
      '{type:"assistant",message:{id:"msg1",model:$m,usage:{input_tokens:3,output_tokens:1},content:[{type:"text",text:$t}]},error:$e}'
  jq -cn --arg m "$model" --arg t "$FAKE_FABLE_TEXT" --argjson errors "${FAKE_FABLE_ERRORS:-[]}" \
    '{type:"result",subtype:"success",is_error:true,result:$t,usage:{input_tokens:3,output_tokens:1},
      modelUsage:{($m):{inputTokens:3,outputTokens:1}}}
     + (if $errors == [] then {} else {subtype:"error_during_execution",errors:$errors} end)'
  exit 1
fi
jq -cn '{type:"result",subtype:"success",is_error:false,result:"VERDICT: PASS\nCRITERION: none"}'
FAKE_CLAUDE
chmod +x "$TMP_ROOT/bin/codex" "$TMP_ROOT/bin/claude"

export PATH="$TMP_ROOT/bin:$PATH"
export FAKE_LOG="$TMP_ROOT/launches.log"
export XDG_STATE_HOME="$TMP_ROOT/state"
export CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0 CLAVAIN_RECHECK_BEADS_DIR=""
export CLAVAIN_ROUTING_POLICY="$ROOT/config/routing.yaml"
printf '%s\n' '{"reasons":[],"rationale":"replayed Fable limit"}' > "$TMP_ROOT/routine.json"
printf '%s\n' '{"reasons":[],"rationale":"replayed Fable limit","scope":"fable-limit"}' > "$TMP_ROOT/scoped.json"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true

LIMIT="You've reached your Fable limit. Switch to another model, or manage usage credits at claude.ai/settings/usage?from=cc_cli_limit_message, to continue."
run() { # fable text, context, then dispatch arguments
  export FAKE_FABLE_TEXT="$1"
  local context="$2"; shift 2
  : > "$FAKE_LOG"; rc=0
  bash "$ROOT/scripts/dispatch.sh" "$@" --context-file "$TMP_ROOT/$context.json" \
    -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" "do the work" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
  launches="$(paste -sd, "$FAKE_LOG")"
}

for text in "$LIMIT" "You've reached your Fable 5.2 limit." "You've hit your Fable limit · resets 3pm (UTC)"; do
  run "$text" routine --role one-shot-author
  [[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high,claude-opus-5-6 high" ]] ||
    fail "'$text' must move the work to Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
done

# Anything else is reported and stops after the one Fable launch.
stops() { # what it is, fable text
  run "$2" routine --role one-shot-author
  [[ "$rc" != 0 && "$launches" == "claude-fable-5-2 high" ]] ||
    fail "$1 must not start the fallback, got exit $rc, launches '$launches'"
}
stops "a passing 429" "API Error: Request rejected (429) · retry later"
stops "a request rate limit" "You've reached your request rate limit (429). Please retry after 1 second."
stops "a context window limit" "You've reached your context window limit."
export FAKE_FABLE_ERROR=permission_denied
stops "a denial" "Permission denied by policy."
export FAKE_FABLE_ERROR=timeout
stops "a timeout" "You've reached your time limit."
stops "a timeout that quotes the limit" "$LIMIT"
export FAKE_FABLE_ERROR=none FAKE_FABLE_ERRORS='["permission_denied"]'
stops "a result that lists a denial" "$LIMIT"
unset FAKE_FABLE_ERROR FAKE_FABLE_ERRORS

# A measured run launches Fable once, reconciles its tokens, reports the limit
# and never swaps seats.
export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$TMP_ROOT/usage.jsonl"
stops "a measured run" "$LIMIT"
unset CLAVAIN_REQUIRE_USAGE CLAVAIN_REVIEW_EVENTS
jq -se '[.[] | select(.terminal)] | length == 1 and .[0].complete and .[0].status == "failed" and .[0].budget_tokens == 4' \
  "$TMP_ROOT/usage.jsonl" >/dev/null ||
  fail "a measured run must record complete usage for the failed attempt: $(tail -1 "$TMP_ROOT/usage.jsonl")"
grep -qF "reached your Fable limit" "$TMP_ROOT/answer.md" ||
  fail "a measured run must report the limit, got: $(head -5 "$TMP_ROOT/answer.md")"

# The opt-in plan review runs Opus 5.6 high for another lab's plan.
run "$LIMIT" scoped --role plan-review --policy-profile fable-limit --producer-identity gpt-6.3-astra
[[ "$rc" == 0 && "$launches" == "claude-opus-5-6 high" ]] ||
  fail "fable-limit plan review must run Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"

echo "PASS: a replayed Fable limit runs the same work on Opus 5.6 at high"
