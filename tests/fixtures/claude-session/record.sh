#!/usr/bin/env bash
# For a fake `claude` in tests. Real Claude Code records the model and effort of
# every answer in a session transcript, and dispatch refuses a review without
# that evidence. Called with the fake's own arguments, this writes such a
# transcript for one answer and prints the stream's init and answer records.
#   FAKE_ANSWER_MODEL / FAKE_ANSWER_EFFORT  answer as another model or effort
#   FAKE_ANSWER_EFFORT=none                 leave the effort out of the record
#   FAKE_ANSWER_NONE=1                      write no transcript
#   FAKE_ANSWER_TEXT                        what the answer says; a fake that prints a
#                                           result must print this same text
set -euo pipefail
: "${CLAUDE_CONFIG_DIR:?a test must set CLAUDE_CONFIG_DIR to a temporary folder}"
model=""; effort=""; sid=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --model) model="${2:-}"; shift ;;
    --effort) effort="${2:-}"; shift ;;
    --session-id) sid="${2:-}"; shift ;;
  esac
  shift
done
[[ -n "$sid" ]] || sid="$(printf '%04x%04x-%04x-4%03x-8%03x-%04x%04x%04x' $RANDOM $RANDOM $RANDOM $((RANDOM % 4096)) $((RANDOM % 4096)) $RANDOM $RANDOM $RANDOM)"
message="$(jq -cn --arg m "${FAKE_ANSWER_MODEL:-$model}" --arg t "${FAKE_ANSWER_TEXT-VERDICT: PASS}" \
  '{id:"msg1",role:"assistant",model:$m,content:[{type:"text",text:$t}]}')"
printf '{"type":"system","subtype":"init","session_id":"%s","model":"%s"}\n' "$sid" "$model"
printf '{"type":"assistant","session_id":"%s","message":%s}\n' "$sid" "$message"
[[ "${FAKE_ANSWER_NONE:-}" != 1 ]] || exit 0
mkdir -p "$CLAUDE_CONFIG_DIR/projects/fixture"
effort="${FAKE_ANSWER_EFFORT:-$effort}"
[[ "$effort" != none ]] || effort=""
printf '{"type":"assistant","sessionId":"%s"%s,"message":%s}\n' \
  "$sid" "${effort:+,\"effort\":\"$effort\"}" "$message" > "$CLAUDE_CONFIG_DIR/projects/fixture/$sid.jsonl"
