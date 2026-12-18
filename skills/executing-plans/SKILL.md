---
name: executing-plans
description: Execute written implementation plans or parallel independent tasks across three modes — Native (default, in-session with ledger and final independent review), Subagent-Driven (fresh implementer + per-task review + 5-round fix loop + final review), and Parallel Agents (2+ independent domains with no shared state, plus coordinator burn discipline). This is the execution engine; /execute-plan is the gated entry that wraps it.
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. The compact version preserves all three execution modes, stop conditions, and coordinator seat recipes. -->

# Executing Plans

Unified execution engine consolidating `executing-plans`, `subagent-driven-development`, and `dispatching-parallel-agents`.

Announce this skill (with mode: **Native** | **Subagent-Driven** | **Parallel Agents**), read the supplied plan or task list, and check current files and repository instructions. Treat the plan as intent; resolve material contradictions before dependent work. Preserve unrelated changes. Use the existing project tracker.

Follow `docs/canon/reasoning-routing.md` from the selected installation. Record reasons and rationale, resolve the execution role, and preserve frontier planning and independent review requirements. Hand off only with decisions, constraints, verification and escalation conditions. Missing authentication is an operational blocker, not permission to change the required reviewer or destination.

## Mode Selection

| Mode | When to use | Key mechanism |
|------|-------------|---------------|
| **Native** *(default)* | Written plan executed in this session with one independent whole-branch review at the end. | `scripts/task-start` / `scripts/task-done`, [native-execution.md](references/native-execution.md). |
| **Subagent-Driven** | Written plan with mostly independent tasks needing fresh subagent context and a review gate per task (survives long plans). | `scripts/sdd-workspace`, `scripts/task-brief`, `scripts/review-package`, [implementer-prompt.md](implementer-prompt.md), [task-reviewer-prompt.md](task-reviewer-prompt.md), [re-review-prompt.md](re-review-prompt.md). |
| **Parallel Agents** | 2+ independent failures or tasks with different root causes and no shared state or sequential dependency, or coordinating concurrent threads/workers. | Explicit model-pinned concurrent dispatches + Coordinator Burn Discipline & seat recipes. |

Native and Subagent-Driven share the exact same workspace and ledger (`.clavain/sdd/<plan-basename>/progress.md`), so a plan can switch between them mid-flight. If a companion `.exec.yaml` exists or the project has `.claude/clodex-toggle.flag`, also read [execution-modes.md](references/execution-modes.md) before dispatch. Pattern F runs also require [pattern-f-contracts.md](references/pattern-f-contracts.md). Use only authorized delegation and available host capabilities.

---

## Shared Execution & Stop Rules

For each logical task: mark progress, implement the specified behavior, run the meaningful checks, inspect their results and preserve review evidence. Use `intertest:test-driven-development` for behavior changes. Execute continuously within the existing authorization — do not pause between tasks for check-ins or progress summaries. Rule on conflicts, ambiguities and plan defects against the spec and ledger each ruling as `Ruling: <decision> — <why> — <cost if wrong>`.

Stop and ask only for:
- an irreversible or destructive operation,
- a security-sensitive action,
- a side effect outside the worktree that needs authority (merge, shared push, publish),
- a decision that changes authorized scope,
- missing information or authority (including an auth-gated interactive step),
- a checkpoint the plan or user explicitly requires,
- a Critical or Important finding still open after the final review's re-review, or
- a plan so broken that every path is a guess.

Done when the task's checks have been inspected and its progress and review evidence recorded, or a stop condition has been reported.

Verification blocks require a zero process exit as well as the declared expectation. Reject unknown expectation syntax; output text never overrides a nonzero exit. Missing tools, malformed inputs or unavailable services are UNVERIFIABLE. Keep unavailable evidence classified as UNVERIFIABLE.

Validate all required outcomes and consumer connections after implementation. Source presence is not invoked behavior. Retain fresh host, play, device or production evidence where the plan requires it. Incomplete must-haves remain open; do not mark a task accepted from structural checks alone.

Done when every required outcome and consumer connection has acceptance evidence, with incomplete must-haves left open.

Fix bugs and blockers introduced by this work within scope. Two demonstrated capability failures require policy escalation; a disproven premise requires immediate escalation. While a stop awaits an answer, continue unaffected work.

Use `clavain:land` after verification and required independent review. Commit and push when already authorized; publication retains its own authority. Close only tasks whose required implementation and acceptance evidence exists.

---

## Mode A: Native Execution (Default)

Implement every task in this session, keep the plan's ledger with this skill's `scripts/task-start` and `scripts/task-done` (invoke them through `bash`), then get one independent whole-branch review. Read [native-execution.md](references/native-execution.md) before Task 1.

---

## Mode B: Subagent-Driven Development

Execute a plan by dispatching a fresh implementer per task, one task review (spec compliance, then quality) after each, and one independent whole-branch review at the end. You coordinate; subagents write and review the code.

**Core principle:** fresh subagent per task + task review + final review, with a ledger that survives compaction. Tightly coupled tasks: brainstorm or work manually.

### Setup

- Work in an isolated worktree; never start on main/master without explicit consent.
- `bash scripts/sdd-workspace PLAN_FILE` prints this plan's git-ignored directory, `<repo-root>/.clavain/sdd/<plan-basename>/`, holding the ledger, briefs, reports and review packages. Another plan's directory is never yours.
- The ledger is `<workspace>/progress.md`, first line `# SDD ledger — plan: <plan file path>`. If it names your plan, tasks with a `Task <N>: complete` line are done; resume at the first without one, or at the next fix round of a task mid-loop. After compaction trust the ledger and `git log` over recollection. A ledger naming another plan is not yours.
- Read the plan once, its Global Constraints and its `Spec:`. With no reachable spec, ledger that rulings are provisional. Track tasks in the project tracker.
- **Pre-flight scan** before Task 1: write a ledger table with one row per pair of tasks sharing a file or interface (what one produces against what the other consumes) and one row per task (its tests against its code, its files against later tasks). Include anything the plan mandates that the review rubric calls a defect. Rule on every finding beside its row. "Clean" without rows is not a scan.

### Roles and Models

Resolve every seat through Clavain routing (`docs/canon/reasoning-routing.md`) and dispatch with an explicit model; an omitted model silently inherits the session's. Implementers: `routine-execution` when the brief fully specifies the change, `deep-execution` when it needs design judgment. Task reviewers and re-reviewers: `validation` with `--producer-identity`. Fix rounds 4–5 and the final review take the more capable seat. Turn count beats token price: the cheapest model often costs more on multi-step work.

Implementers and reviewers never dispatch subagents; every review seat already exists. Never run implementers in parallel. Hand artifacts over as files: what you paste stays in your context for the rest of the session.

### Per Task

1. **Dispatch.** Record `BASE=$(git rev-parse HEAD)`. `bash scripts/task-brief PLAN_FILE N` prints the brief path. Dispatch [implementer-prompt.md](implementer-prompt.md) with one line on where the task fits, the brief path ("read first; its values are verbatim"), interfaces and rulings from earlier tasks, your resolution of any ambiguity, and the report path (`task-N-report.md` beside the brief). Never paste prior-task history or make the implementer read the whole plan. **Batch** several small same-shape edits into one brief, one dispatch and one review.
2. **Handle the status.** DONE: review. DONE_WITH_CONCERNS: address correctness or scope concerns first. NEEDS_CONTEXT: supply it and re-dispatch. BLOCKED: add context, move to a more capable seat, split the task, or rule on the plan defect. Never retry unchanged. Answer questions fully before work proceeds.
3. **Review.** `bash scripts/review-package PLAN_FILE BASE HEAD` (never `HEAD~1`) prints a package path. Dispatch [task-reviewer-prompt.md](task-reviewer-prompt.md) with the brief, report and package paths and the plan's Global Constraints copied verbatim. Never tell a reviewer what not to flag. Resolve each "⚠️ Cannot verify from diff" item yourself; a real gap is a spec failure.
4. **Fix loop.** Triggered by spec ❌, any Critical or Important finding, or a confirmed ⚠️ gap. Minors go to the ledger as `Task <N>: minor (deferred): <one-liner>`. A plan-mandated finding gets a ledgered ruling before any fix. A round is one fix dispatch plus one scoped re-review, five rounds at most:
   - Rounds 1–3 resume the original implementer with the findings verbatim (or dispatch a fresh one with the brief, report and findings).
   - Rounds 4–5 dispatch a fresh implementer on a more capable seat: "A prior implementer attempted this task [N] times; you own it now."
   - The fix report must name the covering tests, command and output. Then run `review-package PLAN_FILE FIX_BASE HEAD` and dispatch [re-review-prompt.md](re-review-prompt.md). Out-of-scope observations become deferred minors.
   - Ledger `Task <N>: fix round <R>/5 (<X> addressed, <Y> open — <one-liners>; commits <a7>..<b7>)`. Never fix code yourself.
   - **Breaker:** after round 5, adjudicate each open finding. Wrong, contestable or real-but-isolated: `Task <N>: parked — <finding> — Ruling: <why>`. Load-bearing: rule on the smallest unblocking change and carry it into the next dispatch. Adjudicate only at the cap.
5. **Complete.** Ledger `Task <N>: complete (commits <base7>..<head7>, review clean)` or `…, <K> parked)`, then close the tracker item. Never advance with an open Critical or Important finding that is neither fixed nor parked.

### Final Review and Finish

`bash scripts/review-package PLAN_FILE MERGE_BASE HEAD` (Task 1's BASE, else the merge base with the default branch), then dispatch `clavain:code-review-discipline`'s [code-reviewer.md](../code-review-discipline/code-reviewer.md) on the most capable independent seat with the package, plan, spec, Review Focus and the ledger's deferred-minor, parked and `Ruling:` lines. If no independent reviewer can run, ledger `Final review: blocked (<reason>)` and keep the gate open. Findings get ONE fix dispatch with the whole list and one scoped re-review; there is no second wave. A Critical or Important finding still open after that re-review is not yours to rule on: ledger `Final review: escalated (<findings>)`, stop, and escalate it to a human as a blocker with the findings verbatim, each with its trigger and consequence. Residual Minors get breaker-style adjudication. Each item on the reviewer's "Declined to judge" list is a ruling you ledger.

Report every ledger `Ruling:` line with its cost if wrong under "Rulings I made"; a ruling that dies with the workspace was made in secret. Once the review is clean and fixes are committed, delete this plan's workspace (not its siblings) and use `clavain:land`.

### Red Flags (Subagent-Driven)

| Excuse | Reality |
|--------|---------|
| "Close enough on spec" | Spec gaps mean not done. Fix, or reach the cap and adjudicate. |
| "I'll fix it myself" | Controller fixes pollute your context and skip review. |
| "One more round will converge" | Past the cap the failure is structural. Adjudicate. |
| "This finding is obviously wrong" | Adjudicate only at the cap, and ledger it. |
| "The fix was small, skip re-review" | Unreviewed fixes are how regressions land. |
| "The ledger is overhead" | Controllers without one re-dispatched finished tasks after compaction. |
| "The implementer's own reviewer is extra assurance" | A duplicate seat; flag it as a defect. |

---

## Mode C: Parallel Agents & Coordinator Burn Discipline

**Core principle:** One agent per independent problem domain. Let them work concurrently.

### When to Use / Not Use

- **Use:** 3+ (or 2+) failures or tasks with different root causes, no shared state, each problem self-contained.
- **Skip:** Failures are related (fix one might fix others), agents would edit same files, or you don't know what's broken yet.

### The Pattern

1. **Identify Independent Domains:** Group by what's broken (e.g., File A = tool approval flow, File B = batch completion, File C = abort). Each must be independent.
2. **Focused Agent Tasks:** Each agent gets specific scope, clear goal, constraints ("Do NOT change production code"), and expected output format (summary of root cause and changes). Never paste your session history.
3. **Dispatch in Parallel:** Every spawn names a model — execution `model: sonnet`, validation `model: opus`, frontier-in-the-loop `model: inherit` (routing doctrine, `commands/model-routing.md`). Unpinned spawns inherit the session model. Multiple dispatch calls in one response run in parallel; one per response runs sequentially.
   ```typescript
   Task("Fix agent-tool-abort.test.ts failures", model="sonnet")
   Task("Fix batch-completion-behavior.test.ts failures", model="sonnet")
   Task("Fix tool-approval-race-conditions.test.ts failures", model="sonnet")
   // All three run concurrently
   ```
4. **Review and Integrate:** Read each summary → verify fixes don't conflict → run full test suite → spot check for systematic errors.

### Agent Prompt Structure

```markdown
Fix the 3 failing tests in src/agents/agent-tool-abort.test.ts:

1. "should abort tool with partial output capture" - expects 'interrupted at' in message
2. "should handle mixed completed and aborted tools" - fast tool aborted instead of completed
3. "should properly track pendingToolCount" - expects 3 results but gets 0

These are timing/race condition issues. Your task:
1. Read the test file and understand what each test verifies
2. Identify root cause - timing issues or actual bugs?
3. Fix (replace arbitrary timeouts with event-based waiting, fix bugs, adjust expectations)

Do NOT just increase timeouts.
Return: Summary of what you found and what you fixed.
```

### Prompt Mistakes

- **Too broad:** "Fix all the tests" → agent gets lost. Use: "Fix agent-tool-abort.test.ts"
- **No context:** "Fix the race condition" → agent doesn't know where. Paste error messages.
- **No constraints:** Agent might refactor everything. Add: "Do NOT change production code"
- **Vague output:** "Fix it" → you don't know what changed. Use: "Return summary of root cause and changes"

### Orchestration Patterns

- **Parallel Specialists:** 3+ independent modules, no shared files — launch all `Task(...)` calls in one message.
- **Pipeline:** Sequential handoff when tasks have strict data dependencies (Agent 1 design → Agent 2 implement → Agent 3 tests).
- **Fan-out / Fan-in:** N agents examine the same question from different perspectives (security, performance, UX) → synthesize findings.
- **Cross-AI Variant:** For well-scoped implementation tasks with clear file lists and separate sandboxes, delegate via `clavain:delegate-work` (or `/clavain:interserve`); keep deep cross-file architecture and exploratory investigation in Claude.

### Coordinator Burn Discipline

Applies while you coordinate threads or workers (owner ruling 2026-09-25). Cost scales with context size times calls: over half of measured Claude burn was cache reads, and most of it came from calls carrying more than 100k context.

1. Hand off or compact at 80-100k context, for yourself and for workers. Do not run to the ~165k limit.
2. Workers report only DONE or BLOCKED. Wait on a thread instead of checking in; answer batched reports in one reply.
3. Waits and wakeups stay under 270s or go to 1200s or more. A ~300s wait expires the 5-minute cache and rewrites it in full.
4. Run at most 2-3 concurrent workers per coordinator; stagger the rest.
5. Relaying, waiting and status work runs on Sonnet: dispatch it with `"${CLAVAIN_SELECTED_ROOT:?}/scripts/dispatch.sh" --role coordination`, or hand the relay stage to a Sonnet thread. Spawn a new coordinator thread on its own seat and pass the seat in its spawn prompt: `(seat="$(mktemp)"; trap 'rm -f "$seat"' EXIT; if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role coordinator-seat --project "$project_slug" --seat-out "$seat"); then bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" --prompt "…Seat: $(cat "$seat")"; else echo "Coordinator routing failed; no thread spawned" >&2; fi)`. A running session cannot change its own model. Planning and review keep their roles.
6. Broad searches and log dumps run in a subagent, so your context carries only the conclusion.
7. Keep reports and messages terse: output costs five times input.
8. Resolve a bb worker lane before spawning: `if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role lane --lineage "$coordinator_id" --project "$project_slug"); then bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" …; else echo "Lane routing failed; no thread spawned" >&2; fi`. The resolver prints nothing on a non-zero exit. Frontier lanes use `--role frontier-planning`, or `plan-review` / `validation` with `--producer-identity` from the producer's receipt.
9. Until Quilan carry-forward ships, a pinned coordinator's self-handoff passes its own seat. Set `seat_json` to the JSON after "Seat: " in your own spawn or handoff prompt, then run `if P="$(jq -er '.provider | strings | select(length > 0)' <<<"$seat_json")" && M="$(jq -er '.model | strings | select(length > 0)' <<<"$seat_json")" && E="$(jq -er '.reasoning_level | strings | select(length > 0)' <<<"$seat_json")"; then bb handoff --self --to "$P" --model "$M" --effort "$E" --instructions "Seat: $seat_json" …; else echo "No Seat block; not handing off" >&2; fi`. Each handoff passes the Seat block on, so every generation has it. A coordinator spawned before `--seat-out` has no Seat block: report it and do not guess. Never type model literals on spawn or handoff lines.
10. Campaign sessions (`CLAVAIN_POLICY_PROFILE` set to a nonempty value other than `default`) must supply campaign-scoped context. `CLAVAIN_DECISION_CONTEXT` is inherited unless `--context-file` overrides it. Governed roles do not probe the pool; capacity handling stays in dispatch. A stderr `fallback` line naming the head and chosen seat means the spawn used a fallback seat.

Per `config/fleet-policy.yaml`, `gpt-6.2-astra` and `gpt-6.2-sol` are forbidden as primary or fallback models; use `gpt-6.3-astra` when Claude is exhausted. Note: `route-spawn` currently refuses only `gpt-5.6-sol` in code and `config/routing.yaml` still contains legacy forbidden `gpt-6.2-*` fallback entries until routing migration completes — verify the resolved model before spawning and stop rather than launching any forbidden `gpt-6.2-*` seat. `gpt-6.1-sol` is allowed where policy permits. With no eligible seat, route-spawn exits 3: report it and do not spawn. A family counts as exhausted by bb's own rule (the pool `switchThreshold`) only when every up Claude account has an active family window.

Measure with `scripts/burn-report.py --since <ISO time>`: weighted burn by thread lineage, model, hour and context size, plus the 5-hour pace.

---

## Integration

- **clavain:writing-plans** creates the plan this skill executes
- **clavain:code-review-discipline** supplies the final review template
- **intertest:test-driven-development** governs implementation work
- **clavain:land** finishes the branch
- **clavain:delegate-work** (and `/clavain:interserve`) routes external/delegated implementers while Claude orchestrates
