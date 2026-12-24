---
name: delegate-work
description: Harness-neutral governed delegation for well-scoped single tasks (role-routed via dispatch.sh) and multi-task parallel or campaign orchestration (megaprompt, parallel/ordered delegation, debate, Kimi second opinions, Zaka steerable sessions). Consolidates codex-delegate and interserve-engine; /clavain:interserve delegates here.
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. The compact version preserves enrolled measured work, single-task governed delegation, and multi-task orchestration. -->

# Delegate Work

Harness-neutral delegation (`codex-delegate` + `interserve-engine`): orchestrator plans, dispatches via `dispatch.sh` (or `scripts/task-delivery.py` when enrolled), verifies, and lands via `clavain:land`.

## Mode Selection

| Mode | When to use | Contract |
|------|-------------|----------|
| **Enrolled measured work** | `CLAVAIN_TASK_ENROLLMENT_ID` + `CLAVAIN_TASK_INTERCORE_DB` set. | `scripts/task-delivery.py dispatch --role ...` |
| **Single-task governed** | One bounded task with clear files/criteria. | `CLAVAIN_DECISION_CONTEXT="$DECISION_FILE" bash "$DISPATCH" --role ...` (never `--tier`). |
| **Multi-task / campaign** *(Interserve)* | Batches, megaprompt, Kimi (`--to kimi`), Zaka (`--via zaka`), debate, Oracle. | `dispatch.sh --to auto --class interserve-{fast\|deep}` (never forbidden `gpt-6.2-*`). |

**Skip:** mid-execution user input; deep cross-file architecture (keep in Claude); standalone native cross-lab review; unclear scope.

## Enrolled measured work

For tasks with an authoritative enrollment, the following invocation replaces cached-dispatcher discovery and the legacy tier/class examples in this skill:

```bash
CLAVAIN_ROOT="${CLAVAIN_SOURCE_DIR:-$HOME/projects/Sylveste/os/Clavain}"
python3 "$CLAVAIN_ROOT/scripts/task-delivery.py" \
  --db "${CLAVAIN_TASK_INTERCORE_DB:?set the authoritative Intercore database}" \
  dispatch --enrollment-id "${CLAVAIN_TASK_ENROLLMENT_ID:?enroll before dispatch}" \
  --role deep-execution -- --prompt-file "$TASK_FILE" -C "$PROJECT_DIR" -o "$OUTPUT"
```

Select the explicit role: `scout`, `routine-execution`, `deep-execution`, or `validation`. Independent validation supplies `--producer-identity`; the canonical resolver records the effective validator relationship. The helper resolves the dispatcher beside its canonical source; do not select the first cached copy or pass `--tier` for enrolled work. It records the enrollment hash and dispatch request before execution. Bind actual native session, thread, turn and usage evidence afterward; retain missing identities and coverage gaps. Include failed attempts, validation, repairs and handoff work. Policy blocks and indeterminate outcomes prohibit automatic retry. Record independent acceptance separately through Intercore; execution output or a passing sidecar cannot grant it. Shared coordinator work is `cohort_shared` once, without guessed task allocations. Human active minutes require an explicit estimate.

## Single-Task Governed Delegation

**The role decides the backend** (`config/routing.yaml`). Never pick a backend/model/tier manually or call `codex` directly; nothing here changes routing, adds a spend path or adds a model choice. Never launch forbidden `gpt-6.2-*` seats (`config/fleet-policy.yaml`) — verify the resolved seat before execution. Enrolled work takes precedence.

In a T3 Code thread (`T3CODE_THREAD_ID` is set) with `delegate_task`, run the resolved role through it, not `dispatch.sh`.

**Role Selection** ([table](references/backends-and-modes.md#role-selection-table)): `exploration`/`doc-update` → `scout` (`read-only`) · `implementation`/`test-generation` → `deep-execution` (`routine-execution` only for bounded routine edits; `workspace-write`) · `review` → `validation` (`read-only`, add `--producer-identity` from the producer's receipt).

**1. Resolve dispatch.sh** (`$CLAUDE_PLUGIN_ROOT` is not exported to Bash):
```bash
DISPATCH=$(find ~/.claude/plugins/cache -path '*/clavain/*/scripts/dispatch.sh' 2>/dev/null | head -1)
[ -z "$DISPATCH" ] && DISPATCH=$(find ~/projects/Clavain -name dispatch.sh -path '*/scripts/*' 2>/dev/null | head -1)
```
If missing, report failure — never call `codex` directly.

**2. Write prompt** to `/tmp/codex-delegate-$(date +%s).md` (Orient files/conventions, Act single objective + scoped checks, end `VERDICT: CLEAN | NEEDS_ATTENTION`; [details](references/backends-and-modes.md#writing-the-single-task-prompt)).

**3. Dispatch** (`timeout: 600000`, never `--tier`; `$DECISION_FILE` JSON per `docs/canon/reasoning-routing.md`, set `CLAVAIN_ROUTING_POLICY`):
```bash
CLAVAIN_DECISION_CONTEXT="$DECISION_FILE" bash "$DISPATCH" \
  --role {scout|routine-execution|deep-execution|validation} \
  --prompt-file "$TASK_FILE" -C "{project_dir}" \
  -o "/tmp/codex-result-$(date +%s).md" -s {read-only|workspace-write}
```

**4. Read results & observe:** Check `.verdict` (`pass` → summary; `warn`/`fail` → full output, retry once max with tighter scope). Run [executor-role observation](#executor-role-observation) below with `ROLE`, `CATEGORY`, `SHADOW_OUTCOME` (`success`|`warn`|`failure`, omit if unknown).

**5. Reflect — record outcome:** Log `delegation_outcome` (`source='codex-delegate'`, `oodarc_phase='act'`) to `.clavain/interspect/interspect.db` if present ([SQLite snippet](references/backends-and-modes.md#step-5-interspect-outcome-recording)); skip silently if missing.

**6. Return** role, verdict, key output, retry status. **Rules:** never call `codex` directly; one task/dispatch; retry once max and escalate failures to the caller; always record outcomes without blocking on tracker failures; report honestly if scope exceeds delegation.

## Multi-Task & Campaign Orchestration (Interserve Mode)

Never call `codex` directly; if external CLI is unavailable, fall back to `clavain:executing-plans`. Prerequisites, `--to codex|kimi`, `--via zaka`, `--tier` vs `-m`, and shadow classes (`interserve-fast` / `interserve-deep`): [backends-and-modes.md](references/backends-and-modes.md) and [cli-reference.md](references/cli-reference.md).

## Dispatch Routing

Single task → **Megaprompt** | 2+ independent → **Parallel delegation** | Dependent → **Ordered delegation** | Complex decision → **Debate first** ([debate-mode.md](references/debate-mode.md)).

### Delegation shadow protocol

Log the chosen mode (silent, inert unless `flux_triage` is `shadow`; `docs/reference/delegation-shadow.md`). Set `MODE`, `TASK_COUNT`, optional `SHADOW_DECISION_TOKENS`:
```bash
SHADOW_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}"
if [ -n "$SHADOW_ROOT" ] && [ -n "${DISPATCH:-}" ]; then
python3 "$SHADOW_ROOT/scripts/clavain_selector/delegation_shadow.py" --site interserve-engine --native "${MODE:-}" --candidate "megaprompt=One task in one prompt" --candidate "parallel_delegation=Independent tasks in parallel" --candidate "ordered_delegation=Dependent tasks in order" --candidate "debate_first=Debate a complex decision first" --state "task_count=${TASK_COUNT:-}" --main-thread-tokens "${SHADOW_DECISION_TOKENS:-}" >/dev/null 2>&1 || true
fi
```

### Executor-role observation

For Single-Task Governed Delegation, run after reading the result sidecar:
```bash
SHADOW_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}"
if [ -n "$SHADOW_ROOT" ] && [ -n "${DISPATCH:-}" ]; then
python3 "$SHADOW_ROOT/scripts/clavain_selector/delegation_shadow.py" --site codex-delegate --native "${ROLE:-}" --candidate "scout=Read-only exploration" --candidate "routine-execution=Bounded routine edits" --candidate "deep-execution=Implementation needing deeper reasoning" --candidate "validation=Independent read-only review" --state "category=${CATEGORY:-}" --main-thread-tokens "${SHADOW_DECISION_TOKENS:-}" --native-outcome "${SHADOW_OUTCOME:-}" >/dev/null 2>&1 || true
fi
```

## Megaprompt Mode (Single Task)

Write `/tmp/codex-task-$(date +%s).md` (scoped tests: `-run TestPattern`, `-short`, `-timeout=60s`, never `go test ./... -v`) and dispatch (`timeout: 600000`, verify policy-compliant seat, never forbidden `gpt-6.2-*`):
```bash
CLAVAIN_DISPATCH_PROFILE=interserve bash "$DISPATCH" \
  --prompt-file "$TASK_FILE" -C "$PROJECT_DIR" \
  -o "/tmp/codex-result-$(date +%s).md" -s workspace-write \
  --to auto --class interserve-deep --tier deep
```
Check `.verdict` (read full output on first session dispatch, critical paths, or `warn`/`fail`). Max 1 retry; else [split-mode.md](references/split-mode.md) or direct edit.

## Parallel Delegation Mode

Classify tasks → **AskUserQuestion** (Approve/Edit/Cancel) → remove file overlaps (combine/sequence) → write prompts → launch parallel `dispatch.sh` calls in one message (`timeout: 600000`) → verify output, build, scoped tests, diff → `clavain:land`. [Templates](references/backends-and-modes.md#parallel-delegation-classification--template).

### Pre-Dispatch Dynamic Routing Preview (Elench, Optional — Zero Spend)

```bash
CLAVAIN_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-$HOME/projects/Clavain}}}"
python3 "$CLAVAIN_ROOT/scripts/elench-route.py" route --preview \
  --request "$ELENCH_REQUEST_JSON" \
  --calibration-state "$CLAVAIN_ROOT/config/elench-calibration-state.json" \
  --policy-file "$CLAVAIN_ROOT/config/fleet-policy.yaml" --markdown
```
`config/elench-calibration-state.json` is fail-closed `calibrating` (`eligible_for_specialist_promotion: false`, `relaxes_tier1_review: false`): zero spend, forbids `gpt-6.2-*`, never mutates `config/fleet-policy.yaml`, never substitutes for Tier 1 cross-lab review. [Details](references/elench-routing-preview.md).

## References

[backends-and-modes.md](references/backends-and-modes.md) · [elench-routing-preview.md](references/elench-routing-preview.md) · [debate-mode.md](references/debate-mode.md) · [oracle-escalation.md](references/oracle-escalation.md) · [cli-reference.md](references/cli-reference.md) · [troubleshooting.md](references/troubleshooting.md) · [split-mode.md](references/split-mode.md) · [behavioral-contract.md](references/behavioral-contract.md)
