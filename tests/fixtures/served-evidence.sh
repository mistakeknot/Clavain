#!/usr/bin/env bash
# Usage: served-evidence.sh claude|codex MODEL [EFFORT]
# For fake provider CLIs: print the stream event and write the session record
# that the real CLI leaves, so a required review can prove which model answered
# and at what effort. Without these a required review holds.
# The caller must point CLAUDE_CONFIG_DIR or CODEX_HOME at a test directory.
set -euo pipefail
engine="$1" model="$2" effort="${3:-high}"
id="$(python3 -c 'import uuid; print(uuid.uuid4())')"
case "$engine" in
  claude)
    dir="${CLAUDE_CONFIG_DIR:?set a test directory}/projects/fixture"
    mkdir -p "$dir"
    jq -cn --arg s "$id" --arg m "$model" --arg e "$effort" \
      '{type:"assistant",sessionId:$s,message:{id:"m",model:$m},effort:$e,perTurnEffort:$e}' > "$dir/$id.jsonl"
    jq -cn --arg s "$id" --arg m "$model" \
      '{type:"assistant",session_id:$s,message:{id:"m",model:$m,content:[]}}' ;;
  codex)
    dir="${CODEX_HOME:?set a test directory}/sessions/2026/01/01"
    mkdir -p "$dir"
    jq -cn --arg s "$id" --arg m "$model" --arg e "$effort" \
      '{type:"session_meta",payload:{id:$s}}, {type:"turn_context",payload:{model:$m,effort:$e}},
       {type:"response_item",payload:{type:"message",role:"assistant"}}' > "$dir/rollout-2026-01-01T00-00-00-$id.jsonl"
    jq -cn --arg s "$id" '{type:"thread.started",thread_id:$s}' ;;
  *) exit 2 ;;
esac
