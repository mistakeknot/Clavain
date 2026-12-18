---
name: sprint
description: 10-step OODARC phase sequencer. Use /route for smart dispatch.
argument-hint: "[desc|--from-step <step>]"
---

# Sprint
10-step OODARC (`brainstorm`, `strategy`, `write-plan`, `flux-drive`, `work`, `quality-gates`, resolve, reflect, ship). `--from-step` jumps; guide: `docs/reference/sprint-guide.md`.

## Before Starting
Empty `$ARGUMENTS`: `DISCOVERY_PROJECT_DIR="." source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-discovery.sh" && discovery_scan_beads`. On `DISCOVERY_UNAVAILABLE`/`DISCOVERY_ERROR`/`[]` → Step 1; else AskUserQuestion.
Rules: Steps 1–10 in order; autonomy tiers (Tier 3 asks; Tier 2 Step 4c stops P0/P1); halt on failure; no EnterPlanMode.

## Bootstrap & Steps 1–4c
Init: `clavain-cli sprint-init "$CLAVAIN_BEAD_ID"` + `recent-reflect-learnings` (guide).
1. `/clavain:brainstorm "$ARGUMENTS"` → `flux-review`. 2. `/clavain:strategy` → `flux-drive`. 3. `/clavain:write-plan`. 4. `flux-gen` → `/clavain:plan-review`.

### 4d: Strategic intent
If `lane_intent=$(bd state "$CLAVAIN_BEAD_ID" lane_intent 2>/dev/null)` is set, check plan summary (500 chars). Use a haiku agent (foreground, ~500 tokens) returning `{"contradicts": bool, "reason": "..."}`. Follow **S2 eligibility and measurement pattern** (`commands/route.md`: mode exactly `shadow`, `heuristic`/`jev`, `CLAVAIN_SELECTOR != off`; no heredocs):
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/clavain_selector/route_shadow.py" --site sprint-lane-intent --native-choice "$route_native_choice" --subject-sha256 "$route_subject_sha256" --input-bytes "$route_input_bytes" --output-bytes "$route_output_bytes" --plugin-root "${CLAUDE_PLUGIN_ROOT}" --config "${CLAVAIN_ROUTING_POLICY:-${CLAUDE_PLUGIN_ROOT}/config/routing.yaml}" --project-root "$PWD" </dev/null >/dev/null 2>&1 &
```
`contradicts == true`: `sprint_escalate_strategic_contradiction` + `strategic_contradiction|plan-reviewed|$reason`. If no lane intent or `contradicts == false`: proceed silently to Step 5.

## Step 5: Execute
`plan_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "plan")`; `clavain-cli enforce-gate "$CLAVAIN_BEAD_ID" "executing" "$plan_path"`; `/clavain:work $plan_path`.

## Step 6: Test & Verify
Run tests + linter; stop on failure. Persist vetting (`TESTS_PASSED=1|skip`): `"${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step6-vetting --bead-id "$CLAVAIN_BEAD_ID" --tests-passed "${TESTS_PASSED:-0}"`.

## Step 7: Quality Gates
`source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"; verdict_begin_invocation >/dev/null`; `/clavain:quality-gates`; `"${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step7-gate --bead-id "$CLAVAIN_BEAD_ID"`.

## Steps 8–9: Resolve & Reflect
- **8:** On findings/TODOs, `/clavain:resolve` → re-run Step 7.
- **9:** Actuals (guide), `clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping"`, then `/clavain:reflect`.

## Step 10: Ship
1. `"${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step10-reflect-gate --bead-id "$CLAVAIN_BEAD_ID"`
2. `clavain:land` (stop and leave bead open if push failed, landing opened a PR, kept the branch, or committed locally).
3. `"${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step10-ship-close --bead-id "$CLAVAIN_BEAD_ID"` (runtime evidence, `reflect` advance, `scripts/gates/bead-close.sh`).
Child sweep & cost summary (guide); failures: `commands/degraded-modes.yaml`.
