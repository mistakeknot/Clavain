---
name: work
description: Execute work plans efficiently while maintaining quality and finishing features
argument-hint: "[plan file, specification, or todo file path]"
---

# Work

Execute a work plan (spec, plan, or todo file) systematically to ship complete features.

> **vs `/execute-plan`:** Use `/work` for autonomous feature shipping. Use `/execute-plan` for continuous task-by-task execution against a ledger, with a final independent review.

## Progress Tracking

`/work` is the **Act** leg of the OODARC loop (it executes a decided plan), with a self-contained Observe→Act→Observe→Act mini-cycle across its phases. Display and update:

```
work (OODARC: Act):
- [ ] Phase 1:  Quick Start        (Orient — read plan, scope the work)
- [ ] Phase 1b: Gate Check + Record (Validate — plan must be reviewed)
- [ ] Phase 2:  Execute            (Act — implement)
- [ ] Phase 3:  Quality Check      (Observe — tests/review; skipped inside a sprint)
- [ ] Phase 4:  Ship               (Terminal — commit)
```

## Input

<input_document> #$ARGUMENTS </input_document>

If `input_document` is empty and `CLAVAIN_BEAD_ID` is set, resolve via artifact bus:
```bash
input_document=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "plan" 2>/dev/null) || input_document=""
```

<BEHAVIORAL-RULES>
These rules are non-negotiable for this orchestration command:

1. **Execute steps in order.** Do not skip, reorder, or parallelize phases unless explicitly allowed. Each phase feeds into later phases.
2. **Write output to files, read from files.** Every phase producing an artifact MUST write it to disk (docs/, .clavain/, etc.). Later phases read from files, not conversation context.
3. **Stop at checkpoints for user approval.** When a phase defines a gate, checkpoint, or AskUserQuestion — stop and wait. Never auto-approve.
4. **Halt on failure and present error.** If a phase fails, stop immediately. Report what failed, what succeeded, and what the user can do. Do not retry silently or skip.
5. **Local agents by default.** Use Task tool for dispatch. External agents (Codex, interserve) require explicit user opt-in. Never silently escalate.
6. **Never enter plan mode autonomously.** Do not call EnterPlanMode during orchestration. If scope changes mid-execution, stop and ask the user.
</BEHAVIORAL-RULES>

## Phase 1: Quick Start

**1. Read Plan and Clarify**
- Read the work document completely, including any referenced links
- Ask clarifying questions now if anything is unclear
- Get user approval to proceed

**1b. Check for Prior Learnings** (skip if plan has `## Prior Learnings` section)

Extract 2-4 keywords from the plan title/goal, then run in parallel:
- `Grep: pattern="(title|tags|module):.*<keyword>" path=docs/solutions/ output_mode=files_with_matches -i=true`
- Also read `docs/solutions/patterns/critical-patterns.md` if it exists
- `cass search "<keywords>" --limit 3 --json --fast-only 2>/dev/null`
- File context (if plan references specific files): `cass context "<primary_file>" --json --limit 3 2>/dev/null` — surfaces recent sessions that touched the same files, showing what was learned/changed. Complements keyword search with file-level session history.

If matches found: read frontmatter (limit 30 lines) of matching files, present key insights. If no matches: proceed silently. This step is advisory — never blocks execution.

Fallback if both unavailable: `Task(subagent_type="pollard:learnings-researcher")`

**2. Setup Environment**
- `git pull` (trunk-based, commit directly to main)

**3. Create Todo List**
- Use TodoWrite to break plan into actionable tasks with dependencies
- Include testing and quality check tasks

## Phase 1b: Gate Check + Record

```bash
BEAD_ID=$(clavain-cli infer-bead "<input_document_path>")
if ! clavain-cli enforce-gate "$BEAD_ID" "executing" "<input_document_path>"; then
    echo "Gate blocked: run /pollard:flux-drive on the plan first, or set CLAVAIN_SKIP_GATE='reason' to override." >&2
    # Stop — do NOT proceed
fi
clavain-cli advance-phase "$BEAD_ID" "executing" "Executing: <input_document_path>" "<input_document_path>"
```

## Phase 2: Execute

**Task loop** — for each task in priority order:
- Refresh bead heartbeat if CLAVAIN_BEAD_ID set: `clavain-cli bead-heartbeat "$CLAVAIN_BEAD_ID" 2>/dev/null || true`
- Mark in_progress in TodoWrite
- Read referenced files, find similar patterns in codebase
- Implement following existing conventions; write and run tests
- Mark completed in TodoWrite
- Check off `[ ] → [x]` in the plan file (Edit tool)
- Evaluate incremental commit (see below)

**Incremental Commits**

Commit when: logical unit is complete with passing tests, about to switch contexts, or about to attempt risky changes.
Skip when: partial unit, tests failing, purely scaffolding, message would be "WIP".

```bash
git add <files for this logical unit>   # never git add .
git commit -m "feat(scope): description"
```

Incremental commits use no attribution footer — the final Phase 4 commit includes it.

**Follow Existing Patterns** — read plan references first, match naming exactly, grep for similar implementations.

**Test Continuously** — run tests after each significant change; fix failures immediately.

## Phase 3: Quality Check

**Sprint-aware skip:** If inside a sprint (`CLAVAIN_BEAD_ID` set and `bd state "$CLAVAIN_BEAD_ID" sprint` == `"true"`), skip this phase entirely — sprint Steps 6 (Test & Verify) and 7 (Quality Gates) handle testing and review. Proceed directly to Phase 4.

**Standalone mode** (no active sprint):

**Run quality checks:**
- Full test suite (npm test / pytest / go test / cargo test / etc.)
- Linting (per CLAUDE.md)

**Reviewer agents** — for risky/large changes, delegate to `/clavain:quality-gates` (composes flux-drive for agent triage). For cross-AI second opinion: `/pollard:interpeer <changed files or a description of the diff>` (quick mode is the default).

Run `/clavain:quality-gates` only for: large refactors (10+ files), security-sensitive changes, performance-critical paths, complex algorithms, or user-requested review. For most features: tests + linting + patterns is sufficient.

**Smoke test (conditional):** If the project has a detectable dev-server surface — a `dev`/`start` script in package.json, a listener named in README/AGENTS.md, or an obvious HTTP entrypoint — invoke the `smoke-test` skill against the top 1-3 user journeys before declaring Phase 3 complete. Skip silently when no server surface exists (CLI/library repos), when inside a sprint (sprint Step 6 covers it), or when the per-repo opt-out file `.claude/no-smoke-test` exists.

**Final checklist:**
- All TodoWrite tasks completed
- All tests pass; linting passes
- Code follows existing patterns; no console errors

**Persist vetting signals** (consumed by the auto-proceed authz gate in Phase 4; see `docs/canon/policy-merge.md`). Derive these from the **observed test outcome, not asserted unconditionally**: stamp ONLY when the checklist above actually passed. Set `TESTS_PASSED=1` when tests+linting passed (or `TESTS_PASSED=skip` when there is genuinely no test command); leave it unset/0 on any failure. Do NOT default it to 1.
```bash
if [[ -n "${CLAVAIN_BEAD_ID:-}" && ( "${TESTS_PASSED:-0}" == "1" || "${TESTS_PASSED:-0}" == "skip" ) ]]; then
  _tp=$([[ "${TESTS_PASSED}" == "skip" ]] && echo skipped || echo true)
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)"            --reason "work phase 3 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$(git rev-parse HEAD)" --reason "work phase 3 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" tests_passed="$_tp"                --reason "work phase 3 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true"         --reason "work phase 3 tests passed" 2>/dev/null || true
else
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] && bd set-state "$CLAVAIN_BEAD_ID" tests_passed="false" --reason "work phase 3 tests did not pass" 2>/dev/null || true
fi
```

## Phase 4: Ship

```bash
git add <changed-files>    # NOT git add .
git status && git diff --staged
git commit -m "feat(scope): description of what and why

Co-Authored-By: Claude <noreply@anthropic.com>"
git push
```

After pushing, register the implementation artifact:
```bash
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "implementation" "$(git rev-parse HEAD)" 2>/dev/null || true
```

**Record the routing outcome** (capability-routing doctrine Rule 7 — silent, fail-open). Skip this if `/clavain:quality-gates` ran for this bead — it already recorded the outcome. Set `_executor` to your model tier (`opus`/`sonnet`/`haiku`), `_author` to the plan author's tier if a plan drove this work (else same as `_executor`), and `_validator` to `self` unless a separate model validated:

```bash
if source "${CLAUDE_PLUGIN_ROOT}/hooks/lib.sh" 2>/dev/null; then
  interspect_root=$(_discover_interspect_plugin 2>/dev/null) || interspect_root=""
  if [[ -n "$interspect_root" ]] && source "${interspect_root}/hooks/lib-interspect.sh" 2>/dev/null; then
    _ctx=$(jq -nc --arg a "${_author}" --arg e "${_executor}" --arg v "${_validator:-self}" \
      --arg bead "${CLAVAIN_BEAD_ID:-}" \
      '{author_model:$a, executor_model:$e, validator_model:$v, criteria_total:0, criteria_failed:0, pass:true, escalation_count:0, session_source:"normal", bead:$bead, path:"work"}')
    _interspect_insert_evidence "${CLAUDE_SESSION_ID:-unknown}" "work" "plan_execution_outcome" "" "$_ctx" 2>/dev/null || true
  fi
fi
```

Summarize what was completed, note follow-up work, suggest next steps.
