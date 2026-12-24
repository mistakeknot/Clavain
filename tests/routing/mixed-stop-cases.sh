# shellcheck shell=bash disable=SC2034
# Codex failures that must stop the work. Most carry a stop signal together with
# an error that would move on to another model by itself. Sourced by the role and
# tier suites, so every route is held to one rule: one launch, a failing exit,
# the reason. Fields, separated by '~': name, class, stdout events, stderr.
_refused='This request was flagged for potentially high-risk cyber activity.'
_unsupported='The model is not supported when using Codex with a ChatGPT account.'
_quota='{"type":"turn.failed","error":{"codex_error_info":"usage_limit_exceeded"}}'
_missing="{\"type\":\"turn.failed\",\"error\":{\"message\":\"$_unsupported\"}}"
MIXED_STOP_CASES=(
  # A safety refusal.
  "refusal~content_filter_refused~~$_refused"
  "refusal_event~content_filter_refused~{\"type\":\"turn.failed\",\"error\":{\"message\":\"$_refused\"}}~"
  "refusal_with_quota_code~content_filter_refused~{\"type\":\"turn.failed\",\"error\":{\"code\":\"usage_limit_exceeded\",\"message\":\"$_refused\"}}~"
  "refusal_beside_quota~content_filter_refused~$_quota~$_refused"
  "refusal_beside_missing_model~content_filter_refused~$_missing~$_refused"
  "refusal_behind_401~content_filter_refused~$_quota~HTTP 401 Unauthorized"$'\n'"$_refused"
  "refusal_behind_429~content_filter_refused~~HTTP 429 Too Many Requests"$'\n'"$_refused"
  # A denied account.
  "account_denied~account_access_absent~~This feature is not available for your account."
  "account_denied_beside_quota~account_access_absent~$_quota~Account access denied."
  "account_denied_beside_missing_model~account_access_absent~$_missing~Account access denied."
  "account_denied_with_429~account_access_absent~~Account access denied."$'\n'"HTTP 429 Too Many Requests"
  # A failed login or a permission denial beside a missing model.
  "login_beside_missing_model~terminal_configuration~$_missing~Request failed: HTTP 401 Unauthorized with refreshed token."
  "login_with_capacity_text~terminal_configuration~~HTTP 401 Unauthorized: token refreshed successfully, but the model is at capacity."
  "denial_beside_missing_model~terminal_policy~$_missing~Request failed with 403 Forbidden path /v1/messages"
  "denial_beside_quota~terminal_policy~$_quota~HTTP 403 Forbidden"
)
# Splits one case into mixed_name, mixed_class, FAKE_EVENTS and FAKE_STDERR.
load_mixed_stop_case() {
  local rest="$1"
  mixed_name="${rest%%\~*}"; rest="${rest#*\~}"
  mixed_class="${rest%%\~*}"; rest="${rest#*\~}"
  export FAKE_EVENTS="${rest%%\~*}" FAKE_STDERR="${rest#*\~}"
}
