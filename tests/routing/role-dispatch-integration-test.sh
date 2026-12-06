#!/usr/bin/env bash
# Real Intercore resolver + SQLite audit store, fake model backend. No paid calls.
set -euo pipefail
unset CLAVAIN_ROUTING_POLICY CLAVAIN_DECISION_CONTEXT CLAVAIN_POLICY_PROFILE CLAVAIN_SELECTED_ROOT
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
command -v ic >/dev/null
TMP_ROOT="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP_ROOT"' EXIT
mkdir -p "$TMP_ROOT/bin" "$TMP_ROOT/work"
git init -q "$TMP_ROOT/work"
git -C "$TMP_ROOT/work" -c user.name=fixture -c user.email=fixture@example.invalid commit -qm fixture --allow-empty
cat > "$TMP_ROOT/bin/codex" <<'CODEX'
#!/usr/bin/env bash
if [[ "${1:-}" == --version ]]; then echo 'codex-cli 0.153.3'; exit 0; fi
while (( $# )); do
  if [[ "$1" == -o ]]; then
    [[ "${FAKE_CODEX_NO_OUTPUT:-0}" == 1 ]] || printf '%s\n' 'VERDICT: CLEAN' > "$2"
    break
  fi
  shift
done
echo '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":3}}'
exit "${FAKE_CODEX_EXIT:-0}"
CODEX
chmod +x "$TMP_ROOT/bin/codex"
export FAKE_CLAUDE="$ROOT/tests/fixtures/claude-tool-policy/fake-claude.py"
export FIXTURE_INVOCATIONS="$TMP_ROOT/invocations"
cat > "$TMP_ROOT/bin/claude" <<'CLAUDE'
#!/usr/bin/env bash
printf '%s\n' invocation >> "$FIXTURE_INVOCATIONS"
exec python3 "$FAKE_CLAUDE" "$@"
CLAUDE
chmod +x "$TMP_ROOT/bin/claude"
export PATH="$TMP_ROOT/bin:$PATH" CLAVAIN_CONTEXT_GATEWAY_MODE=off
export CLAVAIN_BB_DIRECT_POOL=0 CLAVAIN_POOL_HEADROOM=0
# ic 0.3.5 can resolve an ambient route store despite init in a temporary cwd.
# Bind both dispatch writes and every assertion to this test's database.
export CLAVAIN_INTERCORE_DB="$TMP_ROOT/intercore.db"
(cd "$TMP_ROOT" && ic --db="$CLAVAIN_INTERCORE_DB" init >/dev/null)
route_records() {
  (cd "$TMP_ROOT" && ic --db="$CLAVAIN_INTERCORE_DB" --json route list "$@")
}
# Reusing a report path must not attach a previous attempt's verdict at start.
printf '%s\n' 'STALE PRIOR ATTEMPT' > "$TMP_ROOT/result.md.verdict"
CLAVAIN_RUN_ID=integration-run CLAVAIN_BEAD_ID=integration-bead DISPATCH_SESSION_ID=integration-parent bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" -o "$TMP_ROOT/result.md" 'fixture only' >/dev/null
records="$(route_records --limit=10)"
jq -e 'length == 2 and all(.[]; .dispatch_id != null and .session_id == "integration-parent" and (.policy_hash | length == 64))' <<< "$records" >/dev/null
jq -e 'all(.[]; .run_id == "integration-run" and .bead_id == "integration-bead" and (.context_json | fromjson | .run_id == "integration-run" and .bead_id == "integration-bead"))' <<< "$records" >/dev/null
jq -e '[.[] | .context_json | fromjson] | all(.[]; .resolved_profile.profile.model == "gpt-6.2-sol" and .resolved_profile.profile.model_identity == "gpt-6.2-sol" and .resolved_route.fallback_chain[0].profile.model == "claude-sonnet-5-5") and ([.[].state] | sort == ["completed","started"]) and ([.[].attempt_id] | unique | length == 1)' <<< "$records" >/dev/null
jq -e '[.[] | .context_json | fromjson | select(.state == "started")] | length == 1 and all(.[]; .result.verdict == "")' <<< "$records" >/dev/null || { echo 'FAIL: started record inherited a prior verdict' >&2; exit 1; }
jq -e '[.[] | .context_json | fromjson | select(.state == "completed")] | length == 1 and all(.[]; .result.verdict | contains("STATUS: pass"))' <<< "$records" >/dev/null
# A later successful process that fails to write its report must not inherit
# either the old output text or its synthesized pass verdict.
FAKE_CODEX_NO_OUTPUT=1 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" -o "$TMP_ROOT/result.md" 'no output fixture' >/dev/null
latest="$(route_records --limit=20 | jq 'sort_by(.id) | reverse | .[:2]')"
jq -e '[.[] | .context_json | fromjson | select(.state == "completed")] | length == 1 and all(.[]; .result.verdict | contains("STATUS: warn"))' <<< "$latest" >/dev/null || { echo 'FAIL: terminal record inherited a prior pass verdict' >&2; exit 1; }
# An unwriteable report target fails before execution and cannot attach an old
# sidecar even though the failure itself is a terminal lifecycle state.
mkdir "$TMP_ROOT/report-directory"
printf '%s\n' 'STALE PRIOR ATTEMPT' > "$TMP_ROOT/report-directory.verdict"
if bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" -o "$TMP_ROOT/report-directory" 'bad output fixture' >/dev/null 2>&1; then
  echo 'FAIL: unwriteable report target accepted' >&2; exit 1
fi
latest="$(route_records --limit=20 | jq 'sort_by(.id) | reverse | .[:2]')"
jq -e '[.[] | .context_json | fromjson | select(.state == "failed")] | length == 1 and all(.[]; .result.verdict == "" and .result.failure_class == "terminal_configuration")' <<< "$latest" >/dev/null
sonnet="$(bash "$ROOT/scripts/dispatch.sh" --dry-run --role validation --producer-identity 'anthropic/claude-sonnet-5-5[1m]' -C "$TMP_ROOT/work" fixture 2>&1)"
# Claude-produced code goes to the other lab first (cross_lab_first): Sol.
[[ "$sonnet" == *'gpt-6.2-sol'* && "$sonnet" != *'claude-sonnet-5-5'* ]]
# A decorated Opus identity must still exclude Opus as its own validator.
opus="$(bash "$ROOT/scripts/dispatch.sh" --dry-run --role validation --producer-identity 'anthropic/claude-opus-5-5[1m]' -C "$TMP_ROOT/work" fixture 2>&1)"
[[ "$opus" == *'gpt-6.2-sol'* && "$opus" != *'claude-opus-5-5'* ]]
if astra="$(bash "$ROOT/scripts/dispatch.sh" --dry-run --via zaka --role validation --producer-identity codex/gpt-6.2-astra -C "$TMP_ROOT/work" fixture 2>&1)"; then
  echo 'FAIL: supervised tool use accepted a transport without synchronous admission' >&2; exit 1
fi
[[ "$astra" == *'needs a synchronous direct transport'* ]]
echo 'PASS: real Intercore identity, dispatch and immutable SQLite audit integration'

# Budget-bound production dispatch works with stock macOS awk and records raw
# usage; failures retain the actual model exit rather than tee's status.
CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$TMP_ROOT/usage.jsonl" bash "$ROOT/scripts/dispatch.sh" --role routine-execution -C "$TMP_ROOT/work" -o "$TMP_ROOT/budget.md" 'usage fixture' >/dev/null
jq -e 'select(.type == "turn.completed") | .usage.input_tokens == 7' "$TMP_ROOT/usage.jsonl" >/dev/null
if FAKE_CODEX_EXIT=7 CLAVAIN_REQUIRE_USAGE=1 CLAVAIN_REVIEW_EVENTS="$TMP_ROOT/failed-usage.jsonl" bash "$ROOT/scripts/dispatch.sh" --role routine-execution -C "$TMP_ROOT/work" -o "$TMP_ROOT/failed.md" 'failure fixture' >/dev/null 2>&1; then
  echo 'FAIL: model failure lost in usage pipeline' >&2; exit 1
fi
echo 'PASS: production budget dispatch records usage and preserves model failure without GNU awk'

# The chosen Claude route has an eligible fallback. Neither that fallback nor
# an account retry may start after the synthetic terminal tool denial.
export CLAVAIN_DISPATCH_RECEIPT_FILE="$TMP_ROOT/denial-receipts.jsonl"
if FIXTURE_MODE=parallel bash "$ROOT/scripts/dispatch.sh" --role plan-review \
    --producer-identity gpt-6.2-sol -C "$TMP_ROOT/work" -o "$TMP_ROOT/denied.md" \
    'inert denial fixture' >"$TMP_ROOT/denial.log" 2>&1; then
  echo 'FAIL: terminal Claude denial succeeded' >&2; exit 1
fi
if [[ ! -f "$FIXTURE_INVOCATIONS" || "$(cat "$FIXTURE_INVOCATIONS")" != invocation ]]; then
  cat "$TMP_ROOT/denial.log" >&2
  echo 'FAIL: expected exactly one Claude attempt' >&2; exit 1
fi
grep -q "terminal class 'terminal_policy'; fallback suppressed" "$TMP_ROOT/denial.log"
! grep -q FIXTURE_EXECUTED "$TMP_ROOT/denial.log"
jq -es 'length == 1 and .[0].failure_class == "terminal_policy" and
        (.[0] | has("verdict_class") | not) and
        .[0].observed_requests == [{"message_id":"msg_fixture_1","model":"claude-opus-5-5"}]' \
  "$CLAVAIN_DISPATCH_RECEIPT_FILE" >/dev/null
echo 'PASS: terminal Claude tool denial admits zero subsequent calls and suppresses retries'
