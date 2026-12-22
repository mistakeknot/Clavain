#!/usr/bin/env bash
# Role-aware dispatch acceptance suite. Uses fake ic/codex binaries and never
# invokes a model service.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT
mkdir -p "$TMP_ROOT/bin" "$TMP_ROOT/work"
git init -q "$TMP_ROOT/work"

fail() {
  echo "FAIL: $1" >&2
  exit 1
}

contains() {
  local haystack="$1" needle="$2"
  [[ "$haystack" == *"$needle"* ]] || fail "expected output to contain '$needle'"
}

cat > "$TMP_ROOT/bin/ic" <<'FAKE_IC'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_IC_LOG"
if [[ "$*" == *"route capabilities"* ]]; then
  printf '%s\n' '{"capabilities":["dispatch_models", "producer_lab_exclusion","model_aliases","forbidden_model_enforcement","role_effort_minimums"],"schema_version":1}'
  exit 0
fi
if [[ "$*" == *"route dispatch"* ]]; then
  cat <<'JSON' | jq --arg args "$*" --arg policy "$FAKE_ROUTING_POLICY" --arg hash "$FAKE_POLICY_HASH" '.policy_source=$policy | .policy_hash=$hash | if env.FAKE_ROUTE_KIMI_FIRST == "1" then .profile_ref="unsupported-kimi" | .profile.backend="kimi" | .profile.model="kimi-code/k3" else . end | if ($args | contains("--producer-identity=")) then .producer_model="gpt-6.2-astra" | .validator_relationship="different-model" | .fallback_reason="producer_model_conflict" | .profile_ref=.fallback_chain[0].profile_ref | .profile=.fallback_chain[0].profile | .fallback_chain=[] else . end | if env.FAKE_ROUTE_CROSS_LAB_REORDER == "1" then .cross_lab_reorder={"from":["a","b"],"to":["b","a"]} else . end | if env.FAKE_ROUTE_REVIEW_SEAT == "1" then .requested_role="validation" | .profile_ref="validation-sol" | .profile.role="validation" | .profile.model="gpt-6.1-sol" | .producer_model=env.FAKE_ROUTE_PRODUCER | .validator_relationship="different-lab" else . end'
{
  "requested_role": "deep-execution",
  "profile_ref": "deep-astra",
  "profile": {
    "role": "deep-execution",
    "backend": "codex",
    "model": "gpt-6.2-astra",
    "reasoning_effort": "high",
    "service_tier": "standard",
    "minimum_codex_version": "0.153.1",
    "fallbacks": ["deep-sol"]
  },
  "fallback_chain": [
    {
      "profile_ref": "deep-sol",
      "profile": {
        "role": "deep-execution",
        "backend": "codex",
        "model": "gpt-6-sol",
        "reasoning_effort": "xhigh",
        "service_tier": "standard"
      }
    }
  ]
}
JSON
fi
if [[ "$*" == *"route record"* && "${FAKE_IC_RECORD_FAIL:-0}" == "1" ]]; then
  exit 1
fi
if [[ "$*" == *"route record"* ]]; then
  for arg in "$@"; do
    case "$arg" in --context=*) printf '%s\n' "${arg#--context=}" >> "$FAKE_IC_CONTEXT_LOG" ;; esac
  done
fi
FAKE_IC

cat > "$TMP_ROOT/bin/codex" <<'FAKE_CODEX'
#!/usr/bin/env bash
if [[ "${1:-}" == "--version" ]]; then
  echo "codex-cli ${FAKE_CODEX_VERSION:-0.153.2}"
  exit 0
fi
model=""
output=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  if [[ "${args[$i]}" == "-m" ]]; then
    model="${args[$((i+1))]:-}"
  elif [[ "${args[$i]}" == "-o" ]]; then
    output="${args[$((i+1))]:-}"
  fi
done
printf '%s\n' "$model" >> "$FAKE_CODEX_LOG"
pooled=0; for a in "$@"; do [[ "$a" != 'model_provider="bb-account-pool"' ]] || pooled=1; done
printf '%s:%s:%s\n' "$model" "$pooled" "${CODEX_POOL_AUTH_TOKEN:-}" >> "$FAKE_CODEX_LOG.pool"
if [[ "${FAKE_CODEX_MODE:-}" == quota* ]]; then
  printf '%s:%s\n' "$model" "${CLAVAIN_BB_POOL_RETRY:-0}" >> "$FAKE_CODEX_LOG.axes"
  if [[ "$model" == gpt-6.2-astra && ( "${FAKE_CODEX_MODE}" == quota_all || "${CLAVAIN_BB_POOL_RETRY:-0}" != 1 ) ]]; then
    echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
    exit 0
  fi
fi
case "${FAKE_CODEX_MODE:-success}" in
  readonly_startup*)
    if [[ "$model" == gpt-6.2-astra ]]; then
      echo 'WARNING: proceeding, even though we could not create PATH aliases: Read-only file system (os error 30)' >&2
      echo 'Error: failed to initialize in-process app-server client: Read-only file system (os error 30)' >&2
      case "$FAKE_CODEX_MODE" in
        readonly_startup_auth) echo 'HTTP 401 Unauthorized' >&2 ;;
        readonly_startup_policy)
          printf '%s\n' '{"type":"turn.failed","error":{"code":"policy_denied"}}'
          ;;
        readonly_startup_turn) printf '%s\n' '{"type":"thread.started","thread_id":"fixture"}' ;;
      esac
      exit 1
    fi
    ;;
  readonly_warning*)
    echo 'WARNING: proceeding, even though we could not create PATH aliases: Read-only file system (os error 30)' >&2
    if [[ "$FAKE_CODEX_MODE" == readonly_warning_failure ]]; then
      echo 'Error: failed to save output: Read-only file system (os error 30)' >&2
      exit 7
    fi
    ;;
  unsupported)
    if [[ "$model" == "gpt-6.2-astra" ]]; then
      echo '{"type":"error","status":400,"error":{"message":"The gpt-6.2-astra model is not supported when using Codex with a ChatGPT account."}}' >&2
      exit 1
    fi
    ;;
  contentfilter)
    if [[ "$model" == "gpt-6.2-astra" ]]; then
      echo '{"type":"error","error":{"message":"This request was flagged for potentially high-risk cyber activity. Apply for trusted access."}}' >&2
      exit 1
    fi
    ;;
  policy403)
    echo 'stream error: unexpected status 403 Forbidden: misalignment policy blocked request' >&2
    exit 1
    ;;
  policy_account)
    echo 'HTTP 403 Forbidden: misalignment policy blocked account access' >&2
    exit 1
    ;;
  policy_after_rate)
    echo 'HTTP 429 Too Many Requests' >&2
    echo 'HTTP 403 Forbidden: misalignment policy blocked request' >&2
    exit 1
    ;;
  policy_model)
    echo 'HTTP 403 Forbidden: policy denied; model unavailable' >&2
    exit 1
    ;;
  rate429)
    echo 'stream error: unexpected status 429 Too Many Requests: rate limited' >&2
    exit 1
    ;;
  evidence)
    echo '{"type":"turn.failed","request_id":"req-fixture","error":{"code":"unknown_failure","provider_reason":"seat_exhausted","provider_token":"tok-provider-fixture-secret"}}'
    echo 'Authorization: Bearer bearer-fixture-secret for dev@example.test in /home/private-user/repo' >&2
    exit 7
    ;;
esac
if [[ -n "${FAKE_CODEX_ROLLOUT_MODEL:-}" ]]; then
  # Like real codex: announce the thread on stdout and record the model that
  # ran in the session rollout (the --json stream itself carries no model).
  tid="${FAKE_CODEX_THREAD_ID:-11111111-2222-4333-8444-555555555555}"
  rdir="$CODEX_HOME/sessions/2026/09/30"; mkdir -p "$rdir"
  printf '{"type":"session_meta","payload":{"id":"%s"}}\n{"type":"turn_context","payload":{"model":"%s","effort":"high"}}\n{"type":"response_item","payload":{"type":"message","role":"assistant"}}\n' \
    "$tid" "$FAKE_CODEX_ROLLOUT_MODEL" > "$rdir/rollout-2026-09-30T00-00-00-$tid.jsonl"
  printf '{"type":"thread.started","thread_id":"%s"}\n' "$tid"
fi
if [[ -n "$output" ]]; then
  printf '%s\n' "${FAKE_CODEX_OUTPUT_BODY:-VERDICT: CLEAN}" > "$output"
fi
echo 'VERDICT: CLEAN'
FAKE_CODEX
chmod +x "$TMP_ROOT/bin/ic" "$TMP_ROOT/bin/codex"

export PATH="$TMP_ROOT/bin:$PATH"
export FAKE_ROUTING_POLICY="$ROOT/config/routing.yaml"
FAKE_POLICY_HASH="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$FAKE_ROUTING_POLICY")"
export FAKE_POLICY_HASH
export FAKE_IC_LOG="$TMP_ROOT/ic.log"
export FAKE_IC_CONTEXT_LOG="$TMP_ROOT/contexts.jsonl"
export FAKE_CODEX_LOG="$TMP_ROOT/codex.log"
export CLAVAIN_DISPATCH_RECEIPT_FILE="$TMP_ROOT/receipts.jsonl"
export CLAVAIN_CONTEXT_GATEWAY_MODE=off
export CLAVAIN_BB_DIRECT_POOL=0
# mk-c66x: execution roles (routine-execution|deep-execution|scout) probe a
# live `bb pool` headroom snapshot via pool-headroom.sh unless this is 0.
# That snapshot reflects this host's actual, currently-changing bb pool
# state, so it is not reproducible: on zklw it has been observed to emit
# malformed/incomplete JSON ("jq: error... Cannot iterate over null (null)")
# depending on live pool contents at the moment the test happens to run,
# which cascades into unrelated assertions failing nondeterministically.
# Disable the live probe so this test's dispatch calls are driven purely by
# the fixtures it controls, like CLAVAIN_BB_DIRECT_POOL above.
export CLAVAIN_POOL_HEADROOM=0

: > "$FAKE_CODEX_LOG"
startup_out="$(FAKE_CODEX_MODE=readonly_startup bash "$ROOT/scripts/dispatch.sh" --role deep-execution \
  -C "$TMP_ROOT/work" -o "$TMP_ROOT/startup.md" hi 2>&1)" \
  || { echo "$startup_out" >&2; fail "read-only Codex startup suppressed the declared fallback"; }
contains "$startup_out" 'codex_startup_readonly'
contains "$startup_out" 'Codex app-server initialization failed'
[[ "$(cat "$FAKE_CODEX_LOG")" == "$(printf 'gpt-6.2-astra\ngpt-6-sol')" ]] \
  || fail "read-only Codex startup did not make one launch per candidate"
jq -se '
  length == 2 and
  .[0].outcome == "failed" and .[0].exit_code == 1 and .[0].usage_status == "unavailable" and
  .[1].outcome == "completed" and .[1].fallback_reason == "codex_startup_readonly" and
  .[0].dispatch_id == .[1].dispatch_id and .[0].attempt_id != .[1].attempt_id
' "$CLAVAIN_DISPATCH_RECEIPT_FILE" >/dev/null || fail "startup failure and fallback receipts lost attribution"
jq -se 'any(.[]; .state == "failed" and .result.failure_class == "codex_startup_readonly")' \
  "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "missing startup routing audit class"

for mode_and_class in readonly_startup_policy:terminal_policy readonly_startup_auth:terminal_configuration \
  readonly_startup_turn:terminal_error readonly_warning_failure:terminal_error readonly_startup:terminal_accounting; do
  mode="${mode_and_class%:*}"
  expected_class="${mode_and_class#*:}"
  require_usage=0
  [[ "$expected_class" != terminal_accounting ]] || require_usage=1
  : > "$FAKE_CODEX_LOG"
  : > "$FAKE_IC_CONTEXT_LOG"
  if control_out="$(FAKE_CODEX_MODE="$mode" CLAVAIN_REQUIRE_USAGE="$require_usage" \
      CLAVAIN_REVIEW_EVENTS="$TMP_ROOT/strict-events.jsonl" bash "$ROOT/scripts/dispatch.sh" \
      --role deep-execution -C "$TMP_ROOT/work" hi 2>&1)"; then
    fail "$mode/$expected_class unexpectedly succeeded"
  fi
  [[ "$(cat "$FAKE_CODEX_LOG")" == gpt-6.2-astra ]] || fail "$mode/$expected_class retried or fell back"
  jq -se --arg c "$expected_class" 'any(.[]; .state == "failed" and .result.failure_class == $c)' \
    "$FAKE_IC_CONTEXT_LOG" >/dev/null || { echo "$control_out" >&2; fail "$mode lost $expected_class"; }
done

: > "$FAKE_CODEX_LOG"
warning_out="$(FAKE_CODEX_MODE=readonly_warning bash "$ROOT/scripts/dispatch.sh" --role deep-execution \
  -C "$TMP_ROOT/work" hi 2>&1)" || fail "PATH warning broke a successful run"
[[ "$(cat "$FAKE_CODEX_LOG")" == gpt-6.2-astra && "$warning_out" != *codex_startup_readonly* ]] \
  || fail "PATH warning misclassified a successful run"

dry_run="$(bash "$ROOT/scripts/dispatch.sh" --dry-run --role deep-execution -C "$TMP_ROOT/work" "hi" 2>&1)" \
  || fail "role dry-run failed"
contains "$dry_run" "-m gpt-6.2-astra"
contains "$dry_run" "model_reasoning_effort=high"
contains "$dry_run" "service_tier=default"

dry_zaka="$(bash "$ROOT/scripts/dispatch.sh" --dry-run --via zaka --role deep-execution -C "$TMP_ROOT/work" "hi" 2>&1)" \
  || fail "role zaka dry-run failed"
contains "$dry_zaka" "zaka spawn"
contains "$dry_zaka" "--agent-arg=-c"
contains "$dry_zaka" "--agent-arg=model_reasoning_effort=high"
contains "$dry_zaka" "--agent-arg=service_tier=default"

: > "$FAKE_CODEX_LOG"
unsupported_out="$(FAKE_CODEX_MODE=unsupported bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" 2>&1)" \
  || { echo "$unsupported_out" >&2; fail "account-access fallback failed"; }
attempts=()
while IFS= read -r attempt; do
  attempts+=("$attempt")
done < "$FAKE_CODEX_LOG"
[[ "${#attempts[@]}" == "2" ]] || fail "account-access fallback attempts=${#attempts[@]}, want 2"
[[ "${attempts[0]}" == "gpt-6.2-astra" && "${attempts[1]}" == "gpt-6-sol" ]] \
  || fail "account-access fallback order was: ${attempts[*]}"

: > "$FAKE_CODEX_LOG"
filter_out="$(FAKE_CODEX_MODE=contentfilter bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" 2>&1)" \
  || { echo "$filter_out" >&2; fail "content-filter refusal did not walk the declared fallback"; }
attempts=()
while IFS= read -r attempt; do
  attempts+=("$attempt")
done < "$FAKE_CODEX_LOG"
[[ "${#attempts[@]}" == "2" && "${attempts[0]}" == "gpt-6.2-astra" && "${attempts[1]}" == "gpt-6-sol" ]] \
  || fail "content-filter fallback order was: ${attempts[*]}"
contains "$filter_out" 'content_filter_refused'
contains "$(cat "$FAKE_IC_LOG")" '--fallback-reason=content_filter_refused'

: > "$FAKE_CODEX_LOG"
set +e
FAKE_CODEX_MODE=policy403 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
policy_rc=$?
set -e
[[ "$policy_rc" != "0" ]] || fail "policy 403 unexpectedly succeeded"
[[ "$(wc -l < "$FAKE_CODEX_LOG" | tr -d ' ')" == "1" ]] || fail "policy 403 triggered fallback"

for policy_mode in policy_account policy_after_rate policy_model; do
  : > "$FAKE_CODEX_LOG"
  set +e
  FAKE_CODEX_MODE="$policy_mode" bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
  policy_rc=$?
  set -e
  [[ "$policy_rc" != "0" ]] || fail "$policy_mode unexpectedly succeeded"
  [[ "$(wc -l < "$FAKE_CODEX_LOG" | tr -d ' ')" == "1" ]] || fail "$policy_mode triggered retry or fallback"
done

: > "$FAKE_CODEX_LOG"
set +e
FAKE_CODEX_MODE=rate429 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
rate_rc=$?
set -e
# An exhausted-retries 429 is capacity, not a reason to keep hammering the
# same model (mk ruling 2026-09-25, mk-nh6v): exactly one attempt on the
# first model, then the walk moves to its declared fallback — which also
# 429s here, so the role stays blocked rather than looping.
[[ "$rate_rc" != "0" ]] || fail "persistent 429 unexpectedly succeeded"
[[ "$(cat "$FAKE_CODEX_LOG")" == "$(printf 'gpt-6.2-astra\ngpt-6-sol')" ]] \
  || fail "429 did not make exactly one attempt per candidate then walk: $(cat "$FAKE_CODEX_LOG")"

: > "$FAKE_CODEX_LOG"
FAKE_CODEX_VERSION=0.150.0 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 \
  || fail "minimum-version fallback failed"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6-sol" ]] || fail "old Codex did not skip Astra: $(cat "$FAKE_CODEX_LOG")"

: > "$FAKE_CODEX_LOG"
# A resolver that answers with a seat in the producer's own lab launches nothing.
if FAKE_ROUTE_REVIEW_SEAT=1 FAKE_ROUTE_PRODUCER=gpt-6.2-astra bash "$ROOT/scripts/dispatch.sh" --role validation --producer-identity codex/gpt-6.2-astra -C "$TMP_ROOT/work" "hi" >"$TMP_ROOT/same-lab.out" 2>&1; then
  fail "a validator from the producer's lab was accepted"
fi
grep -q "review launch refused: .* come from the same lab" "$TMP_ROOT/same-lab.out" || fail "same-lab validator refused for the wrong reason: $(cat "$TMP_ROOT/same-lab.out")"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "same-lab validator launched: $(cat "$FAKE_CODEX_LOG")"
CODEX_HOME="$TMP_ROOT/review-codex-home" FAKE_CODEX_ROLLOUT_MODEL=gpt-6.1-sol FAKE_ROUTE_REVIEW_SEAT=1 FAKE_ROUTE_PRODUCER=claude-opus-5-6 bash "$ROOT/scripts/dispatch.sh" --role validation --producer-identity claude-opus-5-6 -C "$TMP_ROOT/work" "hi" >"$TMP_ROOT/other-lab.out" 2>&1 \
  || fail "a validator from another lab failed: $(cat "$TMP_ROOT/other-lab.out")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.1-sol" ]] \
  || fail "expected the validation seat, got: $(cat "$FAKE_CODEX_LOG")"

set +e
bash "$ROOT/scripts/dispatch.sh" --role validation -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
missing_producer_rc=$?
set -e
[[ "$missing_producer_rc" != "0" ]] || fail "validation role accepted no producer identity"

set +e
FAKE_IC_RECORD_FAIL=1 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
record_rc=$?
set -e
[[ "$record_rc" != "0" ]] || fail "role dispatch succeeded without a durable routing record"

contains "$(cat "$FAKE_IC_LOG")" "route record"
contains "$(cat "$FAKE_IC_LOG")" "--role=deep-execution"
contains "$(cat "$FAKE_IC_LOG")" "--profile=deep-sol"
contains "$(cat "$FAKE_IC_LOG")" "--producer-identity=codex/gpt-6.2-astra"
[[ -s "$FAKE_IC_CONTEXT_LOG" ]] || fail "missing immutable routing contexts"
jq -s -e 'all(.[]; .schema_version == 1 and (.dispatch_id | length > 0) and (.attempt_id | length > 0) and .resolved_profile.profile.model != null and .resolved_route.profile != null and .execution.service_tier == "standard")' "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "incomplete routing snapshot"
jq -s -e 'any(.[]; .state == "started") and any(.[]; .state == "completed") and any(.[]; .state == "failed" and .result.failure_class == "terminal_policy")' "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "missing dispatch lifecycle evidence"

# mk-28gt: the receipt records the model codex actually ran (from its session
# rollout), not just the requested one; a mismatch or missing evidence is
# visible rather than silently equal to the request.
export CODEX_HOME="$TMP_ROOT/codex-home"
: > "$FAKE_IC_CONTEXT_LOG"
bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 || fail "baseline dispatch failed"
jq -s -e 'any(.[]; .state == "completed" and .execution.observed_source == "unavailable" and .execution.observed_model == "unknown" and .execution.observed_model_matches_requested == null and (.execution.observed_reason | length > 0))' "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "run without codex session evidence must say observed model is unknown"
requested_model="$(jq -s -r 'map(select(.state == "completed"))[-1].execution.model' "$FAKE_IC_CONTEXT_LOG")"
[[ -n "$requested_model" && "$requested_model" != null ]] || fail "no requested model in receipt"
: > "$FAKE_IC_CONTEXT_LOG"
FAKE_CODEX_ROLLOUT_MODEL="$requested_model" bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 || fail "observed-model dispatch failed"
jq -s -e --arg m "$requested_model" 'any(.[]; .state == "completed" and .execution.model == $m and .execution.observed_model == $m and .execution.observed_effort == "high" and .execution.observed_source == "codex-session-rollout" and .execution.observed_model_matches_requested == true and .execution.observed_thread_id == "11111111-2222-4333-8444-555555555555")' "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "completed receipt lacks the observed codex model"
jq -s -e 'all(.[]; .state != "started" or (.execution | has("observed_model") | not))' "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "a started receipt must not claim an observed model"
: > "$FAKE_IC_CONTEXT_LOG"
FAKE_CODEX_ROLLOUT_MODEL=other-model FAKE_CODEX_THREAD_ID=99999999-2222-4333-8444-555555555555 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 || fail "mismatch dispatch failed"
jq -s -e --arg m "$requested_model" 'any(.[]; .state == "completed" and .execution.model == $m and .execution.observed_model == "other-model" and .execution.observed_model_matches_requested == false)' "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "receipt did not expose a requested/observed model mismatch"
unset CODEX_HOME

# Receipt attribution resolves a validated bead from flag, environment, or the
# interstat session map, and records the executed fallback independently from
# the route's primary profile.
unset CLAVAIN_BEAD_ID
: > "$FAKE_IC_LOG"
: > "$FAKE_IC_CONTEXT_LOG"
FAKE_CODEX_OUTPUT_BODY='1. **P1 — receipt finding**' \
  bash "$ROOT/scripts/dispatch.sh" --role deep-execution --bead flag-bead.1 \
    -C "$TMP_ROOT/work" -o "$TMP_ROOT/flag-output.md" "hi" >/dev/null 2>&1 \
  || fail "flag bead dispatch failed"
flag_receipt="$(jq -sc '[.[] | select(.state == "completed")] | last' "$FAKE_IC_CONTEXT_LOG")"
jq -e '.bead_id == "flag-bead.1" and .bead_source == "flag" and
  .primary_profile_ref == "deep-astra" and .executed_profile_ref == "deep-astra" and
  .result.findings == {"source":"body","P0":0,"P1":1,"P2":0,"P3":0,"total":1}' \
  <<< "$flag_receipt" >/dev/null || fail "flag bead receipt attribution incomplete"
jq -s -e 'all(.[] | select(.state == "started"); .result.findings == null)' \
  "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "non-terminal receipt recorded findings"
contains "$(cat "$FAKE_IC_LOG")" '--bead=flag-bead.1'

: > "$FAKE_IC_CONTEXT_LOG"
CLAVAIN_BEAD_ID=env-bead:2 bash "$ROOT/scripts/dispatch.sh" --role deep-execution \
  -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 || fail "environment bead dispatch failed"
jq -s -e 'any(.[]; .state == "completed" and .bead_id == "env-bead:2" and .bead_source == "env")' \
  "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "environment bead source not recorded"

mkdir -p "$TMP_ROOT/interstat"
printf '  session-bead_3  \nignored-second-line\n' > "$TMP_ROOT/interstat/interstat-bead-receipt-session"
: > "$FAKE_IC_CONTEXT_LOG"
CLAVAIN_INTERSTAT_BEAD_DIR="$TMP_ROOT/interstat" DISPATCH_SESSION_ID=receipt-session \
  bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 \
  || fail "interstat bead dispatch failed"
jq -s -e 'any(.[]; .state == "completed" and .bead_id == "session-bead_3" and .bead_source == "interstat-session")' \
  "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "interstat bead source not recorded"

: > "$FAKE_IC_CONTEXT_LOG"
if CLAVAIN_BEAD_ID=env-fallback bash "$ROOT/scripts/dispatch.sh" --role deep-execution \
  --bead 'invalid bead' -C "$TMP_ROOT/work" "hi" >"$TMP_ROOT/invalid-bead.log" 2>&1; then
  fail "invalid explicit bead silently fell through to environment"
fi
contains "$(cat "$TMP_ROOT/invalid-bead.log")" 'invalid --bead'
[[ ! -s "$FAKE_IC_CONTEXT_LOG" ]] || fail "invalid explicit bead recorded a different bead"

: > "$FAKE_IC_CONTEXT_LOG"
FAKE_ROUTE_KIMI_FIRST=1 bash "$ROOT/scripts/dispatch.sh" --role deep-execution \
  -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 || fail "fallback receipt dispatch failed"
jq -s -e 'any(.[]; .state == "completed" and .primary_profile_ref == "unsupported-kimi" and
  .profile_ref == "unsupported-kimi" and .executed_profile_ref == "deep-sol")' \
  "$FAKE_IC_CONTEXT_LOG" >/dev/null || fail "fallback receipt did not distinguish primary and executed profiles"

rm -rf "$TMP_ROOT/work/.clavain/intercept"
set +e
FAKE_CODEX_MODE=evidence bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
evidence_rc=$?
set -e
[[ "$evidence_rc" != "0" ]] || fail "evidence fixture unexpectedly succeeded"
mapfile -t evidence_files < <(find "$TMP_ROOT/work/.clavain/intercept" -maxdepth 1 -type f -name '*.json')
[[ "${#evidence_files[@]}" == "1" ]] || fail "expected one intercept artifact"
evidence_file="${evidence_files[0]}"
if rg -q 'bearer-fixture-secret|tok-provider-fixture-secret|dev@example.test|/home/private-user' "$evidence_file"; then
  fail "intercept artifact leaked redacted fixture data"
fi
evidence_ref="$(jq -sc '[.[] | select(.state == "failed" and .result.intercept_evidence != null)] | last.result.intercept_evidence' "$FAKE_IC_CONTEXT_LOG")"
[[ "$(jq -r '.path' <<< "$evidence_ref")" == ".clavain/intercept/$(basename "$evidence_file")" ]] || fail "receipt did not link intercept path"
[[ "$(jq -r '.sha256' <<< "$evidence_ref")" == "$(sha256sum "$evidence_file" | awk '{print $1}')" ]] || fail "receipt did not link intercept hash"
[[ -z "$(git -C "$TMP_ROOT/work" status --porcelain -- .clavain/intercept)" ]] || fail "intercept evidence is visible to target repository status"

rm -rf "$TMP_ROOT/work/.clavain/intercept"
mkdir -p "$TMP_ROOT/work/.clavain"
printf '%s\n' 'not a directory' > "$TMP_ROOT/work/.clavain/intercept"
set +e
FAKE_CODEX_MODE=policy403 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1
evidence_write_rc=$?
set -e
[[ "$evidence_write_rc" != "0" ]] || fail "blocked evidence write unexpectedly succeeded"
evidence_write_result="$(jq -sc '[.[] | select(.state == "failed" and .result.intercept_evidence_error != null)] | last.result' "$FAKE_IC_CONTEXT_LOG")"
[[ "$(jq -r '.failure_class' <<< "$evidence_write_result")" == "terminal_policy" ]] || fail "evidence failure replaced provider class"
[[ "$(jq -r '.intercept_evidence_error' <<< "$evidence_write_result")" == "terminal_recording" ]] || fail "receipt omitted evidence write failure"
rm -f "$TMP_ROOT/work/.clavain/intercept"

: > "$FAKE_CODEX_LOG"
FAKE_IC_RECORD_FAIL=1 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 && fail "dispatch accepted failed preflight audit"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "model executed before durable start record"

: > "$FAKE_CODEX_LOG"
unsupported_adapter_out="$(FAKE_ROUTE_KIMI_FIRST=1 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" 2>&1)" \
  || fail "unsupported adapter stopped a declared eligible fallback"
contains "$unsupported_adapter_out" 'unsupported_adapter'
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6-sol" ]] || fail "unsupported Kimi effort did not reach declared Sol fallback"
contains "$(cat "$FAKE_IC_LOG")" '--fallback-reason=unsupported_adapter'

# A route resolution that reordered candidates across labs is recorded verbatim
# on the routing decision; a route with no reorder never gets the flag.
: > "$FAKE_IC_LOG"
FAKE_ROUTE_CROSS_LAB_REORDER=1 bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 \
  || fail "cross-lab-reorder dispatch failed"
contains "$(cat "$FAKE_IC_LOG")" '--cross-lab-reorder={"from":["a","b"],"to":["b","a"]}'

: > "$FAKE_IC_LOG"
bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" "hi" >/dev/null 2>&1 \
  || fail "no-reorder dispatch failed"
if grep -q -- '--cross-lab-reorder=' "$FAKE_IC_LOG"; then
  fail "route record passed --cross-lab-reorder without a reorder"
fi

echo "PASS: role-aware dispatch profiles and fallback policy"

# Account capacity retry precedes changing the model; a candidate/axis is visited once.
cat > "$TMP_ROOT/pool-server.py" <<'POOL_SERVER'
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import sys

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith('/api/v1/plugins/account-pool/http/availability?threadId='):
            self.send_error(404)
            return
        if not self.headers.get('x-bb-account-pool-token'):
            self.send_error(401)
            return
        body = json.dumps({'threadId': 'fixture-thread', 'availability': {'claude': True, 'codex': True}}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass

server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
Path(sys.argv[1]).write_text(str(server.server_port))
server.serve_forever()
POOL_SERVER
python3 "$TMP_ROOT/pool-server.py" "$TMP_ROOT/pool-port" &
pool_server_pid=$!
trap 'kill "$pool_server_pid" 2>/dev/null || true; rm -rf "$TMP_ROOT"' EXIT
for _ in $(seq 1 50); do
  [[ -s "$TMP_ROOT/pool-port" ]] && break
  sleep 0.1
done
[[ -s "$TMP_ROOT/pool-port" ]] || fail "pool fixture did not start"
cat > "$TMP_ROOT/bin/bb" <<'BB'
#!/bin/sh
printf '%s\n' '{"thread":{"id":"fixture-thread","environment":{"hostId":"host_pda34naxgq"}}}'
BB
chmod +x "$TMP_ROOT/bin/bb"
export BB_CLI="$TMP_ROOT/bin/bb" BB_THREAD_ID=fixture-thread BB_SERVER_URL="http://127.0.0.1:$(cat "$TMP_ROOT/pool-port")"
export CODEX_POOL_AUTH_TOKEN=fixture-only CODEX_OPENAI_BASE_URL="$BB_SERVER_URL/api/v1/plugins/account-pool/http/v1" CLAVAIN_BB_DIRECT_POOL=1
for mode in quota_once quota_all; do
  : > "$FAKE_CODEX_LOG.axes"
  FAKE_CODEX_MODE="$mode" bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" fixture >/dev/null 2>&1 || fail "$mode failed"
  expected=$'gpt-6.2-astra:0\ngpt-6.2-astra:1'
  [[ "$mode" != quota_all ]] || expected+=$'\ngpt-6-sol:0'
  [[ "$(cat "$FAKE_CODEX_LOG.axes")" == "$expected" ]] || fail "wrong account/model fallback order"
done
echo 'PASS: quota account retry precedes model fallback'

# From a Claude Code BB thread there is no native Codex token: every Codex attempt,
# the quota pool retry included, borrows the machine bearer from the Anthropic pool route.
unset CODEX_POOL_AUTH_TOKEN CODEX_OPENAI_BASE_URL
export ANTHROPIC_AUTH_TOKEN=machine-fixture ANTHROPIC_BASE_URL="$BB_SERVER_URL/api/v1/plugins/account-pool/http"
: > "$FAKE_CODEX_LOG.axes"; : > "$FAKE_CODEX_LOG.pool"
FAKE_CODEX_MODE=quota_all bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" fixture >/dev/null 2>&1 || fail "claude-thread quota_all failed"
[[ "$(cat "$FAKE_CODEX_LOG.axes")" == $'gpt-6.2-astra:0\ngpt-6.2-astra:1\ngpt-6-sol:0' ]] || fail "claude-thread pool retry did not fire"
[[ "$(cat "$FAKE_CODEX_LOG.pool")" == $'gpt-6.2-astra:1:machine-fixture\ngpt-6.2-astra:1:machine-fixture\ngpt-6-sol:1:machine-fixture' ]] || fail "claude-thread codex attempts were not pooled"
: > "$FAKE_CODEX_LOG.axes"; : > "$FAKE_CODEX_LOG.pool"
CLAVAIN_BB_DIRECT_POOL=0 FAKE_CODEX_MODE=quota_all bash "$ROOT/scripts/dispatch.sh" --role deep-execution -C "$TMP_ROOT/work" fixture >/dev/null 2>&1 || fail "kill-switch dispatch did not reach its Sol fallback"
[[ "$(cat "$FAKE_CODEX_LOG.axes")" == $'gpt-6.2-astra:0\ngpt-6-sol:0' ]] || fail "kill switch still ran the pool retry"
[[ "$(cat "$FAKE_CODEX_LOG.pool")" == $'gpt-6.2-astra:0:\ngpt-6-sol:0:' ]] || fail "kill switch still pooled or borrowed"
unset ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL
echo 'PASS: Claude-thread Codex seats borrow the pool token; kill switch holds'
