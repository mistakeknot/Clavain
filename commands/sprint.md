---
name: sprint
description: Phase sequencer — brainstorm, strategize, plan, execute, review, ship. Use /route for smart dispatch.
argument-hint: "[feature description or --from-step <step>]"
---

# Sprint — Phase Sequencer

Runs the full 10-phase lifecycle from brainstorm to ship. Normally invoked via `/route`. `CLAVAIN_BEAD_ID` set by caller; if unset, runs without bead tracking.

The sprint **is** one full turn of the OODARC loop (Observe · Orient · Decide · Act · Reflect · Compound) at the per-sprint timescale — each step below is annotated with the leg it performs. Reflect+Compound (Step 9) is what closes the loop: it writes outcomes back so the next sprint's Orient starts smarter. See `PHILOSOPHY.md` § The OODARC Lens.

- `--from-step <n>`: jump to step name (brainstorm, strategy, plan, plan-review, execute, test, quality-gates, resolve, reflect, ship)
- Otherwise: `$ARGUMENTS` is feature description for Step 1

## Before Starting — Work Discovery

If invoked directly (not via `/route`) with no arguments (`$ARGUMENTS` is empty or whitespace-only):

1. Run the work discovery scanner:
   ```bash
   export DISCOVERY_PROJECT_DIR="."; export DISCOVERY_LANE="${DISCOVERY_LANE:-}"; source "$CLAUDE_PLUGIN_ROOT/hooks/lib-discovery.sh" && discovery_scan_beads
   ```

2. Parse the output:
   - `DISCOVERY_UNAVAILABLE` -> skip discovery, proceed to Step 1 (bd not installed, or interphase companion plugin not present)
   - `DISCOVERY_ERROR` -> skip discovery, proceed to Step 1 (bd query failed)
   - `[]` -> no open beads, proceed to Step 1
   - JSON array -> present options (continue to step 3)

3. Present the top results via **AskUserQuestion**:
   - **First option (recommended):** Top-ranked bead. Label format: `"<Action> <bead-id> — <title> (P<priority>)"`. Add `", stale"` if stale is true. Mark as `(Recommended)`.
   - **Options 2-3:** Next highest-ranked beads, same label format.
   - **Second-to-last option:** `"Start fresh brainstorm"` — proceeds to Step 1 below.
   - **Last option:** `"Show full backlog"` — runs `/clavain:sprint-status`.
   - Action verbs: continue -> "Continue", execute -> "Execute plan for", plan -> "Plan", strategize -> "Strategize", brainstorm -> "Brainstorm"

4. Based on selection, route to the appropriate step or command, then **stop** — do not fall through to Step 1.

If invoked WITH arguments (`$ARGUMENTS` is not empty), or invoked via `/route` (which performs its own richer discovery scan in Step 3), skip this section and proceed directly to Step 1.


<BEHAVIORAL-RULES>
Non-negotiable:
1. Execute steps in order — no skipping, reordering, or parallelizing unless a step explicitly allows it.
2. Write artifacts to disk (docs/, .clavain/); later steps read files, not conversation context.
3. Stop at checkpoints/gates for user approval — never auto-approve (unless autonomy tier allows).
4. Halt on failure — report what failed, what succeeded, what user can do. No silent retry or skip.
5. Local subagents (Task tool) by default — external agents (Codex, interserve) require explicit opt-in.
6. Never call EnterPlanMode — plan was created before this runs. Scope changes → stop and ask.
7. Decision emission (fail-open): whenever a gate ratifies a real choice — plan approved over a considered alternative, a pivot/descope at plan-review, a quality-gate override with rationale — and the `canongraph` MCP tools are available, `resolve`+`ingest` a `decision` entity (title, rationale, decided_on) with `made_by`/`concerns_*` edges and `decided_in` → the active `ic` run. At the moment of the call, not at handoff. Skip silently when tools are absent or errors occur; never block a gate on it. Policy: `~/projects/Sylveste/ops/canongraph/memory-lanes.md`.
7. **Exactly 10 steps.** Do NOT invent, rename, or append steps beyond the 10 defined below.
</BEHAVIORAL-RULES>

## Progress Tracking

Display this checklist after bootstrap and update after each step. Use exact step names.

```
Sprint Progress (<CLAVAIN_BEAD_ID>):   # each step is one leg of the OODARC loop
- [ ] Step 1:  Brainstorm      (Observe)
- [ ] Step 2:  Strategy        (Orient)
- [ ] Step 3:  Write Plan      (Decide)
- [ ] Step 4:  Plan Review     (Validate — decision gate)
- [ ] Step 5:  Execute         (Act)
- [ ] Step 6:  Test & Verify   (Observe — execution signals)
- [ ] Step 7:  Quality Gates   (Observe — review signals)
- [ ] Step 8:  Resolve         (Act — corrective)
- [ ] Step 9:  Reflect         (Reflect + Compound)
- [ ] Step 10: Ship            (Terminal — commit to trunk)
```

Mark each `[x]` as completed. Append artifact path: `✓ docs/plans/...`. After Step 10, sprint is **done** — no further steps exist.

## Environment Bootstrap + Status

```bash
clavain-cli sprint-init "$CLAVAIN_BEAD_ID"
```

This single call validates the bead, reads complexity/phase/budget, registers interstat session attribution, and outputs a formatted status banner. No additional bootstrap commands needed.

**Surface recent learnings:**
```bash
recent_learnings=$(clavain-cli recent-reflect-learnings "$CLAVAIN_BEAD_ID" 3 2>/dev/null) || recent_learnings=""
if [[ -n "$recent_learnings" ]]; then
    printf 'Past learnings that influenced this sprint:\n%s\n' "$recent_learnings"
fi
```

Read the complexity from the banner output to decide routing and autonomy tier.

## Autonomy Tiers

Determine the autonomy tier from complexity (or `--autonomy=<1|2|3>` override, or `bd state "$CLAVAIN_BEAD_ID" autonomy_tier`):

| Tier | Complexity | Behavior |
|------|-----------|----------|
| **1** | C1-C2 | **Full auto.** All three flux-drive reviews run. Auto-approve all reviews if no P0/P1, auto-advance all steps. Only gate: quality-gates FAIL pauses. |
| **2** | C3 | **Two checkpoints.** All three flux-drive reviews run. Auto-approve brainstorm/strategy reviews if no P0/P1. Pause after plan review for user confirmation. Auto-advance execute → ship. |
| **3** | C4-C5 | **Interactive.** All three flux-drive reviews run. All AskUserQuestion checkpoints active at all three review gates. |

```bash
autonomy_override=$(bd state "$CLAVAIN_BEAD_ID" autonomy_tier 2>/dev/null) || autonomy_override=""
if [[ -n "$autonomy_override" && "$autonomy_override" =~ ^[123]$ ]]; then
    autonomy_tier="$autonomy_override"
elif [[ "$complexity" -le 2 ]]; then
    autonomy_tier=1
elif [[ "$complexity" -eq 3 ]]; then
    autonomy_tier=2
else
    autonomy_tier=3
fi
```

Display: `Autonomy: Tier $autonomy_tier`. Pass tier to sub-commands via `CLAVAIN_AUTONOMY_TIER=$autonomy_tier`.

**Tier 1 routing:** Skip brainstorm (Phase 0 detects clear requirements → jump to Step 3). All flux-drive reviews still run — auto-approve if no P0/P1. If brainstorm is needed (ambiguous), escalate to Tier 2.

**Tier 2 routing:** Standard workflow. All three flux-drive reviews run. Auto-approve brainstorm/strategy reviews if no P0/P1. Pause after plan review (Step 4) for user confirmation. Auto-advance execute → ship.

**Tier 3 routing:** Full workflow with all three review gates interactive (AskUserQuestion at each).

**Note:** All tiers run all reviews unconditionally until calibration fires. Each review records a `review_phase_outcome` event to interspect (phase, complexity, severity counts, agent count). When >= 20 events per phase exist, `_interspect_auto_calibrate` writes `review-phase-calibration.yaml` with per-(phase,complexity) actions (`skip`/`lighten`/`full`, keyed on the measured P0/P1 rate). Before each ceremonial review (brainstorm 1b, strategy 2b, plan 4b), the flow consults this calibration via `clavain-cli review-calibration <phase> <complexity>` and skips or lightens accordingly. The reader fails **safe**: an absent file, a missing entry, or any read error yields `full`, so a review is never silently skipped without positive calibration evidence. The live P0/P1-severity stop is always retained regardless of calibration.

`--from-step` always overrides complexity routing. `--autonomy=<tier>` overrides tier. `bd set-state <bead> manual_pause true` forces pause at next checkpoint regardless of tier.

## Checkpointing

After each step: `clavain-cli checkpoint-write "$CLAVAIN_BEAD_ID" "<phase>" "<step_name>" "<plan_path>"`

Resume protocol:
1. `checkpoint_read` → validate git SHA (`checkpoint_validate`, warn not block) → `checkpoint_completed_steps`
2. Display: `Resuming from step <next>. Completed: [<steps>]`
3. Skip completed steps; load verdicts from `.clavain/verdicts/` if present

On Step 10 completion: `clavain-cli checkpoint-clear`

## Auto-Advance

Between steps, if `$(bd state "$CLAVAIN_BEAD_ID" sprint)` == `"true"`:
```bash
pause_reason=$(clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "<current_phase>" "<artifact_path>")
```
On non-zero exit, parse `reason_type="${pause_reason%%|*}"`:
- `gate_blocked` → AskUserQuestion: Fix issues / Skip gate / Stop sprint
- `manual_pause` → AskUserQuestion: Continue / Stop
- `stale_phase` → re-read state, route to new phase via `clavain-cli sprint-next-step`
- `budget_exceeded` → AskUserQuestion: Continue (override) / Stop / Adjust budget
- `strategic_contradiction` → AskUserQuestion: Revise plan to align / Update lane intent / Override and continue / Stop sprint. Display the contradiction reason and the lane's strategic_intent for context.

Display at each advance: `Phase: <current> → <next> (auto-advancing)`. No "what next?" prompts unless pause triggered, step fails, or tier requires a checkpoint at this step.

**Tier-aware checkpoints:** All tiers run all three flux-drive reviews. Tier 1 auto-approves all reviews if no P0/P1, pauses only on `gate_blocked` (quality-gates FAIL). Tier 2 auto-approves brainstorm/strategy reviews (Steps 1b, 2b) if no P0/P1, pauses after plan review (Step 4). Tier 3 preserves all AskUserQuestion calls at all three review gates.

## Phase Tracking

After each step (silent, skip on error):
```bash
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "<artifact_type>" "<artifact_path>"
clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "<current_phase>" || echo "WARNING: phase advance failed (artifact was recorded)" >&2
```
Artifact is always recorded even if advance fails. This is intentional — artifacts provide audit trail regardless of phase state. If advance fails, log the warning but do not halt the sprint.

Pass artifact path when one exists; empty string otherwise (quality-gates, ship).

### Provenance Recording (rsj.1.7)

After each artifact write, record its provenance vector via `bd set-state "$CLAVAIN_BEAD_ID" "provenance_<type>=<json>"`. JSON has: session, bead, step, inputs (comma-separated artifact types consumed), output (path), ts (epoch).

**Input map:** brainstorm→"", brainstorm-review→"brainstorm", strategy→"brainstorm", strategy-review→"prd", plan→"brainstorm,prd", review→"plan", execute→"plan", test→"", quality→"test-pass-sha", ship→"test-pass-sha".

---

## Step 1: Brainstorm (OODARC: Observe)

### 1a: Generate brainstorm

`/clavain:brainstorm $ARGUMENTS`

After doc created: set `phase=brainstorm`; `clavain-cli record-cost-estimate "$CLAVAIN_BEAD_ID" "brainstorm" 2>/dev/null || true`

### 1b: Review brainstorm

**Auto-run — no AskUserQuestion before starting.**

```bash
brainstorm_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "brainstorm" 2>/dev/null) || brainstorm_path=""
```

If `brainstorm_path` is empty or file missing, skip review (brainstorm may not have produced an artifact for trivial features).

**Calibration check (before running the review):**
```bash
review_action=$(clavain-cli review-calibration brainstorm "$complexity" 2>/dev/null) || review_action="full"
```
- `skip` → record the `brainstorm-reviewed` phase and proceed to Step 2 without running flux-review (the measured P0/P1 rate for this phase+complexity is below threshold). Still record a `review_phase_outcome` event with zero findings so calibration keeps tracking.
- `lighten` → run the review with a reduced agent budget (`--quality=fast`) instead of the full multi-track pass.
- `full` (default, and whenever the read fails) → run the review as written below.

Budget context:
```bash
remaining=$(clavain-cli sprint-budget-remaining "$CLAVAIN_BEAD_ID")
[[ "$remaining" -gt 0 ]] && export FLUX_BUDGET_REMAINING="$remaining"
```

Display running cost (silent on failure, applies to all subsequent budget context blocks too):
```bash
_interstat_cost_script="${INTERSTAT_ROOT:-$HOME/projects/Sylveste/interverse/interstat}/scripts/cost-query.sh"
if [[ -f "$_interstat_cost_script" ]]; then
    _scj=$(bash "$_interstat_cost_script" session-cost 2>/dev/null) || _scj=""
    [[ -n "$_scj" ]] && echo "Session cost so far: \$$(echo "$_scj" | jq -r '.[0].cost_usd // "?"' 2>/dev/null) USD"
fi
```

`/interflux:flux-review $brainstorm_path --quality=balanced` — multi-track deep review (4 tracks for brainstorms: adjacent + orthogonal + distant + esoteric). The brainstorm sets the direction for everything downstream — catching scope creep, missing constraints, implicit assumptions, and blind spots here prevents compounding errors in the PRD and plan.

### 1c: Tier-aware checkpoint

- **Tier 1:** Auto-approve if no P0/P1 findings. Proceed to Step 2 immediately.
- **Tier 2:** Auto-approve if no P0/P1 findings. Proceed to Step 2 immediately.
- **Tier 3:** AskUserQuestion with findings. Wait for explicit approval.

After passing: set `phase=brainstorm-reviewed`.

Record review outcome for calibration (silent, skip on error):
```bash
# Query session token cost for this review (from interstat)
_review_tokens=0; _review_cost_usd="0"
_interstat_cost_script="${INTERSTAT_ROOT:-$HOME/projects/Sylveste/interverse/interstat}/scripts/cost-query.sh"
if [[ -f "$_interstat_cost_script" ]]; then
    _cost_json=$(bash "$_interstat_cost_script" session-cost --session="${CLAUDE_SESSION_ID:-}" 2>/dev/null) || _cost_json=""
    if [[ -n "$_cost_json" ]]; then
        _review_tokens=$(echo "$_cost_json" | jq -r '.[0].total_tokens // 0' 2>/dev/null) || _review_tokens=0
        _review_cost_usd=$(echo "$_cost_json" | jq -r '.[0].cost_usd // 0' 2>/dev/null) || _review_cost_usd="0"
    fi
fi
_review_outcome='{"phase":"brainstorm","complexity":'$complexity',"review_type":"flux-review","p0":'${p0_count:-0}',"p1":'${p1_count:-0}',"p2":'${p2_count:-0}',"agents":'${agent_count:-0}',"tokens":'${_review_tokens}',"cost_usd":'${_review_cost_usd}'}'
if type -t _interspect_insert_evidence &>/dev/null; then
    _interspect_insert_evidence "${CLAUDE_SESSION_ID:-unknown}" "sprint" "review_phase_outcome" "" "$_review_outcome" "sprint-review-calibration" 2>/dev/null || true
fi
```

## Step 2: Strategize (OODARC: Orient)

### 2a: Generate strategy

`/clavain:strategy`

After PRD created, run `/interpath:cuj` for each critical user-facing flow — skip only for purely internal changes. After strategy: set `phase=strategized`.

### 2b: Review strategy

**Auto-run — no AskUserQuestion before starting.**

```bash
prd_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "prd" 2>/dev/null) || prd_path=""
```

If `prd_path` is empty or file missing, skip review.

Budget context:
```bash
remaining=$(clavain-cli sprint-budget-remaining "$CLAVAIN_BEAD_ID")
[[ "$remaining" -gt 0 ]] && export FLUX_BUDGET_REMAINING="$remaining"
```

`/interflux:flux-drive $prd_path` — validates the PRD for feature gaps, decomposition errors, user journey blind spots, and architectural feasibility before planning begins.

### 2c: Tier-aware checkpoint

- **Tier 1:** Auto-approve if no P0/P1 findings. Proceed to Step 3 immediately.
- **Tier 2:** Auto-approve if no P0/P1 findings. Proceed to Step 3 immediately.
- **Tier 3:** AskUserQuestion with findings. Wait for explicit approval.

After passing: set `phase=strategy-reviewed`.

Record review outcome (same pattern as Step 1c, with `"phase":"strategy","review_type":"flux-drive"`, including `tokens` and `cost_usd` from session-cost query).

## Step 3: Write Plan (OODARC: Decide)

`/clavain:write-plan` → saves to `docs/plans/YYYY-MM-DD-<name>.md`. The command registers it via `set-artifact plan`.

If interserve mode active: write-plan auto-executes via Codex — skip Step 5.

After plan written: set `phase=planned`; `clavain-cli record-cost-estimate "$CLAVAIN_BEAD_ID" "planned" 2>/dev/null || true`

## Step 4: Review Plan (OODARC: Validate — decision gate)

**Auto-run — no AskUserQuestion before starting.** The Tier 2 checkpoint pauses *after* the review to present findings, not before.

Budget context before review:
```bash
remaining=$(clavain-cli sprint-budget-remaining "$CLAVAIN_BEAD_ID")
[[ "$remaining" -gt 0 ]] && export FLUX_BUDGET_REMAINING="$remaining"
```

Cost preview: `clavain-cli sprint-budget-stage "$CLAVAIN_BEAD_ID" plan-review 2>/dev/null` — display token budget for this stage and which agents will be launched (skip silently on error).

### 4a: Generate project-specific review agents

```bash
plan_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "plan" 2>/dev/null) || plan_path=""
```

**Conditional flux-gen:** Check if project agents already exist: `ls .claude/agents/fd-*.md 2>/dev/null | wc -l`. If >= 3 agents exist, skip flux-gen entirely — agents are already generated and flux-drive will discover them. If < 3, run `/interflux:flux-gen` with `skip-existing` mode. If flux-gen fails or no domains detected, proceed — core agents work without domain specialization.

### 4b: Run plan review

`/interflux:flux-drive $plan_path` — review before execution to catch plan-level risks early. flux-drive auto-discovers project agents generated in 4a and gives them a triage bonus.

### 4c: Tier-aware checkpoint

- **Tier 1:** Auto-approve if no P0/P1 findings. Proceed to Step 5 immediately.
- **Tier 2:** Present findings summary. If P0/P1 found, stop and fix. If clean or P2+ only, proceed to Step 5.
- **Tier 3:** AskUserQuestion with findings. Wait for explicit approval.

After passing: set `phase=plan-reviewed`.

Record review outcome (same pattern as Step 1c, with `"phase":"plan","review_type":"flux-drive"`, including `tokens` and `cost_usd` from session-cost query).

### 4d: Strategic intent validation (rsj.1.5)

If lane intent exists on this bead:
```bash
lane_intent=$(bd state "$CLAVAIN_BEAD_ID" lane_intent 2>/dev/null) || lane_intent=""
```

When `lane_intent` is non-empty, check whether the plan contradicts it. Use a haiku agent (foreground, ~500 tokens):
- S2 measurement follows the **S2 eligibility and measurement pattern** in `commands/route.md`. Before any measurement work or helper launch, inspect the already available selected routing policy; if `decision_models.route.mode` is not exactly `shadow`, the backend is neither `heuristic` nor `jev` with `privacy_contract: shadow-observer-v1`, or the global `CLAVAIN_SELECTOR` kill is `off`, silently do nothing. If the config is not already known, use a normal configuration read only, never a measurement or helper subprocess. Observe only when exact UTF8 byte counts, the normalized native choice and the subject SHA256 are already in hand from host telemetry; make no new computation, hash or count tool calls, never guess or estimate counts, use no heredocs and never interpolate plan, intent, prompt or response text into shell code. Otherwise skip silently.
- Input: plan summary (first 500 chars), lane intent text
- Prompt: "Does this plan contradict or undermine the lane's strategic intent? Return JSON: `{\"contradicts\": bool, \"reason\": \"...\"}`"
- After the native result, if S2 eligible per the pattern above, launch S2 asynchronously. Normalize only JSON boolean `contradicts`: true → `contradicts`, false → `aligned`, as `route_native_choice`; skip malformed results. `route_subject_sha256` (bead ID) and `route_input_bytes` / `route_output_bytes` (complete native prompt / response) must be exact values already in hand, else skip silently. Pass no plan, lane intent or reason text.
  ```bash
  python3 "$CLAUDE_PLUGIN_ROOT/scripts/clavain_selector/route_shadow.py" --site sprint-lane-intent --native-choice "$route_native_choice" --subject-sha256 "$route_subject_sha256" --input-bytes "$route_input_bytes" --output-bytes "$route_output_bytes" --plugin-root "$CLAUDE_PLUGIN_ROOT" --config "${CLAVAIN_ROUTING_POLICY:-$CLAUDE_PLUGIN_ROOT/config/routing.yaml}" --project-root "$PWD" </dev/null >/dev/null 2>&1 &
  ```
  Never wait for the observer or read its return to affect behavior. Keep this native strategic intent gate, escalation and pause behavior unchanged; see `docs/reference/route-shadow.md`.
- If `contradicts == true`:
  1. Display: `Strategic contradiction detected: <reason>` + lane intent
  2. Escalate: `sprint_escalate_strategic_contradiction "$CLAVAIN_BEAD_ID" "$lane_name" "$reason"`
  3. The escalation pauses the lane and records evidence
  4. Emit pause: `echo "strategic_contradiction|plan-reviewed|$reason"` → user decision flow

If no lane intent or `contradicts == false`: proceed silently to Step 5.

## Step 5: Execute (OODARC: Act)

```bash
plan_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "plan" 2>/dev/null) || plan_path=""
```

Gate check:
```bash
if ! clavain-cli enforce-gate "$CLAVAIN_BEAD_ID" "executing" "$plan_path"; then
    echo "Gate blocked: plan must be reviewed first. Run /interflux:flux-drive or set CLAVAIN_SKIP_GATE='reason'." >&2
    # Stop
fi
```

`/clavain:work $plan_path`

At START of execution: set `phase=executing`; `clavain-cli record-cost-estimate "$CLAVAIN_BEAD_ID" "executing" 2>/dev/null || true`

Parallel execution: use `clavain:executing-plans` (Parallel Agents mode) for independent modules. Interserve mode auto-dispatches via `clavain:delegate-work`.

## Step 6: Test & Verify (OODARC: Observe — execution signals)

Run project test suite + linter. If tests fail: stop and fix — do NOT proceed with broken build. If no test command: note and proceed.

**Record test-pass artifact** (canonical test result — downstream steps check this instead of re-running):
```bash
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "test-pass-sha" "$(git rev-parse HEAD)" 2>/dev/null || true
```

This SHA lets `land` (Step 10) skip re-running tests when HEAD hasn't moved since the last pass.

**Persist vetting signals** (consumed by the auto-proceed authz gate at ship time; see `docs/canon/policy-merge.md`). These signals must be **derived from the observed test outcome, not asserted unconditionally**: stamp them ONLY when the suite above actually passed. Set `TESTS_PASSED=1` when the test command exited 0 (or `TESTS_PASSED=skip` when there is genuinely no test command); leave it unset/0 on any failure. Do NOT default it to 1.
```bash
if [[ -n "${CLAVAIN_BEAD_ID:-}" && ( "${TESTS_PASSED:-0}" == "1" || "${TESTS_PASSED:-0}" == "skip" ) ]]; then
  _tp=$([[ "${TESTS_PASSED}" == "skip" ]] && echo skipped || echo true)
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)"            --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$(git rev-parse HEAD)" --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" tests_passed="$_tp"                --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true"         --reason "sprint step 6 tests passed" 2>/dev/null || true
else
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] && bd set-state "$CLAVAIN_BEAD_ID" tests_passed="false" --reason "sprint step 6 tests did not pass" 2>/dev/null || true
fi
```

## Step 7: Quality Gates (OODARC: Observe — review signals)

Budget context (same pattern as Step 4):
```bash
remaining=$(clavain-cli sprint-budget-remaining "$CLAVAIN_BEAD_ID")
[[ "$remaining" -gt 0 ]] && export FLUX_BUDGET_REMAINING="$remaining"
```

Cost preview: `clavain-cli sprint-budget-stage "$CLAVAIN_BEAD_ID" quality-gates 2>/dev/null` — display token budget for this stage and which agents will be launched (skip silently on error).

Before invoking `/clavain:quality-gates`, start a fresh single-use verdict invocation so verdicts from any prior invocation on the same commit cannot be replayed:
```bash
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"
verdict_begin_invocation >/dev/null
```

`/clavain:quality-gates`

Quality-gates is a gate orchestrator: it prepares the diff, delegates agent selection/dispatch to flux-drive (which handles triage, project agents, routing overrides, content slicing), and enforces the pass/fail gate. It handles verdict recording, gate enforcement, and phase advancement internally.

**Parallel Window 1 (optional):** While flux-drive agents run, if known TODOs from execution exist, start `/clavain:resolve` in a background agent. Quality-gates writes `quality-verdict` artifact; resolve writes `resolution` artifact — no type conflicts.

After quality-gates returns, read verdicts:
```bash
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"
verdict_parse_all       # STATUS  AGENT  SUMMARY table
verdict_count_by_status # e.g., "3 CLEAN, 1 NEEDS_ATTENTION"
```
- All CLEAN → proceed (one-line summary)
- Any NEEDS_ATTENTION → read detail via `verdict_get_attention`; report per-agent STATUS in sprint summary

Sprint-level gate check and vetting signal refresh (run in ONE shell so `GATE_PASSED`
and `verdict_rc` stay in scope together). Capture the gate result via `--strict`
so skipped/missing runs, specs, or contracts return exit 3 (`UNVERIFIABLE`), and
derive `vetted` via the tri-state `verdict_evaluate_gate --expected-sha="$head_sha"`
(`0`=PASS with ≥1 CLEAN/COMPLETE verdict matching HEAD and 0 blocking/parse errors;
`1`=BLOCKED; `3`=UNVERIFIABLE on empty/missing verdict dir or missing SHA provenance).
Never default a missing or failed verdict parse to 0; on any non-zero gate, verdict,
HEAD, advance, or state-write error, explicitly clear both `vetted_at` and
`vetted_sha` (checking clear exit codes rather than masking failures) and exit
non-zero so an earlier Step-6 test-only stamp cannot masquerade as reviewed:
```bash
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"

clear_vetting_stamp() {
  local reason="$1"
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] || return 0
  local rc=0
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at=""  --reason "$reason" || rc=1
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="" --reason "$reason" || rc=1
  if [[ "$rc" -ne 0 ]]; then
    echo "ERROR: failed to clear vetting stamp on ${CLAVAIN_BEAD_ID}; do not proceed with close or publish" >&2
  fi
  return "$rc"
}

head_sha=""
head_rc=0
head_sha="$(git rev-parse HEAD)" || head_rc=$?

gate_rc=0
clavain-cli enforce-gate --strict "$CLAVAIN_BEAD_ID" "shipping" "" || gate_rc=$?

verdict_rc=3
verdict_summary="UNVERIFIABLE: missing HEAD SHA"
if [[ "$head_rc" -eq 0 && -n "$head_sha" ]]; then
  verdict_rc=0
  verdict_summary="$(verdict_evaluate_gate --expected-sha="$head_sha" --consume-invocation)" || verdict_rc=$?
fi

if [[ "$head_rc" -eq 0 && -n "$head_sha" && "$gate_rc" -eq 0 && "$verdict_rc" -eq 0 ]]; then
  adv_rc=0
  clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping" || adv_rc=$?
  if [[ "$adv_rc" -ne 0 ]]; then
    GATE_PASSED=0
    echo "sprint-advance failed (rc=${adv_rc}): clearing vetting stamp." >&2
    clear_vetting_stamp "sprint step 7 sprint-advance failed (rc=${adv_rc}) — vetting cleared" || true
    exit "$adv_rc"
  fi
  GATE_PASSED=1
  if [[ -n "${CLAVAIN_BEAD_ID:-}" ]]; then
    # Invalidate any prior Step-6 pair before publishing the new reviewed pair.
    if ! clear_vetting_stamp "sprint step 7 refreshing reviewed vetting stamp"; then
      exit 1
    fi
    stamp_reason="sprint step 7 gates clean (${verdict_summary})"
    if ! bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$head_sha"     --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" tests_passed="true"      --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true" --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)"  --reason "$stamp_reason"; then
      echo "ERROR: failed to record reviewed vetting stamp on ${CLAVAIN_BEAD_ID}; clearing partial state" >&2
      clear_vetting_stamp "sprint step 7 partial vetting write failed — vetting cleared" || true
      exit 1
    fi
  fi
else
  GATE_PASSED=0
  echo "Gate/verdict blocked or unverifiable (head_rc=${head_rc}, gate_rc=${gate_rc}, verdict_rc=${verdict_rc}: ${verdict_summary}): re-run /clavain:quality-gates before shipping." >&2
  clear_rc=0
  clear_vetting_stamp "sprint step 7 gate/verdict not clean (head_rc=${head_rc}, gate_rc=${gate_rc}, verdict_rc=${verdict_rc}: ${verdict_summary}) — vetting cleared" || clear_rc=$?
  if [[ "$clear_rc" -ne 0 || "$gate_rc" -eq 1 || "$verdict_rc" -eq 1 ]]; then
    exit 1
  fi
  exit 3
fi
```
Do NOT set phase if gates or verdicts FAIL or are UNVERIFIABLE.

## Step 8: Resolve Issues (OODARC: Act — corrective)

If resolve was already dispatched in parallel during Step 7, check if it completed:
```bash
resolution=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "resolution" 2>/dev/null) || resolution=""
```
If `resolution` is set, skip to Step 9 (already resolved). Otherwise run now:

`/clavain:resolve` — auto-detects source (todo files, PR comments, code TODOs), handles interserve mode.

After resolving: if quality-gates found recurring patterns, run `/clavain:compound` to document in `config/flux-drive/knowledge/`. If findings revealed a plan-level mistake, add `## Lessons Learned` to the plan file.

## Step 9: Reflect (OODARC: Reflect + Compound)

### 9a: Decomposition quality actuals (rsj.1.9.1)

If bead has `decomp_prediction` state (epic with children), collect actuals for calibration. Read `bd children` to get actual/closed/deferred counts. Count re-planning events (children created after prediction timestamp). Compute `completion_rate` and `prediction_accuracy`. Store as `decomp_actual` on bead state. Record to interspect evidence (`decomposition_outcome` type) for cross-sprint aggregation. Calibration auto-triggers at >= 30 events.

### 9b: Reflect

**Parallel Window 2 (optional):** If resolve has no blocking findings (all findings are P2+), resolve and reflect can run in parallel. Resolve writes `resolution` artifact; reflect writes `reflection` artifact — no type conflicts. Sprint waits for both artifacts before advancing to Step 10.

`clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping"`

Note: This advances `shipping → reflect` in the kernel. Step 7's `sprint-advance "shipping"` advanced `executing → shipping`. Both pass `"shipping"` as `currentPhase` which causes `recordPhaseTokens` to double-record under the "shipping" key — this is a known calibration quirk (partial fix; full fix requires `recordPhaseTokens` to deduplicate).

`/reflect`

`/reflect` owns reflection capture and artifact registration only. It deliberately
leaves the Intercore run in `reflect`; Step 10 owns landing, installed-runtime
proof, the terminal advance, and gated bead closure.

## Step 10: Ship (OODARC: Terminal)

**Reflect gate (firm):**
```bash
reflect_artifact=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "reflection" 2>/dev/null) || reflect_artifact=""
if [[ -z "$reflect_artifact" || ! -f "$reflect_artifact" ]]; then
    echo "ERROR: Step 10 requires a reflect artifact. Run /reflect first." >&2
    exit 1
fi
# Check minimum content: >= 3 substantive lines (non-empty, outside frontmatter)
body_lines=$(awk 'BEGIN{fm=0; count=0} /^---$/{fm++; next} fm>=2 && /[^ \t]/{count++} END{print count}' "$reflect_artifact")
if [[ "$body_lines" -lt 3 ]]; then
    echo "ERROR: Reflect artifact has $body_lines substantive lines (minimum: 3). Add more detail to $reflect_artifact." >&2
    exit 1
fi
```

Use `clavain:land` skill to verify, document, commit, and push. Do
not continue until the push succeeds and the landed source is the exact source
the installed-runtime collector will verify.
If landing opened a PR, kept the branch, or committed locally instead of pushing
to the base branch, stop here and leave the bead open; it closes once the change
reaches base.

Determine whether installed-runtime proof is required. Requirement lookup is
durable: removing the current label does not bypass a previously bound gate.
For a nonstandard config, set bead state `runtime_evidence_config` to its path.

```bash
runtime_required=$(clavain-cli runtime-evidence required "$CLAVAIN_BEAD_ID") || {
    echo "ERROR: could not determine runtime-evidence requirement" >&2
    exit 1
}
case "$runtime_required" in
    true)
        runtime_config=$(bd state "$CLAVAIN_BEAD_ID" runtime_evidence_config 2>/dev/null) || runtime_config=""
        if [[ "$runtime_config" == "null" || "$runtime_config" == \(no\ * ]]; then
            runtime_config=""
        fi
        if [[ -z "$runtime_config" && -f .clavain/runtime-evidence.json ]]; then
            runtime_config=.clavain/runtime-evidence.json
        fi
        if [[ -z "$runtime_config" ]]; then
            echo "ERROR: runtime evidence is required but no config is set. Set bead state runtime_evidence_config or commit .clavain/runtime-evidence.json." >&2
            exit 1
        fi
        clavain-cli runtime-evidence collect "$CLAVAIN_BEAD_ID" --config="$runtime_config"
        ;;
    false) ;;
    *)
        echo "ERROR: unexpected runtime-evidence requirement result: $runtime_required" >&2
        exit 1
        ;;
esac
```

Only after landing and any required collection, perform the terminal Intercore
transition and close through the canonical gate wrapper. Neither operation is
best-effort: failure leaves the bead open for a safe retry.

```bash
clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "reflect"
"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$CLAVAIN_BEAD_ID" "Shipped and runtime-verified"
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "closed" "$(git rev-parse HEAD)" 2>/dev/null || true
```

Close sweep:
```bash
swept=$(clavain-cli close-children "$CLAVAIN_BEAD_ID" "Shipped with parent epic $CLAVAIN_BEAD_ID")
[[ "$swept" -gt 0 ]] && echo "Auto-closed $swept child beads"
```

Session cost (from interstat, silent on failure):
```bash
_session_cost=""
_interstat_cost_script=""
_c="${CLAUDE_PLUGIN_ROOT}/../interstat/scripts/cost-query.sh"
[[ -f "$_c" ]] && _interstat_cost_script="$_c"
[[ -z "$_interstat_cost_script" && -n "${CLAVAIN_SOURCE_DIR:-}" ]] && _c="${CLAVAIN_SOURCE_DIR}/../../interverse/interstat/scripts/cost-query.sh" && [[ -f "$_c" ]] && _interstat_cost_script="$_c"
if [[ -n "$_interstat_cost_script" ]]; then
    _scj=$(bash "$_interstat_cost_script" session-cost 2>/dev/null) || _scj=""
    [[ -n "$_scj" ]] && _session_cost=$(echo "$_scj" | jq -r '.[0].cost_usd // ""' 2>/dev/null) || _session_cost=""
fi
```

Sprint summary:
```
Sprint Summary:
- Bead: <CLAVAIN_BEAD_ID>
- Steps completed: <n>/10
- Budget: <tokens_spent>k / <token_budget>k (<percentage>%)
- Session cost: $<_session_cost> USD (from interstat session-cost)
- Agents dispatched: <count>
- Verdicts: <verdict_count_by_status output>
- Estimated tokens: <verdict_total_tokens output>
- Swept: <swept> child beads auto-closed
```

Cost table — locate and run cost-query.sh:
```bash
_cost_script=""
_c="${CLAUDE_PLUGIN_ROOT}/../interstat/scripts/cost-query.sh"
[[ -f "$_c" ]] && _cost_script="$_c"
[[ -z "$_cost_script" && -n "${CLAVAIN_SOURCE_DIR:-}" ]] && _c="${CLAVAIN_SOURCE_DIR}/../../interverse/interstat/scripts/cost-query.sh" && [[ -f "$_c" ]] && _cost_script="$_c"
[[ -n "$_cost_script" ]] && _cost_rows=$(bash "$_cost_script" cost-usd --bead="$CLAVAIN_BEAD_ID" 2>/dev/null) || _cost_rows=""
```
If `_cost_rows` non-empty: display Model/Runs/Input/Output/Cost table. Then: `clavain-cli record-cost-actuals "$CLAVAIN_BEAD_ID" 2>/dev/null || true`
If empty: `(no cost data — bead attribution not active)`

## Error Recovery

When a subsystem fails, consult `commands/degraded-modes.yaml` for the appropriate degradation:

1. Identify which subsystem failed (review-fleet, test-suite, intercore, routing, budget)
2. Apply the degraded mode: set the flag, log to stderr, continue at reduced capability
3. If multiple critical subsystems fail (level: checkpoint-only): save all work, commit clean changes, report diagnostic
4. Record degradation events for sprint summary: `clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "degradation" "<subsystem>:<level>"`

To resume: `/clavain:route` (auto-detects active sprint) or `/clavain:sprint --from-step <step>`.

Start with Step 1 now.
