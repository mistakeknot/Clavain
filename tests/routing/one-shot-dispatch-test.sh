#!/usr/bin/env bash
# mk-6b3r5: what dispatch.sh launches for one-shot authoring, with the real Claude
# CLI's error output replayed. Opus 5.6 at high runs first and Astra takes over
# only when Opus is unavailable; Fable runs only when its tier is named.
# one-shot-author-test.sh covers what `ic` resolves. No model starts: claude and
# codex are fakes.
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

# Logs "<model> <effort>". FAKE_FAILING_MODEL replays FAKE_STREAM, output captured
# from the real CLI (tests/fixtures/claude-cli-errors), or fails with only
# FAKE_STDERR; every other model succeeds. The CLI exits 1 on every error.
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
if [[ "$model" == "${FAKE_FAILING_MODEL:-none}" ]]; then
  if [[ -n "${FAKE_STREAM:-}" ]]; then
    # The real CLI reports the session it was given.
    sed "s/\"session_id\":\"[^\"]*\"/\"session_id\":\"$session\"/g" "$FAKE_STREAM"
  fi
  if [[ -n "${FAKE_STDERR:-}" ]]; then printf '%s\n' "$FAKE_STDERR" >&2; fi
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
printf '%s\n' '{"reasons":[],"rationale":"replayed one-shot"}' > "$TMP_ROOT/context.json"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true

FIXTURES="$ROOT/tests/fixtures/claude-cli-errors"
RECEIPTS="$TMP_ROOT/state/clavain/dispatch-receipts.jsonl"
run() { # error stream ("" for none), then dispatch arguments
  export FAKE_STREAM="${1:+$FIXTURES/$1.jsonl}"; shift
  [[ -z "$FAKE_STREAM" || -s "$FAKE_STREAM" ]] || fail "missing fixture $FAKE_STREAM"
  : > "$FAKE_LOG"; rm -f "$RECEIPTS"; rc=0
  bash "$ROOT/scripts/dispatch.sh" "$@" --context-file "$TMP_ROOT/context.json" \
    -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" "do the work" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
  launches="$(paste -sd, "$FAKE_LOG")"
}

receipt() { # what it is, then the jq condition the last receipt must meet
  jq -se --arg policy "$(sha256sum "$CLAVAIN_ROUTING_POLICY" | cut -d' ' -f1)" \
    "(.[-1].policy_hash == \$policy) and ($2)" "$RECEIPTS" >/dev/null ||
    fail "$1 has the wrong receipt: $(tail -1 "$RECEIPTS")"
}

# Opus 5.6 at high runs first, and its success ends the job.
run "" --role one-shot-author
[[ "$rc" == 0 && "$launches" == "claude-opus-5-6 high" ]] ||
  fail "one-shot-author must run Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
receipt "one-shot-author" 'length == 1 and (.[0] | .role == "one-shot-author"
  and .model == "claude-opus-5-6" and .effort == "high" and .outcome == "completed")'

# A usage limit moves the same work to Astra. The fake Codex is at its limit too,
# so the job fails there; what matters is that Astra was asked, and nobody else.
export FAKE_FAILING_MODEL=claude-opus-5-6
for limit in weekly-limit session-limit; do
  run "$limit" --role one-shot-author
  [[ "$rc" != 0 && "$launches" == "claude-opus-5-6 high,codex" ]] ||
    fail "$limit on Opus 5.6 must move to Astra, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
  receipt "$limit" 'length == 2
    and (.[0] | .model == "claude-opus-5-6" and .outcome == "failed")
    and (.[1] | .role == "one-shot-author" and .model == "gpt-6.3-astra" and .effort == "high"
      and .fallback_reason == "quota_exhausted")'
done

# Anything else is reported and stops after the one Opus launch.
stops() { # what it is, error stream
  run "$2" --role one-shot-author
  [[ "$rc" != 0 && "$launches" == "claude-opus-5-6 high" ]] ||
    fail "$1 must not start the fallback, got exit $rc, launches '$launches'"
}
stops "a passing 429" throttled
stops "an overloaded server" overloaded
stops "a rejected login" login-rejected
stops "denied access" access-denied
stops "a bare nonzero exit" ""
export FAKE_STDERR="Error: request timed out"
stops "a timeout" ""
# mk-e4mq2: no other model gets work that a login, an access rule or the
# provider's safety filter stopped.
export FAKE_STDERR="This request was flagged for potentially high-risk cyber activity."
stops "a safety refusal" ""
receipt "a safety refusal" 'length == 1 and .[0].outcome == "failed"'
unset FAKE_STDERR

# A measured run never swaps seats. Its usage cannot be reconciled with the CLI's
# zero-token error message, so it ends as an accounting error and the limit text
# stays in the raw event stream.
export CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$TMP_ROOT/usage.jsonl"
stops "a measured run" weekly-limit
unset CLAVAIN_REQUIRE_USAGE CLAVAIN_REVIEW_EVENTS
jq -se '.[-1] | .terminal and (.complete | not)' "$TMP_ROOT/usage.jsonl" >/dev/null ||
  fail "a measured run must end with incomplete usage: $(tail -1 "$TMP_ROOT/usage.jsonl")"
grep -qF "hit your weekly limit" "$TMP_ROOT"/usage.jsonl.*.raw.jsonl ||
  fail "a measured run must keep the limit message in its raw event stream"

# Fable runs when its tier is named. Its own limit then moves the work to Opus 5.6.
unset FAKE_FAILING_MODEL
run "" --tier one-shot-fable
[[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high" ]] ||
  fail "--tier one-shot-fable must run Fable 5.2 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
export FAKE_FAILING_MODEL=claude-fable-5-2
run fable-limit --tier one-shot-fable
[[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high,claude-opus-5-6 high" ]] ||
  fail "a named Fable run at its limit must move to Opus 5.6 high, got exit $rc, launches '$launches': $(tail -3 "$TMP_ROOT/err")"
run login-rejected --tier one-shot-fable
[[ "$rc" != 0 && "$launches" == "claude-fable-5-2 high" ]] ||
  fail "a named Fable run with a rejected login must stop, got exit $rc, launches '$launches'"

echo "PASS: one-shots run on Opus 5.6 at high, then Astra; Fable runs only when named"
