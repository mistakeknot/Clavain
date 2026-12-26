#!/usr/bin/env bash
# Dispatch-level coverage for one-shot authoring: Opus 5.6 at high runs first,
# Astra at high takes over on usage limits, refusals/login errors stop after
# one launch, and Fable 5.2 runs only when `--tier one-shot-fable` is named.
# No real model starts: claude and codex are local fakes.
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
model="" effort=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "-m" ]] && model="${args[$((i+1))]:-}"
  [[ "${args[$i]}" == model_reasoning_effort=* ]] && effort="${args[$i]#model_reasoning_effort=}"
done
printf '%s %s\n' "$model" "${effort//\"/}" >> "$FAKE_LOG"
echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
FAKE_CODEX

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
if [[ "$model" == "${FAKE_FAILING_MODEL:-none}" ]]; then
  case "${FAKE_MODE:-}" in
    weekly-limit)
      t="You've hit your weekly limit · resets Dec 28, 7pm (UTC)"
      jq -cn --arg t "$t" '{type:"assistant",message:{content:[{type:"text",text:$t}]},error:"rate_limit"}'
      jq -cn --arg t "$t" '{type:"result",subtype:"success",is_error:true,result:$t}'
      ;;
    login-rejected)
      echo "Invalid API key · Please run /login" >&2
      ;;
    safety-refusal)
      echo "This request was flagged for potentially high-risk cyber activity." >&2
      ;;
  esac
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
printf '%s\n' '{"reasons":[],"rationale":"one-shot dispatch coverage"}' > "$TMP_ROOT/context.json"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true

RECEIPTS="$TMP_ROOT/state/clavain/dispatch-receipts.jsonl"
run() { # mode, then dispatch arguments
  export FAKE_MODE="$1"; shift
  : > "$FAKE_LOG"; rm -f "$RECEIPTS"; rc=0
  bash "$ROOT/scripts/dispatch.sh" "$@" --context-file "$TMP_ROOT/context.json" \
    -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" "build one-shot" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
  launches="$(paste -sd, "$FAKE_LOG")"
}

# 1. Default one-shot-author runs Opus 5.6 at high.
run "" --role one-shot-author
[[ "$rc" == 0 && "$launches" == "claude-opus-5-6 high" ]] \
  || fail "one-shot-author must run Opus 5.6 high, got rc=$rc launches='$launches'"

# 2. Usage limit on Opus 5.6 moves the work to Astra at high.
export FAKE_FAILING_MODEL=claude-opus-5-6
run weekly-limit --role one-shot-author
[[ "$rc" != 0 && "$launches" == "claude-opus-5-6 high,gpt-6.3-astra high" ]] \
  || fail "Opus 5.6 limit must move to Astra high, got rc=$rc launches='$launches'"
jq -se 'length == 2 and .[0].model == "claude-opus-5-6" and .[1].model == "gpt-6.3-astra" and .[1].effort == "high" and .[1].fallback_reason == "quota_exhausted"' "$RECEIPTS" >/dev/null \
  || fail "quota fallback receipt mismatch: $(cat "$RECEIPTS")"

# 3. Rejected login and safety refusal stop after one Opus launch.
for stop_mode in login-rejected safety-refusal; do
  run "$stop_mode" --role one-shot-author
  [[ "$rc" != 0 && "$launches" == "claude-opus-5-6 high" ]] \
    || fail "$stop_mode must stop after one launch, got rc=$rc launches='$launches'"
done

# 4. Fable 5.2 runs only when named, and falls back to Opus 5.6 high on limit.
unset FAKE_FAILING_MODEL
run "" --tier one-shot-fable
[[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high" ]] \
  || fail "--tier one-shot-fable must run Fable 5.2 high, got rc=$rc launches='$launches'"
export FAKE_FAILING_MODEL=claude-fable-5-2
run weekly-limit --tier one-shot-fable
[[ "$rc" == 0 && "$launches" == "claude-fable-5-2 high,claude-opus-5-6 high" ]] \
  || fail "Fable limit must move to Opus 5.6 high, got rc=$rc launches='$launches'"
run login-rejected --tier one-shot-fable
[[ "$rc" != 0 && "$launches" == "claude-fable-5-2 high" ]] \
  || fail "named Fable rejected login must stop, got rc=$rc launches='$launches'"

echo "PASS: one-shot dispatch runs Opus 5.6 high then Astra high; Fable only when named"
