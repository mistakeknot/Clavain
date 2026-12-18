---
name: quality-gates
description: Gate orchestrator — prepares diff, delegates review to flux-drive, enforces pass/fail gate
argument-hint: "[optional: specific files or 'all' for full diff]"
---

# Quality Gates

Gate orchestrator that composes flux-drive for agent selection/dispatch and owns the pass/fail gate decision. Does NOT select or dispatch agents itself — flux-drive is the single owner of agent triage.

## Fleet Policy & Mechanical Tier Enforcement

- **Policy source:** `config/fleet-policy.yaml` (preserves the immutable `policy-v1.3` Wave B enforcer pin; ratified `policy-v1.4` governs native T3 cross-lab review via `delegate_task` for T3-owned work without BB Vizier round-trips).
- **Mechanical Option C tiering:** Classify the diff via `python3 "${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-.}}}/scripts/clavain_verify_tier.py" --repo <repo-path> --base <base-sha> --head <head-sha> --policy config/fleet-policy.yaml` — never self-classify. Tier 1 (code, CI/deploy, auth/security, schemas, `AGENTS.md`/policy/skills/commands/prompts, live changes) requires mandatory independent cross-lab review + single-use admission; Tier 2 applies strictly to mechanically verified allowlisted pure docs/fixtures with unchanged production hashes.
- **Review admission & merge gate:** Wire single-use cross-lab review admission and merge checks through `python3 "${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-.}}}/scripts/clavain_review_gate.py"` (`admit`, `consume`, `record-receipt`, `check-merge` with `--repo`/`--policy`/`--base`/`--head` as required by the subcommand), honoring `config/fleet-policy.yaml` reserve floors and forbidden-model rules (`gpt-6.2-astra` and `gpt-6.2-sol` are forbidden).

<BEHAVIORAL-RULES>
1. **Execute phases in order.** No skipping or reordering.
2. **Write findings to files.** Agent output goes to `{OUTPUT_DIR}/`, not conversation context.
3. **Stop at gates.** FAIL blocks shipping — do not auto-proceed.
4. **Exactly 4 phases (1-4).** Do NOT invent, rename, or append phases. Resolution and shipping are the sprint orchestrator's domain.
</BEHAVIORAL-RULES>

## Progress Tracking

```
Quality Gates Progress:
- [ ] Phase 1: Analyze Changes
- [ ] Phase 2: Dispatch Review
- [ ] Phase 3: Gate Decision
- [ ] Phase 4: File Findings (optional)
```

Mark each `[x]` as you complete it. After Phase 4, quality gates is **done** — no further phases exist.

## Input

<review_target> #$ARGUMENTS </review_target>

No arguments → analyze current unstaged + staged changes (`git diff` + `git diff --cached`).

## Phase 1: Analyze Changes

For the LOG-ONLY review-exit callback, start a fresh run-local list
`REVIEW_EXIT_VERDICT_FILES=()`. As this invocation produces verdicts (including
flux-drive, plan conformance, and grounding), record their exact paths in that
list. Carry the list explicitly across shell blocks. Include all verdicts
produced this invocation; never fill the list by globbing `.clavain/verdicts`
or by reusing a prior invocation's list. If the complete current-run list is
unavailable, leave it empty so the observer records findings as unknown.
This bookkeeping does not change the native gate's inputs or verdicts.

```bash
git diff --name-only HEAD
git diff --cached --name-only
```

Count changed files, total diff lines, and raw B2 complexity signals:
```bash
DIFF_LINES=$(( $(git diff HEAD | wc -l) + $(git diff --cached | wc -l) ))
CHANGED_FILES=$(( $(git diff --name-only HEAD | wc -l) + $(git diff --cached --name-only | wc -l) ))
REVIEW_TOKENS=$(( DIFF_LINES * 4 ))
REVIEW_DEPTH=2
export CLAVAIN_REVIEW_TOKENS="$REVIEW_TOKENS"
export CLAVAIN_REVIEW_FILE_COUNT="$CHANGED_FILES"
export CLAVAIN_REVIEW_DEPTH="$REVIEW_DEPTH"

# Ship-class eligibility, decided HERE and PRINTED. The shortcut below skips
# Phases 2-3, which is where fd-safety is enforced as a mandatory reviewer, so
# the decision has to be made before the shortcut is considered rather than
# inside the guard it skips. Printed, not exported: each fence runs in its own
# shell and an exported variable does not survive to the next one.
SHIP_CLASS_LIB="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/lib-ship-class.sh"
if [[ -r "$SHIP_CLASS_LIB" ]]; then
    # shellcheck source=scripts/lib-ship-class.sh
    source "$SHIP_CLASS_LIB"
    { git diff --name-only HEAD; git diff --cached --name-only; } | review_path_decision
else
    echo "REVIEW_PATH=full"
    echo "REVIEW_PATH_REASON=cannot resolve lib-ship-class.sh at ${SHIP_CLASS_LIB} — failing closed rather than shortcutting an unclassified diff"
fi
```

**Review by risk (trial):** during the configured two-week window starting on the Pacific merge date, also run `{ git diff --no-renames --name-only HEAD; git diff --no-renames --cached --name-only; git ls-files --others --exclude-standard; } | python3 "${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/review_policy.py" decide`. It prints `skip`, `one-round` or `full`; any failure to run it means `full`. It changes how many cross-lab rounds a change gets, never whether `REVIEW_PATH=full` applies to a ship-class diff here.

If the trial refuses another round, escalate to the review authority and record the decision. After approval, CLAVAIN_REVIEW_POLICY=off restores the baseline for one dispatch; the cumulative failure cap and signed decision requirements still apply. The refusal writes the private round-limit summary.

**Small change shortcut:** If `DIFF_LINES < 20` and `CHANGED_FILES == 1` **and the block above printed `REVIEW_PATH=shortcut-eligible`**, resolve `fd-quality` through B2 in shadow mode, then run only that single fd-quality agent directly (Task tool, `subagent_type: "interflux:review:fd-quality"`, `model: "${FD_QUALITY_MODEL}"`). Include the diff in the prompt. Skip Phases 2-3. After agent returns, jump to Phase 4.

**`REVIEW_PATH=full` overrides the size test.** A ship-class diff takes the full path however small it is — one line touching one hook script still runs Phases 2-3, because `fd-safety` is a mandatory reviewer for those surfaces and the shortcut is the one route that skips it. Do not shortcut on the grounds that the change looks trivial; that is the case the rule exists for.

```bash
ROUTING_LIB="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/lib-routing.sh"
if [[ -f "$ROUTING_LIB" ]]; then
    # Caller-local shadow rollout: observe B2 decisions without changing the
    # global routing.yaml default for other surfaces.
    source "$ROUTING_LIB"
    declare -F _routing_load_cache >/dev/null && _routing_load_cache
    _ROUTING_CX_MODE="${CLAVAIN_QG_COMPLEXITY_MODE:-shadow}"
    FD_QUALITY_ROUTE=$(routing_resolve_agents --phase "quality-gates" --agents "fd-quality" --prompt-tokens "$REVIEW_TOKENS" --file-count "$CHANGED_FILES" --reasoning-depth "$REVIEW_DEPTH") || FD_QUALITY_ROUTE="{}"
    FD_QUALITY_MODEL=$(printf '%s' "$FD_QUALITY_ROUTE" | jq -r '."fd-quality" // "sonnet"' 2>/dev/null || echo sonnet)
else
    FD_QUALITY_MODEL="sonnet"
fi
```

Otherwise, prepare the diff file for flux-drive:

```bash
TS=$(date +%s)
DIFF_PATH="/tmp/qg-diff-${TS}.txt"
git diff HEAD > "$DIFF_PATH"
git diff --cached >> "$DIFF_PATH"
```

## Phase 2: Dispatch Review

Delegate agent selection, dispatch, and synthesis to flux-drive. flux-drive owns the triage algorithm, project agents, routing overrides, domain scoring, and content slicing.

`/interflux:flux-drive $DIFF_PATH --phase=quality-gates`

flux-drive will:
1. Detect `INPUT_TYPE = diff` from the file content
2. Run its full triage (scoring, project agents, routing overrides, domain detection)
3. Dispatch agents in stages
4. Synthesize findings via intersynth

**Capture flux-drive's outcome.** After flux-drive returns, record whether it
completed successfully into `FLUX_DRIVE_STATUS` (export it) so the gate guard
below can fail closed on error. Set `FLUX_DRIVE_STATUS=0` only if flux-drive ran
to completion and reported success; set it to a non-zero value (e.g. `1`) if
flux-drive errored, timed out, was interrupted, or produced no synthesis. Do NOT
default it to `0` — absence of a clear success signal is a failure.

```bash
export FLUX_DRIVE_STATUS="${FLUX_DRIVE_STATUS:-1}"
```

Log-only delegation shadow (silent, detached, a no-op unless `flux_triage` is `shadow`; it never changes the gate). The delegation above is fixed, so the native choice is that label. Carry the actual `DIFF_LINES`, `CHANGED_FILES` and `FLUX_DRIVE_STATUS` values from earlier shell blocks. Resolve the selected installation root as documented in `docs/reference/delegation-shadow.md`; the mode switch reads that root's `config/routing.yaml`. Leave `SHADOW_DECISION_TOKENS` unset unless you counted the main thread's own decision tokens (not diff or executor tokens).

```bash
SHADOW_CHOICE=delegate_flux_drive
SHADOW_OUTCOME=""
case "${FLUX_DRIVE_STATUS:-}" in
    0) SHADOW_OUTCOME=success ;;
    [1-9]*) SHADOW_OUTCOME=failure ;;
esac
SHADOW_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}"
if [ -n "$SHADOW_ROOT" ]; then
python3 "$SHADOW_ROOT/scripts/clavain_selector/delegation_shadow.py" --site quality-gates --native "$SHADOW_CHOICE" --candidate "delegate_flux_drive=Delegate agent triage, dispatch and synthesis to flux-drive" --candidate "main_thread_review=Main thread selects and runs review agents itself" --state "diff_lines=${DIFF_LINES:-}" --state "changed_files=${CHANGED_FILES:-}" --main-thread-tokens "${SHADOW_DECISION_TOKENS:-}" --native-outcome "$SHADOW_OUTCOME" >/dev/null 2>&1 || true
fi
```

After flux-drive completes, its output directory contains `synthesis.md` and per-agent findings.

Locate the synthesis:
```bash
# flux-drive writes to docs/research/flux-drive/{INPUT_STEM}/
DIFF_STEM=$(basename "$DIFF_PATH" .txt)
FLUX_OUTPUT_DIR="${PROJECT_ROOT}/docs/research/flux-drive/${DIFF_STEM}"
# Copy synthesis to quality-gates canonical location
OUTPUT_DIR="${PROJECT_ROOT}/.clavain/quality-gates"
mkdir -p "$OUTPUT_DIR"
cp "$FLUX_OUTPUT_DIR/synthesis.md" "$OUTPUT_DIR/synthesis.md" 2>/dev/null || true
cp "$FLUX_OUTPUT_DIR/synthesis.json" "$OUTPUT_DIR/synthesis.json" 2>/dev/null || true
```

**Fail-closed guard.** Before any gate decision, verify a *fresh* review actually
landed. The `|| true` above never aborts on a missing source, so this guard is the
single source of fail-closed truth: if flux-drive errored, or the synthesis is
absent or stale (left over from a prior run), block shipping rather than passing
unreviewed code.

```bash
SYNTH_MD="$OUTPUT_DIR/synthesis.md"
SYNTH_JSON="$OUTPUT_DIR/synthesis.json"
if [[ "${FLUX_DRIVE_STATUS:-1}" -ne 0 ]]; then
    echo "quality-gates: flux-drive did not complete (status=${FLUX_DRIVE_STATUS:-unset}); no fresh review produced. Gate FAILS CLOSED (blocking shipping). Re-run /clavain:quality-gates after fixing flux-drive." >&2
    exit 1
fi
if [[ ! -f "$SYNTH_MD" || ! -f "$SYNTH_JSON" ]]; then
    echo "quality-gates: review synthesis missing ($SYNTH_MD / $SYNTH_JSON). flux-drive produced no output. Gate FAILS CLOSED (blocking shipping). Re-run /clavain:quality-gates." >&2
    exit 1
fi
if [[ "$SYNTH_MD" -ot "$DIFF_PATH" || "$SYNTH_JSON" -ot "$DIFF_PATH" ]]; then
    echo "quality-gates: review synthesis is STALE (older than the diff under review); it was not regenerated this run. Gate FAILS CLOSED (blocking shipping). Re-run /clavain:quality-gates." >&2
    exit 1
fi

# Ship-class fd-safety enforcement (fail-closed). Ship-class surfaces — plugin
# manifests, MCP configs, hook scripts, interlock/authorization/capability
# files, signing-key paths, shell-out paths — execute or gate platform code, so
# an unreviewed change is an RCE / supply-chain risk. When the diff touches any
# of them, fd-safety is a MANDATORY reviewer (see interflux SKILL.md Step 1.2a)
# and must have run THIS pass: its findings file must exist and be fresh. The
# synthesis gate (Phase 3b) still decides pass/fail on the findings; this guard
# only enforces that the mandatory reviewer actually ran. Mirrors the synthesis
# freshness guard above. Override: CLAVAIN_SKIP_SECURITY='reason'.
# One definition, shared with the Phase 1 eligibility decision above. A second
# inline copy is how the two answers drift apart.
SHIP_CLASS_LIB="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/lib-ship-class.sh"
if [[ -r "$SHIP_CLASS_LIB" ]]; then
    # shellcheck source=scripts/lib-ship-class.sh
    source "$SHIP_CLASS_LIB"
    SHIP_CLASS_RE="$CLAVAIN_SHIP_CLASS_RE"
else
    echo "quality-gates: cannot resolve lib-ship-class.sh at ${SHIP_CLASS_LIB}; cannot classify the diff. Gate FAILS CLOSED." >&2
    exit 1
fi
changed_files=$(grep -E '^\+\+\+ b/' "$DIFF_PATH" 2>/dev/null | sed 's|^+++ b/||')
if printf '%s\n' "$changed_files" | grep -Eq "$SHIP_CLASS_RE"; then
    if [[ -n "${CLAVAIN_SKIP_SECURITY:-}" ]]; then
        echo "quality-gates: [WARNING] ship-class diff detected; fd-safety enforcement bypassed via CLAVAIN_SKIP_SECURITY='${CLAVAIN_SKIP_SECURITY}'. Recording the bypass as interspect evidence." >&2
        # Reuse Phase 3a's interspect verdict loop: drop a SKIPPED verdict that
        # the loop will record. Keeps the bypass auditable without re-sourcing
        # lib-interspect here.
        mkdir -p .clavain/verdicts 2>/dev/null || true
        printf '{"agent":"fd-safety","status":"SKIPPED_SHIP_CLASS","findings_count":0,"model":"none","reason":"%s","ts":"%s"}\n' \
            "${CLAVAIN_SKIP_SECURITY//\"/\'}" "$(date -u +%FT%TZ)" \
            > .clavain/verdicts/fd-safety.json 2>/dev/null || true
    else
        FD_SAFETY_MD="$OUTPUT_DIR/fd-safety.md"
        if [[ ! -f "$FD_SAFETY_MD" ]]; then
            echo "quality-gates: ship-class diff (plugin/MCP/hooks/interlock/keys/shell-out) requires fd-safety review, but fd-safety did not run ($FD_SAFETY_MD missing). fd-safety is MANDATORY for ship-class diffs. Gate FAILS CLOSED. Re-run /clavain:quality-gates, or set CLAVAIN_SKIP_SECURITY='reason' to override." >&2
            exit 1
        fi
        if [[ "$FD_SAFETY_MD" -ot "$DIFF_PATH" ]]; then
            echo "quality-gates: ship-class diff — fd-safety findings are STALE (older than the diff under review). Gate FAILS CLOSED. Re-run /clavain:quality-gates." >&2
            exit 1
        fi
    fi
fi
```

## Phase 2b: Plan Conformance (acceptance criteria)

If the bead has a sealed acceptance-criteria artifact, validate execution against it — the validator judges ONLY the named criteria, never its own preferences (capability-routing doctrine Rule 3).

```bash
criteria_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "acceptance-criteria" 2>/dev/null) || criteria_path=""
if [[ -n "$criteria_path" && -f "$criteria_path" ]]; then
  # Tamper check first (fc5.3): a criteria file modified after sealing FAILS the gate outright.
  if ! clavain-cli verify-seal "$criteria_path"; then
    echo "GATE FAIL: acceptance-criteria seal mismatch — criteria were modified after sealing" >&2
    # write a FAILED plan-conformance verdict and skip the validator dispatch
  fi
fi
```

When the seal is intact, resolve and dispatch ONE `validation` role with the
actual executor identity and the plan's decision context. Use the selected
Clavain policy and packaged `dispatch.sh --role validation --producer-identity
"$EXECUTOR_MODEL"`. Preserve the returned backend/model/effort and all stricter
review gates. Missing independent access blocks validation. Set `VALIDATOR_MODEL`
and `VALIDATOR_POLICY_HASH` from the actual completed dispatch receipt. Use this
prompt, substituting the criteria file content:

> You are a plan-conformance validator. Judge the working tree ONLY against these acceptance criteria — no other opinions, no scope expansion. For each numbered criterion: if it carries a fenced `check` block, run that command and let its exit code decide; otherwise verify the stated outcome directly (read files, run greps). Return a markdown table: `criterion | pass/fail | evidence (one line)`, then a final line `CONFORMANCE: PASS` (all pass) or `CONFORMANCE: FAIL` (any fail).

Persist the results (f-035 — Phase 4's source of record) and the verdict:

```bash
results_path="${criteria_path%.criteria.md}.criteria-results.md"
# (write the validator's table + CONFORMANCE line to $results_path)
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "criteria-results" "$results_path" 2>/dev/null || true

conf_status="CLEAN"; conf_findings=0
grep -q 'CONFORMANCE: FAIL' "$results_path" && { conf_status="NEEDS_ATTENTION"; conf_findings=$(grep -c '| *fail' "$results_path" || echo 1); }
mkdir -p .clavain/verdicts
conf_head_sha=$(git rev-parse HEAD 2>/dev/null || echo "")
jq -n --arg s "$conf_status" --argjson f "$conf_findings" --arg d "$results_path" --arg vm "${VALIDATOR_MODEL:-}" --arg ph "${VALIDATOR_POLICY_HASH:-}" --arg h "$conf_head_sha" \
  '(($vm|test("\\S")) and ($ph|test("\\S"))) as $identified |
   (if $identified then $s else "UNKNOWN" end) as $status |
   {type:"plan-conformance", status:$status, model:$vm, policy_hash:$ph, tokens_spent:null, files_changed:0, findings_count:$f, summary:("plan conformance: " + $status), detail_path:$d, timestamp:(now|todate), session_id:(env.CLAUDE_SESSION_ID // "unknown")}
   + (if ($h | length) > 0 then {git_sha:$h} else {} end)' \
  > .clavain/verdicts/plan-conformance.json
```

A `NEEDS_ATTENTION` plan-conformance verdict fails the gate exactly like any other agent verdict (Phase 3 already aggregates `.clavain/verdicts/*.json`). If no acceptance-criteria artifact exists, skip this phase silently (pre-fc5.3 beads).

**Record the plan→execution outcome** (fc5.4 — the doctrine's Rule-7 metric; silent on error):

```bash
_il="${INTERSPECT_LIB:-$(git rev-parse --show-toplevel 2>/dev/null)/interverse/interspect/hooks/lib-interspect.sh}"
if [[ -f "$_il" ]]; then
  source "$_il"
  _interspect_ensure_db 2>/dev/null || true
  _author=$(bd state "$CLAVAIN_BEAD_ID" plan_author_model 2>/dev/null | tr -d '[:space:]') || _author=""
  [[ -z "$_author" || "$_author" == *"(no"* ]] && _author="unknown"
  _executor="${CLAUDE_MODEL:-${ANTHROPIC_MODEL:-unknown}}"
  _crit_total=$(grep -cE '^\| *[0-9]' "$results_path" 2>/dev/null || echo 0)
  _crit_failed=$(grep -cE '\| *fail' "$results_path" 2>/dev/null || echo 0)
  _esc=0
  if command -v ic >/dev/null 2>&1 && [[ -n "${CLAVAIN_BEAD_ID:-}" ]]; then
    _chain=$(ic state get "dispatch.chain.${CLAVAIN_BEAD_ID}" escalation 2>/dev/null) || _chain=""
    [[ -n "$_chain" ]] && _esc=$(printf '%s' "$_chain" | jq -r '.escalations // 0' 2>/dev/null || echo 0)
  fi
  _src=$(_interspect_classify_session_source "$CLAVAIN_BEAD_ID" 2>/dev/null) || _src="normal"
  _ctx=$(jq -nc --arg a "$_author" --arg e "$_executor" --arg v "${VALIDATOR_MODEL:-}" --arg ph "${VALIDATOR_POLICY_HASH:-}" \
    --argjson ct "${_crit_total:-0}" --argjson cf "${_crit_failed:-0}" --argjson esc "${_esc:-0}" \
    --arg src "$_src" --arg bead "$CLAVAIN_BEAD_ID" --arg cp "${criteria_path:-}" \
    '(($v|test("\\S")) and ($ph|test("\\S"))) as $identified |
     {author_model:$a, executor_model:$e, validator_model:$v, policy_hash:$ph, criteria_total:$ct, criteria_failed:$cf, pass:($identified and $cf==0 and $ct>0), escalation_count:$esc, session_source:$src, bead:$bead, criteria_path:$cp}')
  _interspect_insert_evidence "${CLAUDE_SESSION_ID:-unknown}" "quality-gates" "plan_execution_outcome" "" "$_ctx" 2>/dev/null || true
fi
```

The results and criteria paths are in scope from Phase 2b. Validator identity and policy hash come from the completed dispatch receipt; unresolved identity or unrun verification cannot produce a passing calibration outcome.

## Phase 3: Gate Decision

### 3a0: Compute Grounding (before recording, so the verdict reaches interspect this run)

```bash
BEAD_ID="${CLAVAIN_BEAD_ID:-}"
GROUNDED=""
HEAD_SHA=$(git rev-parse HEAD 2>/dev/null) || HEAD_SHA=""
if [[ -n "$BEAD_ID" ]]; then
    TEST_SHA=$(clavain-cli get-artifact "$BEAD_ID" "test-pass-sha" 2>/dev/null) || TEST_SHA=""
    [[ -n "$TEST_SHA" && "$TEST_SHA" == "$HEAD_SHA" ]] && GROUNDED="test-pass-sha@HEAD"
fi
if [[ -z "$GROUNDED" && -n "${results_path:-}" && -f "${results_path:-/nonexistent}" ]] \
   && grep -q 'CONFORMANCE: PASS' "$results_path" 2>/dev/null \
   && [[ ! "$results_path" -ot "$DIFF_PATH" ]]; then
    GROUNDED="criteria-results"
fi
if [[ -z "$GROUNDED" ]]; then
    mkdir -p .clavain/verdicts
    jq -n --arg h "${HEAD_SHA:-unknown}" \
      '{type:"grounding", status:"NEEDS_VERIFICATION", verification_state:"UNVERIFIABLE", model:"none", findings_count:0, summary:"review verdict has no corroborating signal: no test-pass-sha at HEAD, no fresh criteria-results", head_sha:$h, timestamp:(now|todate)}' \
      > .clavain/verdicts/grounding.json
else
    rm -f .clavain/verdicts/grounding.json
fi
```

### 3a0b: Finalize & Bind Verdicts (fail-closed, before recording)

```bash
# Bind all verdicts produced by this quality-gates invocation (including verdicts
# emitted by external plugins such as intersynth and grounding.json from 3a0) to
# live HEAD and the active single-use invocation ID so Step 7 can verify commit,
# invocation, and exact verdict-set completeness fail-closed.
HEAD_SHA=$(git rev-parse --verify HEAD 2>/dev/null) || {
    echo "quality-gates: unable to resolve git HEAD for verdict finalization. Gate FAILS CLOSED." >&2
    exit 1
}
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"
if ! verdict_finalize_invocation "$HEAD_SHA" >/dev/null; then
    echo "quality-gates: failed to finalize review verdicts (active unconsumed invocation from verdict_begin_invocation required). Gate FAILS CLOSED." >&2
    exit 1
fi
```

### 3a: Record Verdicts to Interspect (silent, fail-open)

```bash
if source "${CLAUDE_PLUGIN_ROOT}/hooks/lib.sh" 2>/dev/null; then
    interspect_root=$(_discover_interspect_plugin 2>/dev/null) || interspect_root=""
    if [[ -n "$interspect_root" ]]; then
        source "${interspect_root}/hooks/lib-interspect.sh"
        SESSION_ID=$(cat /tmp/interstat-session-id 2>/dev/null || echo "unknown")
        for verdict_file in .clavain/verdicts/*.json; do
            [[ -f "$verdict_file" ]] || continue
            agent=$(basename "$verdict_file" .json)
            status=$(jq -r '.status // "UNKNOWN"' "$verdict_file")
            findings=$(jq -r '.findings_count // 0' "$verdict_file")
            model=$(jq -r '.model // "unknown"' "$verdict_file")
            phase=$(jq -r '.phase // env.CLAVAIN_PHASE // env.CLAVAIN_CURRENT_PHASE // "quality-gates"' "$verdict_file")
            _interspect_record_verdict "$SESSION_ID" "$agent" "$status" "$findings" "$model" "$phase" 2>/dev/null || true
        done
    fi
fi
```

### 3b: Ground the Verdict, Then Enforce Gate + Record Phase

Read `{OUTPUT_DIR}/synthesis.md` and present to user (~30-50 lines).

**Grounding check.** A review synthesis is opinion — informed,
multi-agent, and still generated by models reading a diff. "Run after tests
pass" in the Notes is an instruction to an agent, not a signal this gate ever
checked, and self-assessed cleanliness collapses under exactly the workloads
that matter (Kambhampati/Stechly). So a CLEAN synthesis only counts as *clean*
when corroborated by one of two concrete signals that already exist:

- `test-pass-sha` equal to current HEAD — the sprint test phase's durable
  artifact (same freshness rule `landing-a-change` applies: a sha that predates
  HEAD proves nothing about HEAD);
- fresh `criteria-results` with `CONFORMANCE: PASS` from Phase 2b — exit codes
  of the criteria's own check blocks.

Neither present → the verdict is **NEEDS_VERIFICATION** (the 9lp.35
VerificationStep vocabulary: UNVERIFIABLE is not success), the phase does NOT
advance, and the fix is stated: run the project's test suite; on pass, record
`test-pass-sha` and re-enter this phase. Findings-bearing synthesis is
unaffected — this only stops an *uncorroborated clean* from wearing the same
label as a corroborated one.

`$GROUNDED` is in scope from Phase 3a0.

```bash
REVIEW_EXIT_NATIVE=continue
if [[ -z "$GROUNDED" ]]; then
    echo "quality-gates: NEEDS_VERIFICATION — the review synthesis stands, but no concrete signal corroborates it (test-pass-sha absent or stale vs HEAD; no fresh CONFORMANCE: PASS). Run the test suite; on pass: clavain-cli set-artifact \"$BEAD_ID\" test-pass-sha \"\$(git rev-parse HEAD)\" and re-enter Phase 3b. Not advancing phase." >&2
fi

if [[ -n "$BEAD_ID" ]]; then
    clavain-cli set-artifact "$BEAD_ID" "quality-verdict" "${OUTPUT_DIR}/synthesis.md" 2>/dev/null || true
    if [[ -z "$GROUNDED" ]]; then
        : # NEEDS_VERIFICATION recorded above; no gate, no phase advance.
    elif ! clavain-cli enforce-gate "$BEAD_ID" "shipping" ""; then
        echo "Gate blocked: review findings stale or pre-conditions not met. Re-run /clavain:quality-gates, or set CLAVAIN_SKIP_GATE='reason' to override." >&2
    else
        clavain-cli advance-phase "$BEAD_ID" "shipping" "Quality gates passed (grounded: ${GROUNDED})" "" && REVIEW_EXIT_NATIVE=exit
    fi
fi
```

After choosing the native gate result, record a LOG-ONLY early-exit observation.
The native block above sets `REVIEW_EXIT_NATIVE=exit` only after a successful
phase advance; grounding, gate or advance failures keep it `continue`. Keep the same
`REVIEW_EXIT_LOOP_ID` for all rounds of this change. Missing IDs skip observation.
This callback never changes a gate or excuses a required review round.

```bash
if [[ -n "${REVIEW_EXIT_LOOP_ID:-${CLAVAIN_BEAD_ID:-}}" && -n "${REVIEW_EXIT_NATIVE:-}" ]]; then
  REVIEW_EXIT_VERDICT_ARGS=()
  for verdict_file in "${REVIEW_EXIT_VERDICT_FILES[@]}"; do
    REVIEW_EXIT_VERDICT_ARGS+=(--verdict-file "$verdict_file")
  done
  ( python3 "${CLAUDE_PLUGIN_ROOT}/scripts/review_exit_shadow.py" \
      --project "$PWD" --loop "${REVIEW_EXIT_LOOP_ID:-$CLAVAIN_BEAD_ID}" \
      --native "$REVIEW_EXIT_NATIVE" "${REVIEW_EXIT_VERDICT_ARGS[@]}" \
      </dev/null >/dev/null 2>&1 & ) || true
fi
```

No bead in context: the same distinction still applies to what you *report* —
present the synthesis as "clean, corroborated by <signal>" only when a signal
from the list above exists; otherwise say "review clean, NEEDS_VERIFICATION —
no test evidence at HEAD". Run the suite before claiming the second half.

Do NOT set phase on FAIL — work needs fixing first.

## Phase 4: File Findings as Beads (optional, Terminal)

This is the **final phase**. After this, quality gates is complete. Do NOT add further phases — resolution and shipping are the sprint orchestrator's domain.

If `.beads/` initialized, ask: "File review findings as beads issues? (recommended for >3 findings)"

If yes: `bd create --title="[quality-gates] <finding>" --type=bug --priority=3` — group related findings where appropriate.

Do NOT display additional unchecked phases or pending steps after this phase.

## Notes

- Run after tests pass. Quality gates complement testing, not replace it.
- P1 findings block shipping — present prominently, ensure resolution.
- Agent selection, dispatch, and synthesis are flux-drive's responsibility — quality-gates does not select agents.
