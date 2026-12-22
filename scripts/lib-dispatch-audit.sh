#!/usr/bin/env bash
# Immutable role resolution and per-attempt lifecycle evidence. No prompts or
# credentials are recorded. A missing audit store prevents model execution.

_dispatch_audit_id() {
  if command -v uuidgen >/dev/null 2>&1; then uuidgen; else printf '%s-%s-%s-%s\n' "$(date +%s)" "$$" "$RANDOM" "$RANDOM"; fi
}

# Snapshot near the launch boundary, before the provider can change the
# checkout. Lookup failure leaves the initial null identifiers in place.
_dispatch_capture_attribution() {
  [[ -n "$ROLE" && "$ROLE_RESOLVED" == true && "$DRY_RUN" != true ]] || return 0
  local attribution
  if attribution="$(python3 -I "$DISPATCH_SCRIPT_DIR/dispatch_attribution.py" \
      "${WORKDIR:-.}" "$RR_REPO" "$RR_PR" 2>/dev/null)"; then
    DISPATCH_ATTRIBUTION_JSON="$attribution"
  fi
}

_classify_dispatch_failure() {
  local stderr_file="$1" exit_code="${2:-1}"
  [[ "$exit_code" == 0 ]] && { echo success; return 0; }
  if [[ -f "$stderr_file" ]]; then
    # A final denial dominates earlier transport/account failures in this attempt.
    # mk-zz4m: rate_limited walks the fallback chain (dispatch.sh, since
    # db2b24e), so this match must be status-code-anchored, not bare prose —
    # the old `\b429\b|too many requests|rate.?limit` mapped 'HTTP 401
    # Unauthorized (x-ratelimit-remaining: 0)' (the header name contains
    # "ratelimit"), 'File "runner.py", line 429, in main' (a traceback line
    # number), and 'invalid_api_key; see rate-limit docs' (a doc reference) to
    # rate_limited, silently switching the reviewing model on an auth failure.
    # A real 429 is anchored to "Too Many Requests" or a status/code/http
    # marker; a real rate-limit signal is the provider's own error code
    # (Claude's `rate_limit_error`) or the adjectival/verb phrase
    # ("rate[- ]limited", "rate limit exceeded") — never a bare "rate-limit"
    # noun mention or an "x-ratelimit-*" header name.
    #
    # P2 follow-up (review findings 3+4): the 401/unauthorized check now runs
    # BEFORE the 429/rate-limit check (a real observed 401 message like
    # 'Error code: 401 - unauthenticated clients are rate limited' or '401
    # Unauthorized: invalid x-api-key (see rate limit exceeded FAQ)' also
    # contains rate-limit-shaped prose; checking 401 first means that prose
    # is never reached). The 429 patterns below are widened to real observed
    # shapes — 'HTTP/2 429', 'HTTP/1.1 429' (an explicit HTTP-version form,
    # since the old `[^0-9]{0,15}` gap broke on the version's own digits),
    # 'Error 429:', 'upstream responded 429', OpenAI's
    # `"code":"rate_limit_exceeded"` / bare 'rate_limit_exceeded', 'Rate
    # limit reached for', Moonshot's 'rate_limit_reached_error', and
    # 'ratelimited' with no separator — while a traceback's 'line 429' (even
    # when the file is literally named status.py/http.py/code.py) still must
    # NEVER match.
    #
    # Round-2 re-check follow-up (P2 finding 2, P3 finding 3): the previous
    # anchor (`[[:space:]]*[:=][[:space:]]*`) required a literal `:` or `=`
    # directly against the keyword, which broke real forms with a plain
    # space ('status 429'), an underscore-joined key ('status_code=429'), or
    # a quoted JSON field ('"status":429'). The anchor is now "no letters or
    # digits between the keyword and the number" — `[^0-9a-z]{0,15}` — which
    # still refuses to bridge a filename's own letters (status.py, http.py,
    # code.py), so the traceback false positive stays excluded, while
    # 'status_code=429', '"status":429', and '{"status": 429, ...}' all
    # match again. A dedicated 'http/<version> 429|401' alternative covers
    # the HTTP-status-line form, since the version's own digits ('1.1')
    # would otherwise break the letter/digit-free gap.
    #
    # The bare `\b401\b` used to match ANY mention of the number, including
    # one that has nothing to do with auth (e.g. a token-count "Requested
    # 401." in a real rate-limit message) — turning a capacity failure into
    # a false auth classification and suppressing the fallback walk. 401 is
    # now anchored the same way as 429: a status/code/http marker next to
    # the number, or '401' directly followed by an "unauthor..." word, are
    # required for the bare number to count; "Unauthorized", "unauthenticated",
    # "invalid_api_key" and "invalid ... x-api-key" still match standalone,
    # with no number required, since those words are unambiguous auth
    # signals on their own.
    #
    # Round-3 re-check follow-up (P3-2, P3-3):
    # - The 403 anchor used to be a bare `\b403\b`, which caught a real
    #   rate-limit message's own incidental "Requested 403." the same way
    #   the old bare `\b401\b` once did — fixed the same way: 403 is now
    #   anchored to a status/code/http marker or a "forbidden" word next to
    #   it, and "forbidden" stands on its own as an unambiguous signal (like
    #   "unauthorized" does for 401), so `403 Forbidden` still classifies.
    # - The 429 (status|code|http) anchor's leading `\b` blocked the group
    #   from matching inside a camelCase or SCREAMING_CASE key
    #   (`statusCode`, `httpStatus`, `HTTP_STATUS`) because there is no word
    #   boundary between "status" and "Code", or between "_" and "STATUS"
    #   (underscore counts as a word character). Dropping the leading `\b`
    #   lets grep's case-insensitive match land mid-word instead; the
    #   trailing `[^0-9a-z]{0,15}` gap still refuses to bridge a traceback's
    #   own lowercase filename letters (status.py, http.py, code.py), so
    #   that false positive stays excluded.
    if grep -qiE 'http/[0-9.]+[[:space:]]+403\b|\b(status_code|status|code|http)[^0-9a-z]{0,15}403\b|\b403[^0-9a-z]{0,15}forbidden|forbidden|misalignment|policy[^[:alnum:]]+(block|den)' "$stderr_file"; then echo terminal_policy
    elif grep -qiE 'http/[0-9.]+[[:space:]]+401\b|\b(status_code|status|code|http)[^0-9a-z]{0,15}401\b|\b401[^0-9a-z]{0,15}unauthor|unauthorized|unauthenticated|invalid_api_key|invalid[^0-9a-z]{1,10}x-api-key|authentication[^[:alnum:]]+fail' "$stderr_file"; then echo terminal_configuration
    # A provider content filter refused this prompt on this seat: walk the declared
    # fallback with the prompt unchanged (its own class, never account access). An
    # explicit policy or authentication denial in the same output stays terminal.
    elif grep -qiE 'flagged for potentially high[- ]risk cyber activity' "$stderr_file"; then echo content_filter_refused
    elif grep -qiE '429[[:space:]]+too many requests|too many requests[^0-9]{0,20}429|http/[0-9.]+[[:space:]]+429\b|(status_code|status|code|http)[^0-9a-z]{0,15}429\b|\berror[[:space:]]+429:|upstream responded[[:space:]]+429|rate_limit_exceeded|rate_limit_reached_error|rate limit reached for|rate_limit_error|rate[-_ ]?limited\b|rate[-_ ]limit[[:space:]]+exceeded' "$stderr_file"; then echo rate_limited
    elif grep -qiE 'not supported when using Codex with a ChatGPT account|not available (to|for) (this|your) account|account[^[:alnum:]]+access' "$stderr_file"; then echo account_access_absent
    elif grep -qiE 'model_not_found|model[^[:alnum:]]+(not found|does not exist|unavailable)|unknown model' "$stderr_file"; then echo model_unavailable
    elif grep -qiE '\b4[0-9]{2}\b|bad request|unauthorized|forbidden' "$stderr_file"; then echo terminal_configuration
    else echo terminal_error
    fi
  else echo terminal_error
  fi
}

_prepare_role_audit() {
  DISPATCH_ID="${DISPATCH_ID:-$(_dispatch_audit_id)}"
  if [[ -z "${ATTEMPT_ID:-}" ]]; then
    ATTEMPT_ID="$(_dispatch_audit_id)"
    CHECKOUT_BEFORE="$(git -C "${WORKDIR:-.}" rev-parse HEAD 2>/dev/null || true)"
  fi
  if [[ -n "${CLAVAIN_TASK_ENROLLMENT_ID:-}" && "${DISPATCH_OBSERVATION_ATTEMPT_ID:-}" != "$ATTEMPT_ID" ]]; then
    local helper_dir
    helper_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || return 1
    DISPATCH_EXECUTION_OBSERVATION="$(python3 "$helper_dir/task-delivery.py" \
      --db "${CLAVAIN_TASK_INTERCORE_DB:-}" observe-execution --engine "$ENGINE" \
      --workdir "${WORKDIR:-.}" --profile-json "${RESOLVED_PROFILE_JSON:-null}")" || return 1
    DISPATCH_OBSERVATION_ATTEMPT_ID="$ATTEMPT_ID"
  fi
}

# Served model of a direct Claude run, from the event stream dispatch retained:
# the usage meter's raw copy on a metered run, else PROVIDER_EVENTS. Prints one
# complete decision object. Missing, cut-off or malformed evidence comes back as
# "unknown" with a reason, never as a partial answer.
_dispatch_claude_observed_model() {
  local helper="${DISPATCH_SCRIPT_DIR:-}"
  [[ -n "$helper" ]] || helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  local -a source=("${PROVIDER_EVENTS:-/dev/null}") bound=()
  [[ "${CLAVAIN_REQUIRE_USAGE:-0}" != 1 ]] || source=(--ledger "${CLAVAIN_REVIEW_EVENTS:-/dev/null}" --dispatch-id "${DISPATCH_ID:-}")
  command -v timeout >/dev/null 2>&1 && bound=(timeout "${OBSERVED_MODEL_TIMEOUT:-30}")
  local raw
  raw="$("${bound[@]}" python3 -B "$helper/claude-observed-model.py" "${source[@]}" --requested-model "${MODEL:-}" \
    --policy "${CLAVAIN_ROUTING_POLICY:-$helper/../config/routing.yaml}" 2>/dev/null | head -c 8192 || true)"
  jq -ces '
    def text: type == "string" and test("\\S");
    select(length == 1) | .[0]
    | select(type == "object" and (.observed_model | text) and (.observed_effort | text)
        and (.model_mismatch | type == "boolean")
        and has("provider_fallback") and has("observed_model_matches_requested")
        and (.provider_fallback == null
          or (.provider_fallback | type == "object" and (.requested | text) and (.served | text)))
        and (.observed_model == "unknown" or (.observed_model_matches_requested | type == "boolean" or . == null)))
    ' <<< "$raw" 2>/dev/null && return 0
  printf '%s\n' '{"observed_model":"unknown","observed_effort":"unknown","observed_source":"unavailable","observed_reason":"served-model evidence could not be read","observed_model_matches_requested":null,"mixed_models":null,"provider_fallback":null,"model_mismatch":false,"evidence_incomplete":true}'
}

# Shared by routing audits and the per-run JSONL attribution receipt.
_dispatch_observed_model() {
  local state="$1" bb_receipt="${2:-null}"
  local findings_helper="${DISPATCH_SCRIPT_DIR:-}"
  # The requested model is not evidence of the model that ran. On a finished
  # codex run record the observed one: from the bb seat receipt on the bb path,
  # else from the session rollout named by the captured thread.started event.
  # The finalizer keeps the evidence it judged; every receipt records that copy.
  if [[ -n "${DISPATCH_OBSERVED_JSON:-}" && ( "$state" == completed || "$state" == failed ) ]]; then
    printf '%s\n' "$DISPATCH_OBSERVED_JSON"; return 0
  fi
  local observed=null
  if [[ ( "$ENGINE" == codex || ( "$ENGINE" == claude && "${VIA:-}" == bb ) ) && ( "$state" == completed || "$state" == failed ) && "${DISPATCH_RESULT_READY:-false}" == true && "${VIA:-exec}" != zaka ]]; then
    if [[ "${VIA:-}" == bb ]]; then
      # The installed BB emits no turn event attesting the model (bb-seat.py
      # leaves actual_model "unknown"), so this is "unknown" until BB does. The
      # exception is a fallback event, which names the model that took over.
      observed="$(jq -c --arg req "$MODEL" --arg attempt "$ATTEMPT_ID" '
        if type == "object" and .attempt_id == $attempt and (.model_fallback | type) == "object"
            and (.model_fallback.listed | type) == "boolean" then .model_fallback
          | {observed_model:.served,observed_effort:"unknown",observed_source:"bb-model-fallback-event",
             observed_model_matches_requested:false,mixed_models:null,
             provider_fallback:(if .listed then {requested:$req,served:.served} else null end),
             model_mismatch:(.listed | not)}
        elif type == "object" and .attempt_id == $attempt and (.actual_model // "unknown") != "unknown" then
          {observed_model:.actual_model,observed_effort:(.actual_effort // "unknown"),
           observed_source:"bb-seat-receipt",observed_model_matches_requested:(.actual_model == $req)}
        else {observed_model:"unknown",observed_effort:"unknown",observed_source:"unavailable",
              observed_reason:(if type == "object" and .attempt_id == $attempt then
                (if .model_fallback != null then "bb reported a model fallback without naming both models"
                 else "bb seat receipt does not attest the model that ran" end) else "no bb seat receipt for this attempt" end),
              observed_model_matches_requested:null} end' <<< "$bb_receipt" 2>/dev/null || true)"
    else
      [[ -n "$findings_helper" ]] || findings_helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
      # Bounded: evidence gathering may never stall or fail a finished dispatch.
      local -a bound=(); command -v timeout >/dev/null 2>&1 && bound=(timeout "${OBSERVED_MODEL_TIMEOUT:-30}")
      observed="$("${bound[@]}" python3 "$findings_helper/codex-observed-model.py" "${PROVIDER_EVENTS:-/dev/null}" --requested-model "$MODEL" 2>/dev/null | head -c 8192 || true)"
    fi
    jq -e 'type == "object"' <<< "${observed:-}" >/dev/null 2>&1 || \
      observed='{"observed_model":"unknown","observed_source":"unavailable","observed_reason":"observed-model capture failed","observed_model_matches_requested":null}'
  fi
  if [[ "$ENGINE" == claude && ( "$state" == completed || "$state" == failed ) && "${DISPATCH_RESULT_READY:-false}" == true && "${VIA:-exec}" == exec ]]; then
    observed="$(_dispatch_claude_observed_model)"
  fi
  if [[ "$observed" == null ]]; then
    observed='{"observed_model":"unknown","observed_source":"unavailable","observed_reason":"no request-bound model evidence for this transport or state","observed_model_matches_requested":null}'
  fi
  printf '%s\n' "$observed"
}

_role_audit_context() {
  local state="$1" exit_code="$2" failure_class="$3" version="" verdict="" head_after="" bb_receipt=null findings=null
  local findings_helper="${DISPATCH_SCRIPT_DIR:-}"
  if [[ "${VIA:-}" == bb && "${DISPATCH_RESULT_READY:-false}" == true && -f "${OUTPUT}.receipt.json" ]]; then
    bb_receipt="$(jq -c --arg attempt "$ATTEMPT_ID" 'select(.attempt_id == $attempt)' "${OUTPUT}.receipt.json" 2>/dev/null || true)"
    bb_receipt="${bb_receipt:-null}"
  fi
  [[ "$ENGINE" != codex ]] || version="$(codex --version 2>/dev/null || true)"
  # P3: `_dispatch_ic_version` used to be recorded only inside an already-
  # marked capacity_substitute — exactly the unmarked same-lab reviews its
  # own stated purpose (auditing whether an old `ic` explains a missed mark)
  # needs to check. Record it on every review-role receipt now, marked or not.
  local ic_version=""
  case "${ROLE:-}" in
    plan-review|validation|cross-lab-review)
      if command -v _dispatch_ic_version >/dev/null 2>&1; then
        _dispatch_ic_version ic_version 2>/dev/null || true
      fi
      ;;
  esac
  # A reused output path may still contain a previous attempt's sidecar.
  # Pending states have no verdict; App Server verdicts come from collection.
  if [[ "$state" == completed || "$state" == failed ]] && [[ "${DISPATCH_RESULT_READY:-false}" == true && "${VIA:-exec}" != zaka && -n "${OUTPUT:-}" && -f "${OUTPUT}.verdict" ]]; then
    verdict="$(head -c 4096 "${OUTPUT}.verdict")"
  fi
  if [[ -z "${CODEX_CAPTURE_FAILURE:-}" && ( "$state" == completed || "$state" == failed ) ]] &&
    [[ "${DISPATCH_RESULT_READY:-false}" == true && "${VIA:-exec}" != zaka && -n "${OUTPUT:-}" && -r "$OUTPUT" && -s "$OUTPUT" ]]; then
    [[ -n "$findings_helper" ]] || findings_helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    findings="$(python3 "$findings_helper/receipt-findings.py" "$OUTPUT" 2>/dev/null)" || findings=null
    jq -e 'type == "object"' <<< "$findings" >/dev/null 2>&1 || findings=null
  fi
  local observed=null
  if [[ ( "$ENGINE" == codex || "$ENGINE" == claude ) && ( "$state" == completed || "$state" == failed ) && "${DISPATCH_RESULT_READY:-false}" == true && "${VIA:-exec}" != zaka ]]; then
    observed="$(_dispatch_observed_model "$state" "$bb_receipt")"
  fi
  head_after="$(git -C "${WORKDIR:-.}" rev-parse HEAD 2>/dev/null || true)"
  # A verified review packet binds this attempt to exact evidence bytes, not
  # just a role/profile. Set only when dispatch.sh's own verification (never
  # this function) already checked the packet's hashes; no packet content is
  # copied here, only identifiers and hashes already in its manifest.
  local review_packet=null
  if [[ -n "${REVIEW_PACKET_JSON:-}" ]]; then
    review_packet="$(jq -cn --argjson m "$REVIEW_PACKET_JSON" --arg path "${REVIEW_PACKET:-}" \
      '{packet_id:$m.packet_id,sha256:$m.packet_sha256,path:$path,kind:$m.inputs.kind,
        previous_packet_id:$m.previous_packet_id,producer_receipt_sha256:$m.producer_receipt_sha256}')" \
      || review_packet=null
  fi
  jq -cn --argjson route "${RESOLVED_ROUTE_JSON:-null}" --argjson profile "${RESOLVED_PROFILE_JSON:-null}" \
    --argjson review_packet "$review_packet" \
    --argjson pool_receipt "${POOL_RECEIPT_JSON:-null}" \
    --arg dispatch_id "$DISPATCH_ID" --arg attempt_id "$ATTEMPT_ID" --arg state "$state" \
    --arg retry_id "${CLAVAIN_RETRY_ID:-}" --arg account "unknown" \
    --arg backend "$ENGINE" --arg model "$MODEL" --arg effort "$REASONING_EFFORT" \
    --arg service "$SERVICE_TIER" --arg version "$version" --arg sandbox "$SANDBOX" \
    --arg transport "${DISPATCH_TRANSPORT:-${VIA:-exec}}" --arg parent "$DISPATCH_SESSION_ID" \
    --arg run "${CLAVAIN_RUN_ID:-}" --arg bead "${CLAVAIN_BEAD_ID:-}" --arg bead_source "${CLAVAIN_BEAD_SOURCE:-none}" \
    --arg executed_profile_ref "${RESOLVED_PROFILE_REF:-}" \
    --arg session "${ZAKA_SESSION:-}" --arg events "${PROVIDER_EVENTS:-${ZAKA_EVENT_LOG:-}}" \
    --arg before "$CHECKOUT_BEFORE" --arg after "$head_after" \
    --arg output "$OUTPUT" --arg verdict "$verdict" --arg failure "$failure_class" \
    --arg ic_version "$ic_version" \
    --arg enrollment "${CLAVAIN_TASK_ENROLLMENT_ID:-}" --arg manifest "${CLAVAIN_TASK_MANIFEST_SHA256:-}" \
    --arg cohort "${CLAVAIN_TASK_COHORT_ID:-}" \
    --argjson exit_code "$exit_code" --argjson observation "${DISPATCH_EXECUTION_OBSERVATION:-null}" \
    --argjson observed_model "$observed" \
    --argjson intercept "${DISPATCH_INTERCEPT_EVIDENCE:-null}" \
    --arg intercept_error "${DISPATCH_INTERCEPT_EVIDENCE_ERROR:-}" \
    --argjson bb_receipt "$bb_receipt" \
    --argjson capacity_substitute "${CAPACITY_SUBSTITUTE_JSON:-null}" \
    --argjson recheck_items "${RECHECK_ITEMS:-null}" \
    --argjson recheck_source "${RECHECK_SOURCE_JSON:-null}" \
    --argjson recheck_bead "${RECHECK_BEAD_JSON:-null}" \
    --argjson findings "$findings" \
    --argjson recheck_bead_status "${RECHECK_BEAD_STATUS_JSON:-null}" \
    --argjson recheck_bead_dep "${RECHECK_BEAD_DEP_JSON:-null}" \
    --argjson recheck_tracker_dir "${RECHECK_TRACKER_DIR_JSON:-null}" \
    --argjson recheck_sidecar_path "${RECHECK_SIDECAR_PATH_JSON:-null}" \
    '{schema_version:1,dispatch_id:$dispatch_id,attempt_id:$attempt_id,retry_id:$retry_id,state:$state,
      resolved_route:$route,resolved_profile:$profile,parent_session_id:$parent,
      # Consumers must key attribution on executed_profile_ref, not profile_ref.
      profile_ref:$route.profile_ref,headroom_exclusion:($route.headroom_exclusion // []),
      primary_profile_ref:$route.profile_ref,
      executed_profile_ref:(if $executed_profile_ref != "" then $executed_profile_ref else $profile.profile_ref end),
      headroom_reorder:($route.headroom_reorder // null),
      ic_version:(if $ic_version != "" then $ic_version else null end),
      capacity_substitute:$capacity_substitute,recheck_items:$recheck_items,recheck_source:$recheck_source,
      recheck_bead:$recheck_bead,recheck_bead_status:$recheck_bead_status,recheck_bead_dep:$recheck_bead_dep,
      recheck_tracker_dir:$recheck_tracker_dir,recheck_sidecar_path:$recheck_sidecar_path,
      run_id:$run,bead_id:$bead,bead_source:$bead_source,
      execution:({backend:$backend,model:$model,reasoning_effort:$effort,service_tier:$service,
        codex_version:$version,sandbox:$sandbox,transport:$transport,account:$account,session_id:$session,event_log:$events}
        + (if $observed_model | type == "object" then $observed_model else {} end)
        + (if $observation | type == "object" then $observation else {} end)),
      checkout:{before:$before,after:$after},bb_seat:$bb_receipt,
      terminal:($state == "completed" or $state == "failed"),
      result:({exit_code:$exit_code,failure_class:$failure,output_path:$output,verdict:$verdict,findings:$findings}
        + (if $intercept | type == "object" then {intercept_evidence:$intercept} else {} end)
        + (if $intercept_error != "" then {intercept_evidence_error:$intercept_error} else {} end))}
      + (if $enrollment != "" then {task_envelope:{enrollment_id:$enrollment,manifest_sha256:$manifest,cohort_id:$cohort}} else {} end)
      + (if $review_packet != null then {review_packet:$review_packet} else {} end)
      + (if $pool_receipt != null then {pool_receipt:$pool_receipt} else {} end)' | _augment_dispatch_receipt
}

_record_role_routing_decision() {
  local exit_code="$1" failure_class="$2" state="${3:-}" reason="$FALLBACK_REASON" context
  [[ -n "$ROLE" && "$ROLE_RESOLVED" == true ]] || return 0
  command -v ic >/dev/null 2>&1 || return 1
  if [[ -z "$state" ]]; then
    state=completed
    [[ "$exit_code" == 0 ]] || state=failed
  fi
  [[ "$exit_code" == 0 ]] || reason="$failure_class"
  _prepare_role_audit || return 1
  context="$(_role_audit_context "$state" "$exit_code" "$failure_class")" || return 1
  local -a record_cmd=(ic route record "--agent=${NAME:-$ROLE}" "--model=$MODEL"
    --rule=dispatch-profile "--role=$ROLE" "--profile=$RESOLVED_PROFILE_REF"
    "--dispatch=$DISPATCH_ID" "--context=$context"
    "--policy-hash=$(jq -r '.policy_hash // empty' <<< "${RESOLVED_ROUTE_JSON:-null}")"
    "--excluded=$(jq -c '.excluded // []' <<< "${RESOLVED_ROUTE_JSON:-null}")")
  local cross_lab_reorder
  cross_lab_reorder="$(jq -c '.cross_lab_reorder // empty' <<< "${RESOLVED_ROUTE_JSON:-null}" 2>/dev/null || true)"
  [[ -z "$cross_lab_reorder" ]] || record_cmd+=("--cross-lab-reorder=$cross_lab_reorder")
  [[ -z "$DISPATCH_SESSION_ID" ]] || record_cmd+=("--session=$DISPATCH_SESSION_ID")
  [[ -z "${CLAVAIN_RUN_ID:-}" ]] || record_cmd+=("--run=$CLAVAIN_RUN_ID")
  [[ -z "${CLAVAIN_BEAD_ID:-}" ]] || record_cmd+=("--bead=$CLAVAIN_BEAD_ID")
  [[ -z "$reason" || "$reason" == success ]] || record_cmd+=("--fallback-reason=$reason")
  [[ -z "$PRODUCER_IDENTITY" ]] || record_cmd+=("--producer-identity=$PRODUCER_IDENTITY")
  [[ -z "$VALIDATOR_RELATIONSHIP" ]] || record_cmd+=("--validator-relationship=$VALIDATOR_RELATIONSHIP")
  local audit_workdir="${WORKDIR:-.}" task_db="${CLAVAIN_INTERCORE_DB:-}" project_dir
  if [[ -n "${CLAVAIN_TASK_ENROLLMENT_ID:-}" ]]; then
    if [[ -z "${CLAVAIN_TASK_MANIFEST_SHA256:-}" || -z "${CLAVAIN_TASK_COHORT_ID:-}" || -z "${CLAVAIN_TASK_INTERCORE_DB:-}" ]]; then
      echo "Error: enrolled dispatch requires complete task envelope and explicit Intercore database" >&2
      return 1
    fi
    # ic requires an explicit DB path under its cwd. Preserve the actual project
    # identity while invoking from the authoritative database's parent directory.
    if [[ -n "$task_db" && "$task_db" != "$CLAVAIN_TASK_INTERCORE_DB" ]]; then
      echo "Error: preparation and task Intercore database bindings differ" >&2
      return 1
    fi
    task_db="$CLAVAIN_TASK_INTERCORE_DB"
  fi
  if [[ -n "$task_db" ]]; then
    if [[ "$task_db" != /* || ! -f "$task_db" ]]; then
      echo "Error: dispatch requires an absolute path to its existing Intercore database" >&2
      return 1
    fi
    if ! project_dir="$(cd "${WORKDIR:-.}" && pwd -P)"; then
      echo "Error: enrolled dispatch cannot resolve its project working directory" >&2
      return 1
    fi
    record_cmd+=("--db=$task_db" "--project=$project_dir")
    audit_workdir="$(dirname "$task_db")"
  fi
  local ic_err ic_excerpt
  if ! ic_err="$( (cd "$audit_workdir" && "${record_cmd[@]}") 2>&1 >/dev/null )"; then
    ic_excerpt="$(_ic_stderr_reason "$ic_err")"
    echo "Error: cannot persist $state routing decision for '$ROLE/$RESOLVED_PROFILE_REF'${ic_excerpt:+: ic: $ic_excerpt}" >&2
    return 1
  fi
}

# Fixed-vocabulary classification of ic's captured stderr for the recording
# message. The result is exactly one of three constant strings; no byte of ic's
# stderr is ever returned or printed, so nothing in it can reach the message.
# The captured text is only matched (case-insensitively, quietly) from a
# here-string, with no pipeline.
_ic_stderr_reason() {
  local raw="$1"
  if grep -qiE 'unable to open|cannot open|could not open|failed to open' <<<"$raw" 2>/dev/null; then
    printf '%s' 'database could not be opened'
  elif grep -qiE 'database is locked|database is busy|sqlite_busy' <<<"$raw" 2>/dev/null; then
    printf '%s' 'database locked'
  else
    printf '%s' 'ic failed; stderr withheld'
  fi
}

# Per-run attribution receipt: one JSON object per line appended to a single
# JSONL file, so "tokens by role this week" is a jq over one file. Fields are
# identifiers, counts and bound PR path evidence: never prompt text or file contents.
# Best-effort by contract: callers ignore failure. Two steps so a caller can
# make the exit status final before the record is built: the record is built
# first, outside any lock, and only the short lock+append runs with INT and TERM
# ignored. Ordinary appends can also take the same flock(2) lock through
# Python on hosts without flock(1). Never append without a lock.

# Prints the receipt JSON line for the given exit status.
_build_dispatch_run_receipt() {
  local exit_code="$1" ended_ts ctx_hash="" tokens_in="" tokens_out="" outcome=completed line
  local review_verdict_class=""
  # Never infer review failure from a provider exit code or a stale output.
  if [[ -z "${CODEX_CAPTURE_FAILURE:-}" && "${DISPATCH_RESULT_READY:-false}" == true && -f "${OUTPUT:-}" ]]; then
    case "${ROLE:-}" in
      cross-lab-review) review_verdict_class="$(verdict_strict_class "$OUTPUT")" ;;
      plan-review|validation) review_verdict_class="$(verdict_final_class "$OUTPUT")" ;;
    esac
  fi
  ended_ts="$(date +%s)"
  if [[ -n "${CLAVAIN_DECISION_CONTEXT:-}" && -f "$CLAVAIN_DECISION_CONTEXT" ]]; then
    ctx_hash="$(sha256sum "$CLAVAIN_DECISION_CONTEXT" 2>/dev/null | awk '{print $1}')"
  fi
  if [[ -z "${CODEX_CAPTURE_FAILURE:-}" && -n "${SUMMARY_FILE:-}" && -f "$SUMMARY_FILE" ]]; then
    tokens_in="$(sed -n 's/^Tokens: \([0-9][0-9]*\) in \/ \([0-9][0-9]*\) out.*/\1/p' "$SUMMARY_FILE" | head -1)"
    tokens_out="$(sed -n 's/^Tokens: \([0-9][0-9]*\) in \/ \([0-9][0-9]*\) out.*/\2/p' "$SUMMARY_FILE" | head -1)"
  fi
  [[ "$exit_code" == 0 ]] || outcome=failed
  # Usage categories come from provider evidence, not the display parser, so
  # they survive a missing gawk or --output. Failure leaves the fields unset.
  local usage_json="{}" usage_script
  usage_script="$(dirname "${BASH_SOURCE[0]}")/provider_usage.py"
  if [[ -n "${CODEX_CAPTURE_FAILURE:-}" ]]; then
    usage_json='{"usage_status":"unavailable"}'
  elif [[ -f "$usage_script" ]] && command -v python3 >/dev/null 2>&1; then
    usage_json="$(python3 -I "$usage_script" --backend "${ENGINE:-}" \
      --events "${PROVIDER_EVENTS:-}" \
      --ledger "$([[ "${CLAVAIN_REQUIRE_USAGE:-0}" == 1 ]] && printf '%s' "${CLAVAIN_REVIEW_EVENTS:-}")" \
      --dispatch-id "${DISPATCH_ID:-}" --exit-code "$exit_code" 2>/dev/null)" || usage_json="{}"
    jq -e 'type == "object"' >/dev/null 2>&1 <<< "$usage_json" || usage_json="{}"
  fi
  local observed bb_receipt=null
  if [[ "${VIA:-}" == bb && "${DISPATCH_RESULT_READY:-false}" == true && -f "${OUTPUT:-}.receipt.json" ]]; then
    bb_receipt="$(jq -c --arg attempt "${ATTEMPT_ID:-}" 'select(.attempt_id == $attempt)' "${OUTPUT}.receipt.json" 2>/dev/null || true)"
    bb_receipt="${bb_receipt:-null}"
  fi
  observed="$(_dispatch_observed_model "$outcome" "$bb_receipt")"
  local u
  for u in "$usage_json" "{}"; do  # a bad usage object must not lose the base receipt
    line="$(jq -cn --argjson observed "$observed" --argjson usage "$u" --arg role "$ROLE" --arg backend "${ENGINE:-}" --arg model "${MODEL:-}" \
      --arg head "${ROUND_HEAD:-${REVIEW_HEAD:-${RR_HEAD:-}}}" \
      --argjson pool_receipt "${POOL_RECEIPT_JSON:-null}" \
      --arg effort "${REASONING_EFFORT:-}" --arg producer "${PRODUCER_IDENTITY:-}" \
      --arg bead "${CLAVAIN_BEAD_ID:-}" --arg ctx "$ctx_hash" \
      --arg thread "${BB_THREAD_ID:-}" --arg session "${DISPATCH_SESSION_ID:-}" \
      --arg dispatch "${DISPATCH_ID:-}" --arg attempt "${ATTEMPT_ID:-}" \
      --arg tin "$tokens_in" --arg tout "$tokens_out" --arg outcome "$outcome" \
      --arg verdict_class "$review_verdict_class" \
      --slurpfile changes <(printf '%s' "${RR_CHANGED_PATHS_JSON:-null}") \
      --argjson rc "$exit_code" --argjson s "${STARTED_TS:-$ended_ts}" --argjson e "$ended_ts" '
      def nn: if . == "" then null else . end;
      {schema_version: 1, kind: "dispatch-run-receipt",
       role: $role, backend: ($backend|nn), model: ($model|nn), effort: ($effort|nn),
       producer_identity: ($producer|nn), bead_id: ($bead|nn),
       decision_context_sha256: ($ctx|nn),
       thread_id: ($thread|nn), session_id: ($session|nn),
       dispatch_id: ($dispatch|nn), attempt_id: ($attempt|nn),
       started_at: ($s|todate), ended_at: ($e|todate), exit_code: $rc, outcome: $outcome,
       tokens_in: (if $tin == "" then null else ($tin|tonumber) end),
       tokens_out: (if $tout == "" then null else ($tout|tonumber) end)}
      + (if $verdict_class != "" then {verdict_class:$verdict_class} else {} end)
      + (if ($head | test("^[0-9a-f]{40}$")) then {head_sha:$head} else {} end)
      + (if (["cross-lab-review","plan-review","validation"] | index($role)) != null
          then {changed_paths: $changes[0].paths, changed_paths_protected_modes: $changes[0].protected_modes}
          else {} end)
      + $observed
      + (if $pool_receipt != null then {pool_receipt:$pool_receipt} else {} end)
      + ($usage | {usage_status, usage_basis, usage_note, tokens_in, tokens_out, tokens_cached_in,
                   tokens_cache_write_in, tokens_reasoning_out} | with_entries(select(.value != null)))')"
    [[ -n "$line" ]] && break
  done
  if [[ -n "${EXPERIMENT_ENTRY:-}" ]] && declare -F _experiment_receipt_fields >/dev/null; then
    line="$(printf '%s\n' "$line" | _augment_dispatch_receipt)" || return 1
    jq -cn --argjson base "$line" --argjson exp "$(_experiment_receipt_fields)" --arg outcome "${EXPERIMENT_OUTCOME:-}" \
      '$base+$exp | if $outcome!="" then .outcome=$outcome else . end'
  else
    printf '%s\n' "$line" | _augment_dispatch_receipt
  fi
}

# The same additive evidence accompanies lifecycle and terminal records.
_augment_dispatch_receipt() {
  local line held='{}'
  IFS= read -r line || return 1
  if declare -F _hold_receipt_fields >/dev/null; then
    held="$(_hold_receipt_fields)" || return 1
  fi
  jq -cn --argjson base "$line" --argjson held "$held" --arg outcome "${HELD_OUTCOME:-}" \
    --argjson capture "${CODEX_CAPTURE_FAILURE:-null}" \
    --argjson held_mode "${HELD_MODE:-false}" --argjson attribution "${DISPATCH_ATTRIBUTION_JSON:-null}" \
    '(if $held_mode then $base+$held else $held+$base end)
      + ($attribution // {project:null,repository:null,pr_number:null})
      + (if $capture != null then {event_capture:$capture} else {} end)
      | if $outcome!="" then .outcome=$outcome else . end'
}

# Resolve the helper next to this library before the caller can change directories.
_receipt_append_dir="$(CDPATH= cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)" || _receipt_append_dir=""

# Appends one prebuilt line. INT and TERM are ignored only here.
_append_dispatch_run_receipt() {
  local line="$1" file dir size=0
  file="${CLAVAIN_DISPATCH_RECEIPT_FILE:-${XDG_STATE_HOME:-$HOME/.local/state}/clavain/dispatch-receipts.jsonl}"
  dir="$(dirname "$file")"
  [[ -d "$dir" ]] || (umask 077; mkdir -p "$dir") 2>/dev/null || return 1
  (
    umask 077
    trap '' INT TERM
    if ! command -v flock >/dev/null 2>&1; then
      # Strict receipts and their admission protocols still require flock(1).
      [[ -z "${EXPERIMENT_ENTRY:-}" && "${HELD_MODE:-}" != true && "${HELD_CLAIMED:-}" != true ]] || exit 1
      [[ -n "$_receipt_append_dir" ]] && command -v python3 >/dev/null 2>&1 || exit 1
      set -o pipefail
      printf '%s\n' "$line" | python3 -I "$_receipt_append_dir/receipt_append.py" "$file"
      exit $?
    fi
    exec 9>>"${file}.lock" || exit 1
    flock -w 10 9 || exit 1
    # A previous failed append may have left an incomplete line. Require repair.
    if [[ -s "$file" ]]; then
      command -v tail >/dev/null && command -v cmp >/dev/null || exit 1
      (set -o pipefail; tail -c 1 "$file" | cmp -s - <(printf '\n')) || exit 74
      size="$(wc -c < "$file")" || exit 1
      size="${size//[[:space:]]/}"
    fi
    if [[ -n "${EXPERIMENT_ENTRY:-}" ]] && [[ "$(jq -r .outcome <<< "$line")" == started ]]; then
      _experiment_expiry_check || exit 2
      line="$(jq -c --arg checked "$EXPERIMENT_CHECKED_AT" '.expiry_checked_at=$checked' <<< "$line")" || exit 1
    fi
    if ! printf '%s\n' "$line" >> "$file"; then
      # Still locked. If rollback fails, both paths refuse a torn tail.
      truncate -s "$size" -- "$file" || exit 74
      exit 1
    fi
  )
}

_write_dispatch_run_receipt() {
  local line
  line="$(_build_dispatch_run_receipt "$1")" || return 1
  _append_dispatch_run_receipt "$line"
}
