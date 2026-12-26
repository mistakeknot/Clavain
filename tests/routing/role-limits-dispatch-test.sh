#!/usr/bin/env bash
# What a caller can't do through the real dispatcher, with fake providers:
# lower a planning, review or coding seat below its role's minimum effort, or
# have the split workflow check a change with the model that wrote it.
# No real model starts. Codex is always out of usage here.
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
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true


run() { # context JSON, then dispatch arguments
  printf '%s\n' "$1" > "$TMP_ROOT/context.json"; shift
  : > "$FAKE_LOG"; rc=0
  bash "$ROOT/scripts/dispatch.sh" "$@" -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" "do the job" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
  launches="$(paste -sd, "$FAKE_LOG")"
}

# 1. Every role that can reach Opus has a minimum effort, except routine coding.
python3 - "$CLAVAIN_ROUTING_POLICY" <<'PY' || fail "a role has no minimum effort"
import sys, yaml
d = yaml.safe_load(open(sys.argv[1]))["dispatch"]
missing = set(d["roles"]) - set(d["role_effort_minimums"])
assert missing == {"routine-execution"}, missing
assert "low" not in d["role_effort_minimums"].values()
assert "role_effort_minimums" in d["required_capabilities"], "an ic without this check must be refused"
PY

# 2. An override to low starts nothing, whether or not the context raises the effort.
for reasons in '[]' '["broad-consequences"]' '["foundational-invariants"]'; do
  low="{\"reasons\":$reasons,\"rationale\":\"x\",\"effort_override\":\"low\"}"
  for role in planning escalation plan-review validation cross-lab-review one-shot-author deep-execution; do
    run "$low" --role "$role" --context-file "$TMP_ROOT/context.json" --producer-identity gpt-6.3-astra
    [[ "$rc" != 0 && -z "$launches" ]] || fail "$role $reasons at low: rc=$rc launches='$launches'"
    grep -q "below the role's minimum effort" "$TMP_ROOT/err" || fail "$role $reasons at low was refused for another reason: $(tail -3 "$TMP_ROOT/err")"
  done
done
# Elevated routine work becomes deep execution and takes over its minimum.
run '{"reasons":["broad-consequences"],"rationale":"x","effort_override":"low"}' --role routine-execution --context-file "$TMP_ROOT/context.json"
[[ "$rc" != 0 && -z "$launches" ]] || fail "elevated routine work at low: rc=$rc launches='$launches'"
# The control: the same plan review without the override runs, at high.
run '{"reasons":["broad-consequences"],"rationale":"x"}' --role plan-review --context-file "$TMP_ROOT/context.json" --producer-identity gpt-6.3-astra
[[ "$rc" == 0 && "$launches" == "claude-opus-5-6 high" ]] || fail "plan review: rc=$rc launches='$launches' $(tail -3 "$TMP_ROOT/err")"

# 3. The split workflow, with the commands its page names, while Codex is out.
page="$ROOT/skills/delegate-work/references/split-mode.md"
grep -q '^2\. \*\*Implement agent\*\* (`--tier deep`' "$page" || fail "split mode no longer implements with --tier deep; update this test"
grep -q '^3\. \*\*Verify agent\*\* (`--role validation` + `-s read-only` + `--producer-identity' "$page" || fail "split mode must verify with a review role bound to the author"
run '{}' --tier deep -s workspace-write
author="${launches##*,}"; author="${author%% *}"
[[ "$rc" == 0 && "$author" == claude-opus-5-6 ]] || fail "split implement: rc=$rc launches='$launches'"
run '{"reasons":[],"rationale":"split verify"}' --role validation -s read-only --context-file "$TMP_ROOT/context.json" --producer-identity "$author"
[[ "$launches" != *"$author"* ]] || fail "split verify ran the author: '$launches'"
[[ "$rc" == 0 && "$launches" == *"claude-sonnet-5-6 medium" ]] || fail "split verify: rc=$rc launches='$launches' $(tail -3 "$TMP_ROOT/err")"
# Pages elsewhere still send small read-only jobs to `fast`: never to the author either.
run '{}' --tier fast -s read-only
[[ "$rc" == 0 && "$launches" == *"claude-sonnet-5-6 medium" && "$launches" != *"$author"* ]] || fail "--tier fast: rc=$rc launches='$launches'"

echo "PASS: no role runs below its minimum effort, and split mode never lets the author check its own change"
