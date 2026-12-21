#!/usr/bin/env bash
# mk-esex: a foundational plan review must degrade, not block, when the
# preferred other-lab reviewer is out of capacity. capacity-fallback-test.sh
# covers what `ic route dispatch` RESOLVES; this covers what dispatch.sh
# actually RUNS: --role plan-review under a Codex usage-limit failure, driven
# through the real dispatch walk (quota_exhausted -> next declared fallback).
#
# Invariants pinned here (reasoning-routing.md "Use one frontier author" and
# reasoning-routing-operations.md "Scope correction"):
#   - Opus 5.5 and Astra are the only plan-review seats; each
#     reviews the other lab's plans. Only a third lab's plan can degrade from
#     one to the other.
#   - No leg of the walk ever reviews with a model from the producer's lab.
#   - When no other lab is left, review stays blocked (non-zero exit).
set -euo pipefail
unset CLAVAIN_ROUTING_POLICY CLAVAIN_DECISION_CONTEXT CLAVAIN_POLICY_PROFILE CLAVAIN_SELECTED_ROOT

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

command -v ic >/dev/null 2>&1 || { echo "SKIP: ic not on PATH" >&2; exit 0; }
command -v jq >/dev/null 2>&1 || { echo "SKIP: jq not on PATH" >&2; exit 0; }

TMP_ROOT="$(mktemp -d)" || exit 1
TMP_ROOT="$(cd "$TMP_ROOT" && pwd -P)" || exit 1
trap 'rm -rf "$TMP_ROOT"' EXIT
mkdir -p "$TMP_ROOT/bin" "$TMP_ROOT/work"
git -C "$TMP_ROOT/work" init -q
git -C "$TMP_ROOT/work" -c user.email=test@example.com -c user.name=test commit -q --allow-empty -m init
# mk-hadt: bd filing only happens when $TMP_ROOT/work's own top level has a
# .beads — the baseline for every test below except the "no tracker
# resolved" block, which removes it again to reproduce the production shape.
mkdir -p "$TMP_ROOT/work/.beads"

fail() {
  echo "FAIL: $1" >&2
  exit 1
}

# Fake codex: every model reports the Codex usage-limit error unless
# FAKE_CODEX_MODE=success. --version answers FAKE_CODEX_VERSION (default new
# enough for every declared minimum_codex_version), so a test can simulate an
# old Codex CLI and exercise the insufficient_codex_version pre-run skip. On
# success, real codex writes its answer to the file named by -o directly (not
# to stdout — dispatch.sh passes -o "$OUTPUT"), so the fixture does too;
# otherwise OUTPUT stays empty and a future Codex substitute would misread as
# a missing re-check section.
cat > "$TMP_ROOT/bin/codex" <<'FAKE_CODEX'
#!/usr/bin/env bash
if [[ "${1:-}" == "--version" ]]; then
  echo "codex-cli ${FAKE_CODEX_VERSION:-0.177.1}"
  exit 0
fi
model="" outfile=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "-m" ]] && model="${args[$((i+1))]:-}"
  [[ "${args[$i]}" == "-o" ]] && outfile="${args[$((i+1))]:-}"
done
printf '%s\n' "$model" >> "$FAKE_CODEX_LOG"
# dispatch.sh passes the Codex prompt as the last argument before its
# trailing --json (stdin is /dev/null), so log that the way the fake claude
# logs its stdin.
prompt=""
for a in "$@"; do [[ "$a" == --json ]] || prompt="$a"; done
if [[ -n "${FAKE_CODEX_PROMPT_LOG:-}" ]]; then
  { printf '%s' "$prompt"; printf '\n<<<END-OF-PROMPT>>>\n'; } >> "$FAKE_CODEX_PROMPT_LOG"
fi
if [[ "${FAKE_CODEX_MODE:-quota}" == success ]]; then
  [[ -z "$outfile" ]] || printf '%s\n' "${FAKE_CODEX_ANSWER:-VERDICT: CLEAN}" > "$outfile"
  echo '{"type":"task_complete","last_agent_message":"VERDICT: CLEAN"}'
  exit 0
fi
if [[ "${FAKE_CODEX_MODE:-quota}" == rate429 ]]; then
  # A pooled Codex lane whose own client already retried and gave up
  #: classifies rate_limited, distinct from the model-level
  # usage_limit_exceeded quota case below.
  echo '{"type":"error","message":"exceeded retry limit, last status: 429 Too Many Requests"}'
  echo '{"type":"turn.failed","error":{"message":"exceeded retry limit, last status: 429 Too Many Requests"}}'
  exit 1
fi
echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
FAKE_CODEX

# Fake claude: logs the --model it was given and its full stdin prompt
# (FAKE_CLAUDE_PROMPT_LOG; B1's re-check paragraph is verified there — real
# Claude receives the prompt via stdin, never argv). A model listed in
# FAKE_CLAUDE_QUOTA answers the way the Claude CLI's stream-json reports a
# subscription limit: error "rate_limit" plus the limit text, exit 1.
# Otherwise it answers with FAKE_CLAUDE_ANSWER (default "VERDICT: CLEAN") as
# a real stream-json result event, so dispatch's claude-response.py renders
# it into OUTPUT — required for B3 to parse a "## Re-check" section back out.
cat > "$TMP_ROOT/bin/claude" <<'FAKE_CLAUDE'
#!/usr/bin/env bash
model=""
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  [[ "${args[$i]}" == "--model" ]] && model="${args[$((i+1))]:-}"
done
printf '%s\n' "$model" >> "$FAKE_CLAUDE_LOG"
stdin_prompt="$(cat)"
if [[ -n "${FAKE_CLAUDE_PROMPT_LOG:-}" ]]; then
  { printf '%s' "$stdin_prompt"; printf '\n<<<END-OF-PROMPT>>>\n'; } >> "$FAKE_CLAUDE_PROMPT_LOG"
fi
if [[ " ${FAKE_CLAUDE_QUOTA:-} " == *" $model "* ]]; then
  text="You've hit your weekly limit · resets Sep 26, 7pm (UTC)"
  jq -cn --arg t "$text" '{type:"assistant",message:{content:[{type:"text",text:$t}]},error:"rate_limit"}'
  jq -cn --arg t "$text" '{type:"result",subtype:"success",is_error:true,result:$t}'
  exit 1
fi
jq -cn --arg m "$model" '{type:"assistant",message:{id:"m",model:$m,content:[]}}'
jq -cn --arg t "${FAKE_CLAUDE_ANSWER:-VERDICT: CLEAN}" '{type:"result",subtype:"success",is_error:false,result:$t}'
FAKE_CLAUDE

# Fake bd (B3/B5): a `create --help` probe (dispatch.sh's --silent support
# check) answers with real bd 1.1.2's --silent flag line and is NOT logged
# (it is not itself a filing attempt, so it must not inflate the "exactly
# one bd create call" counts below). A real filing call logs its argv as one
# \x1f-separated line per call, and returns a fake id — verifies the
# capacity-recheck bead filing without touching the real tracker.
# FAKE_BD_MODE=fail still logs the call (bd was actually invoked with the
# right argv) but exits 1, so B3's loud-stderr-warning-never-fails-the-
# dispatch behavior can be checked. Under --silent, output is just the bare
# id, matching real bd; otherwise the id is embedded in a human-readable
# line, matching real bd's "✓ Created issue: <id> — <title>" — both use
# "fake-42", deliberately unambiguous under dispatch.sh's awk fallback
# (`match($0, /[A-Za-z]+-[a-z0-9]+/)`, which stops at the second `-`).
cat > "$TMP_ROOT/bin/bd" <<'FAKE_BD'
#!/usr/bin/env bash
for a in "$@"; do
  if [[ "$a" == --help ]]; then
    echo "      --silent    Output only the issue ID (for scripting)"
    exit 0
  fi
done
{ printf '<<<BD-CALL>>>\n'; printf '%s\x1f' "$@"; printf '\n'; } >> "$FAKE_BD_LOG"
is_dep_add=0
[[ "$1" == dep && "$2" == add ]] && is_dep_add=1
if [[ "${FAKE_BD_MODE:-}" == fail ]]; then
  echo "fake-bd: simulated failure" >&2
  exit 1
fi
# P3 finding 10: fails only the separate `bd dep add` link call, leaving
# `bd create` itself untouched — proves a rejected link never turns an
# already-successful filing into "bd_failed".
if [[ "${FAKE_BD_MODE:-}" == depfail && "$is_dep_add" == 1 ]]; then
  echo "fake-bd: simulated dep add failure" >&2
  exit 1
fi
# P3 finding 10: `bd create` exits 0 (a real filing happened) but prints
# nothing id-shaped — dispatch.sh's id-parse must fail distinctly from both
# a clean filing and a hard bd_failed.
if [[ "${FAKE_BD_MODE:-}" == unparsable_id && "$is_dep_add" == 0 ]]; then
  echo "unexpected response containing no issue identifier at all"
  exit 0
fi
for a in "$@"; do
  if [[ "$a" == --silent ]]; then
    echo "fake-42"
    exit 0
  fi
done
echo "✓ Created issue: fake-42 — placeholder title"
FAKE_BD
chmod +x "$TMP_ROOT/bin/codex" "$TMP_ROOT/bin/claude" "$TMP_ROOT/bin/bd"

# With LEGACY_IC=1 this answers a review route like an ic from before lab
# exclusion: it asks the real ic for a third lab's route and puts the real
# producer back. dispatch.sh still marks a same-lab landing from such an ic (a
# policy that does not require producer_lab_exclusion can meet one).
REAL_IC="$(command -v ic)"
cat > "$TMP_ROOT/bin/ic" <<EOF
#!/usr/bin/env bash
[[ -n "\${LEGACY_IC:-}" && "\$*" == *"route dispatch"* ]] || exec "$REAL_IC" "\$@"
EOF
cat >> "$TMP_ROOT/bin/ic" <<'EOF'
args=(); producer=""; take=""
for a in "$@"; do
  if [[ -n "$take" ]]; then producer="$a"; take=""; args+=(kimi-code/k3); continue; fi
  case "$a" in
    --producer-identity=*) producer="${a#*=}"; args+=(--producer-identity=kimi-code/k3) ;;
    --producer-identity) take=1; args+=("$a") ;;
    *) args+=("$a") ;;
  esac
done
EOF
cat >> "$TMP_ROOT/bin/ic" <<EOF
out="\$("$REAL_IC" "\${args[@]}")" || { rc=\$?; printf '%s\n' "\$out"; exit "\$rc"; }
jq --arg p "\$producer" '.producer_identity=\$p | .producer_model=\$p | .validator_relationship="different-model"' <<< "\$out"
EOF
chmod +x "$TMP_ROOT/bin/ic"
export PATH="$TMP_ROOT/bin:$PATH"
export FAKE_CODEX_LOG="$TMP_ROOT/codex.log"
export FAKE_CLAUDE_LOG="$TMP_ROOT/claude.log"
export FAKE_CLAUDE_PROMPT_LOG="$TMP_ROOT/claude-prompt.log"
export FAKE_CODEX_PROMPT_LOG="$TMP_ROOT/codex-prompt.log"
export FAKE_BD_LOG="$TMP_ROOT/bd.log"
export CLAVAIN_CONTEXT_GATEWAY_MODE=off
export CLAVAIN_BB_DIRECT_POOL=0
export CLAVAIN_ROUTING_POLICY="${PLAN_REVIEW_TEST_POLICY:-$ROOT/config/routing.yaml}"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true

CONTEXT_FILE="$TMP_ROOT/context.json"
printf '%s\n' '{"reasons":["foundational-invariants"],"rationale":"plan-review capacity degradation coverage","domain":"routing policy","investigation_active":false}' > "$CONTEXT_FILE"

# Runs one plan review; leaves the exit code in $rc and stderr in $TMP_ROOT/err.
# workdir defaults to $TMP_ROOT/work; beads_dir_override is forwarded as
# CLAVAIN_RECHECK_BEADS_DIR verbatim (blank by default). Both are ordinary
# function arguments, never read from the ambient shell environment, so a
# caller of this whole test script exporting CLAVAIN_RECHECK_BEADS_DIR (e.g.
# zklw sets it to /home/mk/hub) cannot leak into a block that didn't ask for
# it — only an explicit third argument opts a block into the override path.
run_review() {
  local producer="$1" workdir="${2:-$TMP_ROOT/work}" beads_dir_override="${3-}"
  : > "$FAKE_CODEX_LOG"; : > "$FAKE_CLAUDE_LOG"; : > "$FAKE_CLAUDE_PROMPT_LOG"; : > "$FAKE_CODEX_PROMPT_LOG"; : > "$FAKE_BD_LOG"
  rm -f "$TMP_ROOT/answer.md.recheck.md"
  (cd "$workdir" && ic init >/dev/null 2>&1) || true
  rc=0
  CLAVAIN_RECHECK_BEADS_DIR="$beads_dir_override" \
  bash "$ROOT/scripts/dispatch.sh" --role "${REVIEW_ROLE:-plan-review}" --producer-identity "$producer" \
    --context-file "$CONTEXT_FILE" -C "$workdir" -o "$TMP_ROOT/answer.md" \
    "review the plan" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
}

never_reviewed_by() {
  local label="$1" model="$2"
  if grep -qx -- "$model" "$FAKE_CODEX_LOG" "$FAKE_CLAUDE_LOG" 2>/dev/null; then
    fail "$label: the producer's own model $model reviewed its plan (codex: $(paste -sd' ' "$FAKE_CODEX_LOG"); claude: $(paste -sd' ' "$FAKE_CLAUDE_LOG"))"
  fi
}

# True when some bd call in $FAKE_BD_LOG carried $1 as an exact argv token
# (e.g. the value after -C) — splits the \x1f-separated argv on each call
# line and exact-matches, so e.g. ".../work" never false-positives against
# ".../work/sub/dir" the way a plain substring grep would.
bd_log_has_dir() {
  # \037 is the octal form of the unit separator (\x1f) — tr does not accept
  # \x hex escapes, so a \x1f pattern here silently matches nothing at all.
  tr '\037' '\n' < "$FAKE_BD_LOG" | grep -qx -- "$1"
}

# Round-2 ruling disagreement fix: the discovered-from link is now its own
# `bd dep add <child> <parent> --type discovered-from` call, separate from
# `bd create`, so a filing that gets linked back to its parent bead logs two
# <<<BD-CALL>>> entries, not one. True when the fake bd log contains exactly
# that dep-add call, argv-exact (fake bd always returns the id "fake-42").
bd_log_has_dep() {
  # Substring (not -x) match: dispatch.sh's fake-bd fixture writes a trailing
  # \x1f after the final argv token (before the newline), so an exact-line
  # match built without one would never match. The joined-token substring
  # below is still unambiguous — it can't appear inside a `bd create` call.
  local parent_id="$1" sep=$'\x1f'
  grep -Fq -- "dep${sep}add${sep}fake-42${sep}${parent_id}${sep}--type${sep}discovered-from${sep}-C${sep}$2${sep}" "$FAKE_BD_LOG"
}

# Prints the context_json of the most recent terminal (completed/failed)
# `ic route record` receipt from this run's dispatch(es), so a test can
# assert on capacity_substitute/recheck_items/recheck_source the way a real
# receipt consumer would. `_record_role_routing_decision` runs `ic route
# record`/`ic route list` with cwd=$WORKDIR ("-C $TMP_ROOT/work" here); an
# unrecognized project directory like a throwaway mktemp resolves to a
# shared fallback store also used by OTHER concurrent test/integration runs
# on this machine (not a per-directory db) — --agent/--model/--limit are
# accepted but silently ignored by the installed `ic`, so filter client-side
# on project_dir (recorded from that same cwd) to isolate this run's own
# rows. One dispatch call writes a terminal record per attempted candidate
# (e.g. Astra's quota_exhausted, then the one that actually finished the
# review) — sort by row id (insertion order) and take the LAST terminal
# record to land on the outcome the caller actually saw.
latest_receipt() {
  (cd "$TMP_ROOT/work" && ic route list --json 2>/dev/null) |
    jq -c --arg dir "$TMP_ROOT/work" '
      [.[] | select(.project_dir == $dir)] | sort_by(.id) |
      [.[] | (.context_json | fromjson) | select(.state == "completed" or .state == "failed")] | .[-1] // empty'
}

# Astra-authored plan: Opus 5.5 reviews; Astra must never review itself.
run_review gpt-6.3-astra
[[ "$rc" == 0 ]] || fail "Astra producer: expected success, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "Astra producer: expected claude-opus-5-5, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "Astra producer: Codex should never have been invoked, got: $(cat "$FAKE_CODEX_LOG")"
never_reviewed_by "Astra producer" gpt-6.3-astra

# Opus-authored plan: Astra is the only distinct reviewer, reached after the
# pre-walk producer_model_conflict exclusion of review-opus.
FAKE_CODEX_MODE=success run_review claude-opus-5-5
[[ "$rc" == 0 ]] || fail "Opus producer: expected success, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Opus producer: expected gpt-6.3-astra, got: $(cat "$FAKE_CODEX_LOG")"
never_reviewed_by "Opus producer" claude-opus-5-5

# Sonnet-produced plans go to Astra. When Astra is out of quota the review
# holds: Opus is from the producer's own lab and must not run.
FAKE_CODEX_MODE=success run_review claude-sonnet-5-5
[[ "$rc" == 0 ]] || fail "Sonnet producer: expected success, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Sonnet producer: expected Astra"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "Sonnet producer: same-lab Opus ran"
run_review claude-sonnet-5-5
[[ "$rc" != 0 ]] || fail "Sonnet producer, Astra out: expected a blocked review, got success"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Sonnet producer, Astra out: expected one Astra attempt"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "Sonnet producer, Astra out: a Claude model reviewed Claude work: $(cat "$FAKE_CLAUDE_LOG")"

# Sol-produced plan, Opus out of Claude quota: Astra is from Sol's lab, so the
# review holds after the one Opus attempt.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.1-sol
[[ "$rc" != 0 ]] || fail "Sol producer, Opus out: expected a blocked review, got success"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "Sol producer, Opus out: expected one claude-opus-5-5 attempt, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "Sol producer, Opus out: an OpenAI model reviewed OpenAI work: $(cat "$FAKE_CODEX_LOG")"
grep -q "quota_exhausted" "$TMP_ROOT/err" || fail "Sol producer, Opus out: the Opus quota failure left no record on stderr"

# A third lab's plan (Kimi), Opus out of Claude quota: the walk must continue to
# Astra. Before mk-esex the Claude limit classified as terminal_error and the
# fallback was suppressed, so this review blocked.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review kimi-code/k3
[[ "$rc" == 0 ]] || fail "Kimi producer, Opus out: expected review to degrade to Astra, got exit $rc: $(grep '^dispatch:' "$TMP_ROOT/err" | tail -3)"
[[ "$(cat "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5" ]] || fail "Kimi producer, Opus out: expected one claude-opus-5-5 attempt first, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Kimi producer, Opus out: expected the fallback gpt-6.3-astra, got: $(cat "$FAKE_CODEX_LOG")"

echo "PASS: plan review degrades to another lab's frontier model, or holds when only the producer's lab is left"

# Cross-lab review of Sol work, Opus out of quota. crosslab-opus and the
# validation-opus seat it reaches through validation-sol are both Opus 5.5;
# once that seat failed on capacity the walk must not retry it
# under the second profile_ref, and goes on to Sonnet.
REVIEW_ROLE=cross-lab-review FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.1-sol
[[ "$rc" == 0 ]] || fail "cross-lab, Opus out: expected review to reach Sonnet, got exit $rc: $(grep '^dispatch:' "$TMP_ROOT/err" | tail -3)"
[[ "$(paste -sd' ' "$FAKE_CLAUDE_LOG")" == "claude-opus-5-5 claude-sonnet-5-5" ]] \
  || fail "cross-lab, Opus out: expected one Opus attempt then Sonnet, got: $(paste -sd' ' "$FAKE_CLAUDE_LOG")"
grep -q "reuses claude/claude-opus-5-5, already unavailable" "$TMP_ROOT/err" \
  || fail "cross-lab, Opus out: the repeated Opus seat was not skipped by name"
never_reviewed_by "cross-lab, Opus out" gpt-6.1-sol

echo "PASS: a seat that failed on capacity is not retried under another profile_ref"

# Opus-authored plan, Codex out: no distinct frontier seat is left, so the
# review blocks (fail-closed) and never falls through to Opus itself.
run_review claude-opus-5-5
[[ "$rc" != 0 ]] || fail "Opus producer, Codex out: expected a blocked review (non-zero exit), got success"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "Opus producer, Codex out: expected one gpt-6.3-astra attempt, got: $(cat "$FAKE_CODEX_LOG")"
grep -q "quota_exhausted" "$TMP_ROOT/err" || fail "Opus producer, Codex out: the Astra quota failure left no record on stderr"
never_reviewed_by "Opus producer, Codex out" claude-opus-5-5

# Same, with Codex 429 (exhausted retries, not model-level quota): per
# mk-nh6v this classifies rate_limited and gets the same single account-pool
# retry (none available here: CLAVAIN_BB_DIRECT_POOL=0), then blocks.
FAKE_CODEX_MODE=rate429 run_review claude-opus-5-5
[[ "$rc" != 0 ]] || fail "Opus producer, Codex 429: expected a blocked review (non-zero exit), got success"
grep -q "rate_limited" "$TMP_ROOT/err" || fail "Opus producer, Codex 429: the Astra 429 failure left no record on stderr"
never_reviewed_by "Opus producer, Codex 429" claude-opus-5-5

# Astra-authored plan, Opus out: Astra is the producer, so nothing is left.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.3-astra
[[ "$rc" != 0 ]] || fail "Astra producer, Opus out: expected a blocked review (non-zero exit), got success"
never_reviewed_by "Astra producer, Opus out" gpt-6.3-astra

echo "PASS: plan review stays blocked rather than self-reviewing when no distinct frontier model is available"

# --- mk-gp32: capacity-substitute reviews are provisional, never blocking --
#
# Only an ic from before lab exclusion can give this route (LEGACY_IC above):
# producer gpt-6.1-sol and reviewer gpt-6.3-astra are both openai, and the
# candidate is reached after a walk (fallback_reason non-empty). Check that the
# reviewer's prompt carries B1's fixed re-check paragraph.
run_substitute_review() {
  LEGACY_IC=1 \
  FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review gpt-6.1-sol "$@"
}
run_substitute_review
[[ "$rc" == 0 ]] || fail "capacity substitute: expected review to succeed, got exit $rc"
grep -q "capacity-substitute" "$FAKE_CODEX_PROMPT_LOG" || fail "capacity substitute: reviewer prompt did not carry the re-check paragraph: $(cat "$FAKE_CODEX_PROMPT_LOG")"
grep -q "## Re-check by the other lab" "$FAKE_CODEX_PROMPT_LOG" || fail "capacity substitute: reviewer prompt did not ask for a re-check section"
# The reviewer's answer (fixture default "VERDICT: CLEAN") omitted the
# section entirely: B3's parser treats a missing section like a full-review
# item, not like "None." — it still files, using the fabricated item.
grep -q "reviewer did not list re-check items" "$TMP_ROOT/answer.md.recheck.md" || fail "capacity substitute: a missing re-check section did not fall back to the whole-review item: $(cat "$TMP_ROOT/answer.md.recheck.md" 2>/dev/null)"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 1 ]] || fail "capacity substitute: a missing re-check section should still file one bead, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dir "$TMP_ROOT/work" || fail "capacity substitute: expected bd -C to resolve to \$TMP_ROOT/work (the git-resolution baseline, not an override), got: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ -n "$receipt" ]] || fail "capacity substitute: no terminal ic route record receipt found for plan-review"
[[ "$(jq -r '.capacity_substitute.failure_class' <<< "$receipt")" == "quota_exhausted" ]] || fail "capacity substitute: receipt capacity_substitute.failure_class was not quota_exhausted: $receipt"
[[ "$(jq -r '.capacity_substitute.producer_lab' <<< "$receipt")" == "openai" ]] || fail "capacity substitute: receipt capacity_substitute.producer_lab was not openai: $receipt"
[[ "$(jq -r '.capacity_substitute.reviewer_lab' <<< "$receipt")" == "openai" ]] || fail "capacity substitute: receipt capacity_substitute.reviewer_lab was not openai: $receipt"
[[ "$(jq -r '.recheck_items' <<< "$receipt")" == "1" ]] || fail "capacity substitute: receipt recheck_items was not 1 for the fabricated item: $receipt"
[[ "$(jq -r '.recheck_source' <<< "$receipt")" == "missing" ]] || fail "capacity substitute: receipt recheck_source was not 'missing' for an absent heading: $receipt"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "fake-42" ]] || fail "capacity substitute: receipt recheck_bead was not the filed id: $receipt"

# The reviewer lists two re-check items: dispatch writes a recheck sidecar
# and files exactly one bead, tagged back to the producing bead.
CLAVAIN_BEAD_ID="bd-parent-1" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed the migration script runs without executing it\n- unsure whether the fallback order still matches routing.yaml\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "two re-check items: expected review to succeed, got exit $rc"
[[ -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "two re-check items: expected a recheck sidecar file"
grep -q "confirmed the migration script" "$TMP_ROOT/answer.md.recheck.md" || fail "two re-check items: sidecar missing first item"
grep -q "unsure whether the fallback order" "$TMP_ROOT/answer.md.recheck.md" || fail "two re-check items: sidecar missing second item"
# Round-2 ruling disagreement: bd create no longer carries --deps directly
# (a rejected dep attachment used to make an otherwise-successful filing look
# like "bd_failed" to everything downstream); the link is now a separate
# `bd dep add` call, made only after a clean create with a parsed id, so a
# successful link is exactly two bd calls, not one.
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 2 ]] || fail "two re-check items: expected exactly one bd create call and one bd dep add call, got: $(cat "$FAKE_BD_LOG")"
grep -q "capacity-recheck" "$FAKE_BD_LOG" || fail "two re-check items: bd create did not carry the capacity-recheck label"
bd_log_has_dep "bd-parent-1" "$TMP_ROOT/work" || fail "two re-check items: bd dep add did not link fake-42 back to bd-parent-1, got: $(cat "$FAKE_BD_LOG")"
grep -q "Re-check capacity-substitute plan-review review (bd-parent-1)" "$FAKE_BD_LOG" || fail "two re-check items: unexpected bd create title: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead_dep' <<< "$receipt")" == "linked" ]] || fail "two re-check items: receipt recheck_bead_dep was not 'linked': $receipt"
[[ "$(jq -r '.recheck_items' <<< "$receipt")" == "2" ]] || fail "two re-check items: receipt recheck_items was not 2: $receipt"
[[ "$(jq -r '.recheck_source' <<< "$receipt")" == "listed" ]] || fail "two re-check items: receipt recheck_source was not 'listed': $receipt"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "fake-42" ]] || fail "two re-check items: receipt recheck_bead was not the filed id: $receipt"

# CLAVAIN_RECHECK_BEADS=0: the sidecar is still written (items are not lost)
# but no bd create call is made.
CLAVAIN_BEAD_ID="bd-parent-1b" CLAVAIN_RECHECK_BEADS=0 \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed nothing was executed\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "CLAVAIN_RECHECK_BEADS=0: expected review to succeed, got exit $rc"
[[ -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "CLAVAIN_RECHECK_BEADS=0: expected the sidecar to still be written"
grep -q "confirmed nothing was executed" "$TMP_ROOT/answer.md.recheck.md" || fail "CLAVAIN_RECHECK_BEADS=0: sidecar missing the item"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "CLAVAIN_RECHECK_BEADS=0: expected no bd create call, got: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "CLAVAIN_RECHECK_BEADS=0: receipt recheck_bead was not null: $receipt"

# A failing bd never fails the dispatch: exit 0, a loud stderr warning, and
# the sidecar is still there for a human to find.
FAKE_BD_MODE=fail \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed nothing was executed\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "failing bd: expected the dispatch to still succeed, got exit $rc"
[[ -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "failing bd: expected the sidecar to still be written"
grep -qi "WARNING.*could not file the capacity-recheck bead" "$TMP_ROOT/err" || fail "failing bd: expected a loud stderr warning: $(tail -5 "$TMP_ROOT/err")"
[[ -s "$FAKE_BD_LOG" ]] || fail "failing bd: expected bd to have actually been invoked (and logged) before failing"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "failing bd: receipt recheck_bead was not null: $receipt"

# P3 finding 10: a `bd create` that exits 0 but whose output has no
# id-shaped token must be distinguished from both a clean filing and a hard
# bd_failed — a human should be able to recover the id from the raw stdout
# a warning surfaces, instead of a caller re-filing a duplicate bead.
FAKE_BD_MODE=unparsable_id \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed nothing was executed\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "unparsable bd id: expected the dispatch to still succeed, got exit $rc"
[[ -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "unparsable bd id: expected the sidecar to still be written"
grep -qi "WARNING.*bd create.*exited 0 but no id could be parsed" "$TMP_ROOT/err" || fail "unparsable bd id: expected a loud stderr warning naming the unparsed-id case: $(tail -5 "$TMP_ROOT/err")"
grep -q "unexpected response containing no issue identifier at all" "$TMP_ROOT/err" || fail "unparsable bd id: expected the warning to include bd's own raw stdout: $(tail -5 "$TMP_ROOT/err")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "unparsable bd id: receipt recheck_bead was not null: $receipt"
[[ "$(jq -r '.recheck_bead_status' <<< "$receipt")" == "filed_id_unparsed" ]] || fail "unparsable bd id: receipt recheck_bead_status was not 'filed_id_unparsed': $receipt"

echo "PASS: a bd create that exits 0 with no parseable id is reported as filed_id_unparsed, distinct from bd_failed"

# P3 finding 10 (ruling disagreement): a `bd dep add` failure never
# retroactively fails an already-successful `bd create` — the bead stays
# filed under its own id, the link is separately recorded as failed, and a
# stderr warning names the bead and the parent it could not attach to.
CLAVAIN_BEAD_ID="bd-parent-depfail" FAKE_BD_MODE=depfail \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed nothing was executed\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "dep add failure: expected the dispatch to still succeed, got exit $rc"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 2 ]] || fail "dep add failure: expected one bd create call and one (failing) bd dep add call, got: $(cat "$FAKE_BD_LOG")"
grep -qi "WARNING.*could not link it to bd-parent-depfail" "$TMP_ROOT/err" || fail "dep add failure: expected a loud stderr warning naming the unlinked parent: $(tail -5 "$TMP_ROOT/err")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "fake-42" ]] || fail "dep add failure: receipt recheck_bead was not the filed id despite the failed link: $receipt"
[[ "$(jq -r '.recheck_bead_status' <<< "$receipt")" == "filed" ]] || fail "dep add failure: receipt recheck_bead_status was not 'filed' (a failed link must not demote it to bd_failed): $receipt"
[[ "$(jq -r '.recheck_bead_dep' <<< "$receipt")" == "failed" ]] || fail "dep add failure: receipt recheck_bead_dep was not 'failed': $receipt"

echo "PASS: a failing bd dep add keeps the bead 'filed' and only marks the link itself as failed"

# The reviewer writes the heading with no items under it (not "None."): B3
# treats an empty section the same as a missing one — the whole review still
# needs a re-check, not a silent "nothing to flag".
CLAVAIN_BEAD_ID="bd-parent-2b" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "empty re-check section: expected review to succeed, got exit $rc"
grep -q "reviewer did not list re-check items" "$TMP_ROOT/answer.md.recheck.md" || fail "empty re-check section: expected the fabricated whole-review item, got: $(cat "$TMP_ROOT/answer.md.recheck.md" 2>/dev/null)"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 2 ]] || fail "empty re-check section: expected exactly one bd create call and one bd dep add call, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dep "bd-parent-2b" "$TMP_ROOT/work" || fail "empty re-check section: bd dep add did not link fake-42 back to bd-parent-2b, got: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_source' <<< "$receipt")" == "missing" ]] || fail "empty re-check section: receipt recheck_source was not 'missing': $receipt"

# The reviewer writes "None." (nothing to flag): no bead is filed.
CLAVAIN_BEAD_ID="bd-parent-2" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\nNone.\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "None. re-check: expected review to succeed, got exit $rc"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "None. re-check: expected no bd create call, got: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_items' <<< "$receipt")" == "0" ]] || fail "None. re-check: receipt recheck_items was not 0: $receipt"
[[ "$(jq -r '.recheck_source' <<< "$receipt")" == "none" ]] || fail "None. re-check: receipt recheck_source was not 'none': $receipt"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "None. re-check: receipt recheck_bead was not null: $receipt"

echo "PASS: capacity-substitute plan reviews carry the re-check paragraph and file re-check beads for real items only"

# Kimi producer, Opus out of quota: the walk reaches Astra (openai), a
# different lab than the producer (moonshot) — not a capacity substitute.
# No re-check paragraph, no sidecar, no bead, even though this is also a
# fallback-walk review.
FAKE_CODEX_MODE=success FAKE_CLAUDE_QUOTA="claude-opus-5-5" run_review kimi-code/k3
[[ "$rc" == 0 ]] || fail "cross-lab (not substitute): expected review to degrade to Astra, got exit $rc"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "cross-lab (not substitute): expected the fallback gpt-6.3-astra, got: $(cat "$FAKE_CODEX_LOG")"
grep -q "capacity-substitute" "$FAKE_CODEX_PROMPT_LOG" 2>/dev/null && fail "cross-lab (not substitute): the Astra prompt unexpectedly carried the re-check paragraph"
[[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "cross-lab (not substitute): unexpectedly wrote a recheck sidecar"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "cross-lab (not substitute): unexpectedly filed a bd create call"
receipt="$(latest_receipt)"
[[ "$(jq -r '.capacity_substitute' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt capacity_substitute was not null: $receipt"
[[ "$(jq -r '.recheck_items' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt recheck_items was not null: $receipt"
[[ "$(jq -r '.recheck_source' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt recheck_source was not null: $receipt"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "cross-lab (not substitute): receipt recheck_bead was not null: $receipt"
# P3 (round-2 review finding 7): _dispatch_ic_version used to be recorded
# only inside an already-marked capacity_substitute; this receipt is the
# opposite case (capacity_substitute is null, asserted above) and must
# still carry a non-null ic_version, since that field's own stated purpose
# is auditing whether an old `ic` explains a review that was NOT flagged.
[[ "$(jq -r '.ic_version' <<< "$receipt")" != "null" ]] || fail "cross-lab (not substitute): receipt ic_version was null on an unmarked review receipt: $receipt"

echo "PASS: a different-lab fallback review is not treated as a capacity substitute, and still records ic_version"

# review-opus is excluded pre-walk by ic (available_models omits Opus:
# model_unavailable) and the walk lands on review-astra, the same lab as the
# Sol producer.
#
# P1-1 (behavior change, mk-c66x follow-up): capacity-fallback.sh's own header
# calls capacity exhaustion (model_unavailable / headroom_exclusion) an
# OPERATIONAL failure, not a policy one — so a pre-walk ic exclusion for one
# of those reasons must seed capacity_failure_class exactly like an in-loop
# skip/failure would, and this same-lab landing on review-astra now MUST be
# flagged as a capacity substitute with provisional handling kicking in. This
# used to assert capacity_substitute was null for this exact case; that
# assertion was wrong and is corrected here.
jq -c '. + {available_models: ["gpt-6.3-astra"]}' "$CONTEXT_FILE" > "$TMP_ROOT/context-no-opus.json"
FAKE_CODEX_MODE=success CONTEXT_FILE="$TMP_ROOT/context-no-opus.json" run_review gpt-6.1-sol
[[ "$rc" != 0 && ! -s "$FAKE_CODEX_LOG" && ! -s "$FAKE_CLAUDE_LOG" ]] || fail "pre-walk exclusion only: expected a held review with no reviewer run, got exit $rc"
LEGACY_IC=1 FAKE_CODEX_MODE=success CONTEXT_FILE="$TMP_ROOT/context-no-opus.json" run_review gpt-6.1-sol
[[ "$rc" == 0 ]] || fail "pre-walk exclusion only: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "pre-walk exclusion only: review-opus should never have been actually attempted, got: $(cat "$FAKE_CLAUDE_LOG")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "pre-walk exclusion only: expected gpt-6.3-astra to review, got: $(cat "$FAKE_CODEX_LOG")"
never_reviewed_by "pre-walk exclusion only" gpt-6.1-sol
# Provisional handling now kicks in exactly as it does for an in-loop
# capacity substitute (run_substitute_review below): the reviewer prompt
# carries the re-check paragraph, and since the default fake-codex answer
# ("VERDICT: CLEAN") lists no re-check items, the fallback whole-review item
# is fabricated into the sidecar and one bd create call is filed.
grep -q "capacity-substitute" "$FAKE_CODEX_PROMPT_LOG" || fail "pre-walk exclusion only: reviewer prompt did not carry the re-check paragraph: $(cat "$FAKE_CODEX_PROMPT_LOG")"
grep -q "reviewer did not list re-check items" "$TMP_ROOT/answer.md.recheck.md" || fail "pre-walk exclusion only: a missing re-check section did not fall back to the whole-review item: $(cat "$TMP_ROOT/answer.md.recheck.md" 2>/dev/null)"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 1 ]] || fail "pre-walk exclusion only: expected exactly one bd create call, got: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.capacity_substitute.failure_class' <<< "$receipt")" == "model_unavailable" ]] || fail "pre-walk exclusion only: receipt capacity_substitute.failure_class was not model_unavailable: $receipt"
[[ "$(jq -r '.capacity_substitute.producer_lab' <<< "$receipt")" == "openai" ]] || fail "pre-walk exclusion only: receipt capacity_substitute.producer_lab unexpected: $receipt"
[[ "$(jq -r '.capacity_substitute.reviewer_lab' <<< "$receipt")" == "openai" ]] || fail "pre-walk exclusion only: receipt capacity_substitute.reviewer_lab unexpected: $receipt"

# review-opus is excluded pre-walk with fallback_reason=producer_model_conflict
# (producer is also claude-opus-5-5) and review-astra is skipped pre-run via
# insufficient_codex_version (an old Codex CLI, never actually invoked). No
# candidate remains, so the review blocks without running any reviewer.
FAKE_CODEX_VERSION="0.100.0" run_review claude-opus-5-5
[[ "$rc" != 0 ]] || fail "producer_model_conflict plus version skip: expected a blocked review, got success"
[[ ! -s "$FAKE_CODEX_LOG" ]] || fail "producer_model_conflict plus version skip: review-astra should never have been actually attempted, got: $(cat "$FAKE_CODEX_LOG")"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "producer_model_conflict plus version skip: no Claude reviewer should have run, got: $(cat "$FAKE_CLAUDE_LOG")"
grep -q "requires Codex >=" "$TMP_ROOT/err" || fail "producer_model_conflict plus version skip: expected the insufficient_codex_version pre-run skip recorded on stderr: $(cat "$TMP_ROOT/err")"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "producer_model_conflict plus version skip: unexpectedly filed a bd create call"

# Round-2 review (P3 finding 8): this message used to say "is not a capacity
# substitute", left over from before the P1-1 fix flipped the assertion
# above (a pre-walk operational exclusion for model_unavailable IS now
# flagged, with provisional handling). Only the policy-based
# producer_model_conflict case, paired with a version skip, blocks outright.
echo "PASS: a pre-walk operational (model_unavailable) exclusion IS a capacity substitute; a producer_model_conflict exclusion plus a version skip still blocks"

# mk-dabt, re-expressed after mk-3b8z (Opus 5.5 replaced Fable 5.1, review-fable
# no longer exists): the rule is that ANY operational skip/failure this loop
# itself observes must mark a same-lab landing as a capacity substitute, and
# the ONLY thing that must never do so is a pre-walk `ic` POLICY exclusion
# such as producer_model_conflict (or the model_unavailable exclusion above).
#
# The positive half of that rule — an operational skip landing same-lab —
# is already exercised above by the mk-gp32 block ("capacity substitute",
# Sol producer, review-opus quota_exhausted, walk lands on review-astra,
# same lab, marked). Sonnet/Astra-quota-exhausted is also covered above.
# When a pre-walk exclusion (producer_model_conflict, or the available_models
# exclusion above) already removes review-opus, review-astra is the last
# remaining candidate, so any operational failure on it exhausts the chain
# instead of landing anywhere — that is exactly the blocked-review case just
# above, not a substitute case. insufficient_codex_version blocks review
# once producer_model_conflict has already removed review-opus; for Sonnet
# producers it can instead leave the same-lab Opus fallback reachable.
#
# What is NOT yet covered above is the negative half in isolation, with an
# explicit receipt check: a pure producer_model_conflict exclusion, with the
# walk completing normally on review-astra and no operational failure
# anywhere, must leave capacity_substitute null. FAKE_CODEX_MODE=success (a
# current Codex version) means review-astra actually runs and succeeds, so
# capacity_failure_class is never set and review-opus is never reached.
FAKE_CODEX_MODE=success run_review claude-opus-5-5
[[ "$rc" == 0 ]] || fail "producer_model_conflict alone: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-6.3-astra" ]] || fail "producer_model_conflict alone: expected review-astra to actually review, got: $(cat "$FAKE_CODEX_LOG")"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "producer_model_conflict alone: review-opus should never have been reached, got: $(cat "$FAKE_CLAUDE_LOG")"
never_reviewed_by "producer_model_conflict alone" claude-opus-5-5
[[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "producer_model_conflict alone: unexpectedly wrote a recheck sidecar"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "producer_model_conflict alone: unexpectedly filed a bd create call"
receipt="$(latest_receipt)"
[[ "$(jq -r '.capacity_substitute' <<< "$receipt")" == "null" ]] || fail "producer_model_conflict alone: receipt capacity_substitute was not null: $receipt"

echo "PASS: mk-dabt: a pre-walk producer_model_conflict exclusion alone is still not a capacity substitute; an operational skip landing same-lab still is (see the mk-gp32 block above)"

# --- mk-hadt: bd -C $WORKDIR must never resolve a tracker above the repo --
#
# Production incident: this branch's own capacity-recheck filing ran
# `bd -C $WORKDIR` from a worktree with no `.beads` of its own, and bd's own
# upward directory walk landed on an unrelated tracker one level up
# (/home/mk/projects/.beads, sitting above the real
# /home/mk/projects/.clavain-capreview worktree). Reproduce that shape:
# $TMP_ROOT/work loses the `.beads` every prior block relied on, and a decoy
# `.beads` sits at $TMP_ROOT itself — one level above work, exactly like the
# real incident's unrelated tracker sat one level above the worktree. Filing
# must refuse rather than reach the decoy.
rm -rf "$TMP_ROOT/work/.beads"
mkdir -p "$TMP_ROOT/.beads"
CLAVAIN_BEAD_ID="bd-parent-3" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- would have filed into the wrong tracker if bd walked up\n')" \
  run_substitute_review
[[ "$rc" == 0 ]] || fail "no tracker resolved: expected review to still succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "no tracker resolved: expected the sidecar to still be written"
grep -q "would have filed" "$TMP_ROOT/answer.md.recheck.md" || fail "no tracker resolved: sidecar missing the item"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "no tracker resolved: expected no bd call at all (not even to the decoy parent tracker), got: $(cat "$FAKE_BD_LOG")"
grep -qi "no beads tracker resolved" "$TMP_ROOT/err" || fail "no tracker resolved: expected a loud stderr warning: $(tail -5 "$TMP_ROOT/err")"
grep -q "CLAVAIN_RECHECK_BEADS_DIR" "$TMP_ROOT/err" || fail "no tracker resolved: expected the warning to name the override: $(tail -5 "$TMP_ROOT/err")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "null" ]] || fail "no tracker resolved: receipt recheck_bead was not null: $receipt"

# CLAVAIN_RECHECK_BEADS_DIR overrides tracker resolution outright: used even
# though $TMP_ROOT/work still has no .beads (from the block above) and a
# decoy .beads still sits at $TMP_ROOT/, one level up. Passed as run_review's
# third argument, never exported into this script's own environment, so
# this is the only block that exercises the override path — see run_review's
# docstring above for why that matters (zklw exports the real env var).
mkdir -p "$TMP_ROOT/override-tracker/.beads"
CLAVAIN_BEAD_ID="bd-parent-4" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed the override directory was used\n')" \
  run_substitute_review "$TMP_ROOT/work" "$TMP_ROOT/override-tracker"
[[ "$rc" == 0 ]] || fail "CLAVAIN_RECHECK_BEADS_DIR: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 2 ]] || fail "CLAVAIN_RECHECK_BEADS_DIR: expected exactly one bd create call and one bd dep add call, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dir "$TMP_ROOT/override-tracker" || fail "CLAVAIN_RECHECK_BEADS_DIR: expected bd to be invoked with the override as -C, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dep "bd-parent-4" "$TMP_ROOT/override-tracker" || fail "CLAVAIN_RECHECK_BEADS_DIR: bd dep add did not link fake-42 back to bd-parent-4 using the override -C, got: $(cat "$FAKE_BD_LOG")"
receipt="$(latest_receipt)"
[[ "$(jq -r '.recheck_bead' <<< "$receipt")" == "fake-42" ]] || fail "CLAVAIN_RECHECK_BEADS_DIR: receipt recheck_bead was not the filed id: $receipt"

# The override is validated, not trusted blindly: a directory with no
# .beads of its own would just let bd walk up again from there and reopen
# the exact hazard this fix exists to close — refuse and warn instead.
CLAVAIN_BEAD_ID="bd-parent-4b" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- would have let bd walk up from an unvalidated override\n')" \
  run_substitute_review "$TMP_ROOT/work" "$TMP_ROOT/not-a-tracker"
[[ "$rc" == 0 ]] || fail "unvalidated override: expected review to still succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "unvalidated override: expected no bd call (override has no .beads of its own), got: $(cat "$FAKE_BD_LOG")"
grep -qi "no beads tracker resolved" "$TMP_ROOT/err" || fail "unvalidated override: expected a loud stderr warning: $(tail -5 "$TMP_ROOT/err")"

# Restore the baseline .beads for the blocks below.
rm -rf "$TMP_ROOT/.beads" "$TMP_ROOT/override-tracker"
mkdir -p "$TMP_ROOT/work/.beads"

# A WORKDIR that is a *subdirectory* of the repo, not the repo root: the
# non-worktree branch must resolve via `git rev-parse --show-toplevel`, not
# WORKDIR itself, or a subdirectory checkout would never find its own
# repo's top-level .beads (P2, dispatch.sh ~2529).
mkdir -p "$TMP_ROOT/work/sub/dir"
CLAVAIN_BEAD_ID="bd-parent-5" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed the repo toplevel was used, not the subdirectory\n')" \
  run_substitute_review "$TMP_ROOT/work/sub/dir"
[[ "$rc" == 0 ]] || fail "subdirectory WORKDIR: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 2 ]] || fail "subdirectory WORKDIR: expected exactly one bd create call and one bd dep add call, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dir "$TMP_ROOT/work" || fail "subdirectory WORKDIR: expected bd -C to resolve to the repo toplevel, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dir "$TMP_ROOT/work/sub/dir" && fail "subdirectory WORKDIR: bd was invoked with the subdirectory instead of the toplevel: $(cat "$FAKE_BD_LOG")"
bd_log_has_dep "bd-parent-5" "$TMP_ROOT/work" || fail "subdirectory WORKDIR: bd dep add did not link fake-42 back to bd-parent-5 using the repo toplevel -C, got: $(cat "$FAKE_BD_LOG")"

# A linked worktree whose main checkout HAS its own .beads: files into main,
# never into the worktree — the production shape this incident actually
# hit, minus the missing .beads that triggered it.
mkdir -p "$TMP_ROOT/wt-main"
git -C "$TMP_ROOT/wt-main" init -q
git -C "$TMP_ROOT/wt-main" -c user.email=test@example.com -c user.name=test commit -q --allow-empty -m init
mkdir -p "$TMP_ROOT/wt-main/.beads"
git -C "$TMP_ROOT/wt-main" worktree add -q "$TMP_ROOT/wt-linked" -b wt-linked-branch
CLAVAIN_BEAD_ID="bd-parent-6" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- confirmed the main checkout tracker was used\n')" \
  run_substitute_review "$TMP_ROOT/wt-linked"
[[ "$rc" == 0 ]] || fail "linked worktree, main has .beads: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 2 ]] || fail "linked worktree, main has .beads: expected exactly one bd create call and one bd dep add call, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dir "$TMP_ROOT/wt-main" || fail "linked worktree, main has .beads: expected bd -C to resolve to the main checkout, got: $(cat "$FAKE_BD_LOG")"
bd_log_has_dir "$TMP_ROOT/wt-linked" && fail "linked worktree, main has .beads: bd was invoked with the worktree itself instead of main: $(cat "$FAKE_BD_LOG")"
bd_log_has_dep "bd-parent-6" "$TMP_ROOT/wt-main" || fail "linked worktree, main has .beads: bd dep add did not link fake-42 back to bd-parent-6 using the main checkout -C, got: $(cat "$FAKE_BD_LOG")"

# A linked worktree whose main checkout LACKS .beads, with a decoy .beads
# sitting one level above main: refuses even though bd itself would happily
# walk up and find the decoy (P2, the production shape of mk-hadt).
mkdir -p "$TMP_ROOT/wt2-parent/.beads"
mkdir -p "$TMP_ROOT/wt2-parent/wt-main2"
git -C "$TMP_ROOT/wt2-parent/wt-main2" init -q
git -C "$TMP_ROOT/wt2-parent/wt-main2" -c user.email=test@example.com -c user.name=test commit -q --allow-empty -m init
git -C "$TMP_ROOT/wt2-parent/wt-main2" worktree add -q "$TMP_ROOT/wt2-linked" -b wt2-linked-branch
CLAVAIN_BEAD_ID="bd-parent-7" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- would have filed into the decoy above main if bd walked up\n')" \
  run_substitute_review "$TMP_ROOT/wt2-linked"
[[ "$rc" == 0 ]] || fail "linked worktree, main lacks .beads: expected review to still succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "linked worktree, main lacks .beads: expected no bd call at all (not even to the decoy above main), got: $(cat "$FAKE_BD_LOG")"
grep -qi "no beads tracker resolved" "$TMP_ROOT/err" || fail "linked worktree, main lacks .beads: expected a loud stderr warning: $(tail -5 "$TMP_ROOT/err")"

# A bare repo's shared worktree: common-dir IS the bare repo itself (no
# .git subdir), so the dirname-of-common-dir shortcut must not fire —
# refuse rather than file into the directory containing the bare repo, one
# level above every checkout (P3, dispatch.sh ~2531).
git init -q --bare "$TMP_ROOT/bare.git"
mkdir -p "$TMP_ROOT/bare-seed"
git -C "$TMP_ROOT/bare-seed" init -q
git -C "$TMP_ROOT/bare-seed" -c user.email=test@example.com -c user.name=test commit -q --allow-empty -m init
git -C "$TMP_ROOT/bare-seed" push -q "$TMP_ROOT/bare.git" HEAD:refs/heads/bare-main
mkdir -p "$TMP_ROOT/.beads"
git -C "$TMP_ROOT/bare.git" worktree add -q "$TMP_ROOT/bare-wt" bare-main
CLAVAIN_BEAD_ID="bd-parent-8" \
  FAKE_CODEX_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\n- would have filed above the bare repo if allowed\n')" \
  run_substitute_review "$TMP_ROOT/bare-wt"
[[ "$rc" == 0 ]] || fail "bare repo worktree: expected review to still succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -s "$FAKE_BD_LOG" ]] || fail "bare repo worktree: expected no bd call (common-dir basename is not .git), got: $(cat "$FAKE_BD_LOG")"
grep -qi "no beads tracker resolved" "$TMP_ROOT/err" || fail "bare repo worktree: expected a loud stderr warning: $(tail -5 "$TMP_ROOT/err")"
rm -rf "$TMP_ROOT/.beads"

echo "PASS: capacity-recheck bead filing never resolves a tracker above the repo root, validates its override, and correctly walks subdirectory/linked-worktree/bare-repo checkouts"

# --- mk-c66x: a stale .recheck.md must not survive a reused OUTPUT path ----
#
# dispatch.sh resets OUTPUT and OUTPUT.verdict for every fresh attempt (see
# "Role output paths are fresh attempt artifacts" above the main dispatch
# loop) but, before this fix, never touched OUTPUT.recheck.md. A stale
# sidecar left by an EARLIER attempt that reused the same -o path (a retry,
# or two unrelated dispatch.sh invocations sharing one OUTPUT) survived
# untouched into an attempt that itself files nothing this time — here, an
# explicit "None." — silently misleading anyone who reads the sidecar
# expecting it to reflect only the current attempt. Seed the stale file
# directly (run_review's own `rm -f` before each call would otherwise mask
# exactly the bug this covers) and invoke dispatch.sh the same way run_review
# does.
: > "$FAKE_CODEX_LOG"; : > "$FAKE_CLAUDE_LOG"; : > "$FAKE_CLAUDE_PROMPT_LOG"; : > "$FAKE_BD_LOG"
printf '# Re-check by the other lab\n\n- stale item from a previous attempt at this OUTPUT path\n' > "$TMP_ROOT/answer.md.recheck.md"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true
rc=0
CLAVAIN_RECHECK_BEADS_DIR="" CLAVAIN_BEAD_ID="bd-parent-stale" \
  FAKE_CLAUDE_ANSWER="$(printf 'VERDICT: CLEAN\n\n## Re-check by the other lab\nNone.\n')" \
  bash "$ROOT/scripts/dispatch.sh" --role plan-review --producer-identity gpt-6-sol \
  --context-file "$CONTEXT_FILE" -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" \
  "review the plan" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
[[ "$rc" == 0 ]] || fail "stale recheck sidecar: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ ! -f "$TMP_ROOT/answer.md.recheck.md" ]] || fail "stale recheck sidecar: a stale .recheck.md from a prior attempt at this OUTPUT path survived an attempt that itself filed nothing: $(cat "$TMP_ROOT/answer.md.recheck.md" 2>/dev/null)"

echo "PASS: mk-c66x: a stale .recheck.md sidecar does not survive a reused OUTPUT path"

# --- P1-1: a genuinely 3-seat fixture policy end-to-end, isolated from the
# real policy
#
# The pre-walk-exclusion-only block above already exercises this against the
# real config/routing.yaml plan-review/Sol/Astra seats. This uses a minimal,
# purpose-built fixture policy instead so the scenario is pinned independent
# of any future change to the real policy's seat list or lab assignments.
#
# Round-2 review (P3 finding 9): the previous version of this block only
# defined two seats (fixture-seat-a, fixture-seat-b) despite its name and
# comment claiming three. This defines all three the finding asked for:
#   - fixture-seat-a: same lab as the producer (openai), excluded PRE-WALK
#     for model_unavailable (never actually dispatched).
#   - fixture-seat-b: same lab as the producer, becomes the reviewer that
#     actually runs — must be marked capacity_substitute.
#   - fixture-seat-c: a DIFFERENT lab (anthropic), fixture-seat-b's own
#     fallback, so it sits later in the chain than seat-b — and must never
#     be reached, since seat-b succeeds. available_models below leaves
#     seat-c un-excluded pre-walk, so "never reached" is proven by seat-b's
#     success stopping the walk, not by a second pre-walk exclusion.
FIXTURE_POLICY="$TMP_ROOT/fixture-routing.yaml"
cat > "$FIXTURE_POLICY" <<'FIXTURE_YAML'
reasoning:
  frontier_models: [gpt-9-fixture-a, gpt-9-fixture-b, claude-9-fixture-c]
  frontier_reasons: [unresolved-success-criteria, foundational-invariants, broad-consequences, difficult-verification, capability-failure]
  dual_review_reasons: [foundational-invariants, broad-consequences]
  strikes: 2
dispatch:
  models:
    gpt-9-fixture-a: {lab: openai, backend: codex, efforts: [high], status: active}
    gpt-9-fixture-b: {lab: openai, backend: codex, efforts: [high], status: active}
    claude-9-fixture-c: {lab: anthropic, backend: claude, efforts: [high], status: active}
  roles:
    plan-review: fixture-seat-a
  tiers:
    fixture-seat-a:
      role: plan-review
      backend: codex
      model: gpt-9-fixture-a
      reasoning_effort: high
      service_tier: standard
      fallbacks: [fixture-seat-b]
    fixture-seat-b:
      role: plan-review
      backend: codex
      model: gpt-9-fixture-b
      reasoning_effort: high
      service_tier: standard
      fallbacks: [fixture-seat-c]
    fixture-seat-c:
      role: plan-review
      backend: claude
      model: claude-9-fixture-c
      reasoning_effort: high
      service_tier: standard
FIXTURE_YAML

: > "$FAKE_CODEX_LOG"; : > "$FAKE_CLAUDE_LOG"; : > "$FAKE_CLAUDE_PROMPT_LOG"; : > "$FAKE_CODEX_PROMPT_LOG"; : > "$FAKE_BD_LOG"
rm -f "$TMP_ROOT/answer.md.recheck.md"
# Only seat-a is excluded pre-walk: seat-b and seat-c are both left available
# so seat-c's absence from the run proves the walk stopped at seat-b's
# success, not that seat-c was itself pre-excluded.
jq -c '. + {available_models: ["gpt-9-fixture-b", "claude-9-fixture-c"]}' "$CONTEXT_FILE" > "$TMP_ROOT/context-fixture.json"
(cd "$TMP_ROOT/work" && ic init >/dev/null 2>&1) || true
rc=0
LEGACY_IC=1 CLAVAIN_ROUTING_POLICY="$FIXTURE_POLICY" CLAVAIN_RECHECK_BEADS_DIR="" FAKE_CODEX_MODE=success \
  bash "$ROOT/scripts/dispatch.sh" --role plan-review --producer-identity gpt-9-fixture-producer \
  --context-file "$TMP_ROOT/context-fixture.json" -C "$TMP_ROOT/work" -o "$TMP_ROOT/answer.md" \
  "review the plan" >/dev/null 2>"$TMP_ROOT/err" || rc=$?
[[ "$rc" == 0 ]] || fail "3-seat fixture policy: expected review to succeed, got exit $rc: $(tail -5 "$TMP_ROOT/err")"
[[ "$(cat "$FAKE_CODEX_LOG")" == "gpt-9-fixture-b" ]] || fail "3-seat fixture policy: expected fixture-seat-a to be excluded pre-walk and fixture-seat-b to review, got: $(cat "$FAKE_CODEX_LOG")"
[[ ! -s "$FAKE_CLAUDE_LOG" ]] || fail "3-seat fixture policy: fixture-seat-c should never have been reached (seat-b already succeeded), got: $(cat "$FAKE_CLAUDE_LOG")"
never_reviewed_by "3-seat fixture policy" gpt-9-fixture-producer
grep -q "capacity-substitute" "$FAKE_CODEX_PROMPT_LOG" || fail "3-seat fixture policy: reviewer prompt did not carry the re-check paragraph: $(cat "$FAKE_CODEX_PROMPT_LOG")"
grep -q "reviewer did not list re-check items" "$TMP_ROOT/answer.md.recheck.md" || fail "3-seat fixture policy: a missing re-check section did not fall back to the whole-review item: $(cat "$TMP_ROOT/answer.md.recheck.md" 2>/dev/null)"
[[ "$(grep -c '<<<BD-CALL>>>' "$FAKE_BD_LOG")" == 1 ]] || fail "3-seat fixture policy: expected exactly one bd create call, got: $(cat "$FAKE_BD_LOG")"
receipt="$(cd "$TMP_ROOT/work" && ic route list --json 2>/dev/null | jq -c --arg dir "$TMP_ROOT/work" '
  [.[] | select(.project_dir == $dir)] | sort_by(.id) |
  [.[] | (.context_json | fromjson) | select(.state == "completed" or .state == "failed")] | .[-1] // empty')"
[[ "$(jq -r '.capacity_substitute.failure_class' <<< "$receipt")" == "model_unavailable" ]] || fail "3-seat fixture policy: receipt capacity_substitute.failure_class was not model_unavailable: $receipt"
[[ "$(jq -r '.capacity_substitute.producer_lab' <<< "$receipt")" == "openai" ]] || fail "3-seat fixture policy: receipt capacity_substitute.producer_lab unexpected: $receipt"
[[ "$(jq -r '.capacity_substitute.reviewer_lab' <<< "$receipt")" == "openai" ]] || fail "3-seat fixture policy: receipt capacity_substitute.reviewer_lab unexpected: $receipt"

echo "PASS: P1-1 genuinely-3-seat fixture policy: seat-a excluded pre-walk (model_unavailable), same-lab seat-b becomes the capacity-substitute reviewer, and different-lab seat-c (next in the chain) is never reached"
