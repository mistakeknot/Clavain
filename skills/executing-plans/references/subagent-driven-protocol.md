# Subagent-Driven Development Protocol

On-demand detailed protocol, setup, 5-round fix loop, breaker rules, and red-flag table for `skills/executing-plans/SKILL.md` (`Mode B: Subagent-Driven Development`).

**Core principle:** fresh subagent per task + task review + final review, with a ledger that survives compaction. Tightly coupled tasks: brainstorm or work manually.

## Setup

- Work in an isolated worktree; never start on main/master without explicit consent (branch before your first edit).
- Run `bash scripts/sdd-workspace PLAN_FILE` (and all helper scripts below) by absolute path from the working tree you're executing in. It prints this plan's git-ignored directory, `<repo-root>/.clavain/sdd/<plan-basename>-<hash>/`, holding the ledger, briefs, reports, and review packages. Another plan's directory is never yours.
- The ledger is `<workspace>/progress.md`, first line `# SDD ledger — plan: <plan file path>`. If it names your plan, tasks with a `Task <N>: complete` line are done; resume at the first without one, or at the next fix round of a task mid-loop. After compaction trust the ledger and `git log` over recollection. A ledger naming another plan is not yours.
- Read the plan once, its Global Constraints, and its `Spec:`. With no reachable spec, ledger that rulings are provisional. Track tasks in the project tracker.
- **Pre-flight scan** before Task 1: write a ledger table with one row per pair of tasks sharing a file or interface (what one produces against what the other consumes) and one row per task (its tests against its code, its files against later tasks). Include anything the plan mandates that the review rubric calls a defect. Rule on every finding beside its row. "Clean" without rows is not a scan.

## Roles and Models

Resolve every seat through Clavain routing (`docs/canon/reasoning-routing.md`) and dispatch with an explicit model; an omitted model silently inherits the session's. Implementers: `routine-execution` when the brief fully specifies the change, `deep-execution` when it needs design judgment. Task reviewers and re-reviewers: `validation` with `--producer-identity`. Fix rounds 4–5 and the final review take the more capable seat. Turn count beats token price: the cheapest model often costs more on multi-step work.

Implementers and reviewers never dispatch subagents; every review seat already exists. Never run implementers in parallel. Hand artifacts over as files: what you paste stays in your context for the rest of the session.

## Per-Task Loop

1. **Dispatch.** Record `BASE=$(git rev-parse HEAD)`. `bash scripts/task-brief PLAN_FILE N` prints the brief path. Dispatch [implementer-prompt.md](../implementer-prompt.md) with one line on where the task fits, the brief path ("read first; its values are verbatim"), interfaces and rulings from earlier tasks, your resolution of any ambiguity, and the report path (`task-N-report.md` beside the brief). Never paste prior-task history or make the implementer read the whole plan. **Batch** several small same-shape edits into one brief, one dispatch, and one review.
2. **Handle the status.**
   - `DONE`: proceed to review.
   - `DONE_WITH_CONCERNS`: address correctness or scope concerns first.
   - `NEEDS_CONTEXT`: supply it and re-dispatch.
   - `BLOCKED`: add context, move to a more capable seat, split the task, or rule on the plan defect. Never retry unchanged. Answer questions fully before work proceeds.
3. **Review.** `bash scripts/review-package PLAN_FILE BASE HEAD` (never `HEAD~1`) prints a package path. Dispatch [task-reviewer-prompt.md](../task-reviewer-prompt.md) with the brief, report, and package paths and the plan's Global Constraints copied verbatim. Never tell a reviewer what not to flag. Resolve each "⚠️ Cannot verify from diff" item yourself; a real gap is a spec failure.
4. **Fix loop.** Triggered by spec ❌, any Critical or Important finding, or a confirmed ⚠️ gap. Minors go to the ledger as `Task <N>: minor (deferred): <one-liner>`. A plan-mandated finding gets a ledgered ruling before any fix. A round is one fix dispatch plus one scoped re-review, five rounds at most:
   - **Rounds 1–3:** resume the original implementer with the findings verbatim (or dispatch a fresh one with the brief, report, and findings).
   - **Rounds 4–5:** dispatch a fresh implementer on a more capable seat: *"A prior implementer attempted this task [N] times; you own it now."*
   - The fix report must name the covering tests, command, and output. Then run `bash scripts/review-package PLAN_FILE FIX_BASE HEAD` and dispatch [re-review-prompt.md](../re-review-prompt.md). Out-of-scope observations become deferred minors.
   - Ledger `Task <N>: fix round <R>/5 (<X> addressed, <Y> open — <one-liners>; commits <a7>..<b7>)`. Never fix code yourself.
   - **Breaker:** after round 5, adjudicate each open finding. Wrong, contestable, or real-but-isolated: `Task <N>: parked — <finding> — Ruling: <why>`. Load-bearing: rule on the smallest unblocking change and carry it into the next dispatch. Adjudicate only at the cap.
5. **Complete.** Ledger `Task <N>: complete (commits <base7>..<head7>, review clean)` or `…, <K> parked)`, then close the tracker item. Never advance with an open Critical or Important finding that is neither fixed nor parked.

## Final Review and Finish

Before building the final review package, finish the plan's closing sections. The last task's brief ends at the first plan-level heading after it (`task-brief` names it), so nothing from there on is in any brief. Read those sections, run every check they name against its `Expected:` line, and resolve any failure before building the package; plan-authoring notes (self-review, execution handoff) are not steps.

`bash scripts/review-package PLAN_FILE MERGE_BASE HEAD` (Task 1's BASE, else the merge base with the default branch), then dispatch `clavain:code-review-discipline`'s [code-reviewer.md](../../code-review-discipline/code-reviewer.md) on the most capable independent seat with the package, plan, spec, Review Focus, and the ledger's deferred-minor, parked, and `Ruling:` lines. If no independent reviewer can run, ledger `Final review: blocked (<reason>)` and keep the gate open.

Findings get **ONE** fix dispatch with the whole list and **ONE** scoped re-review; there is no second wave. A Critical or Important finding still open after that re-review is not yours to rule on: ledger `Final review: escalated (<findings>)`, stop, and escalate it to a human as a blocker with the findings verbatim, each with its trigger and consequence. Residual Minors get breaker-style adjudication. Each item on the reviewer's "Declined to judge" list is a ruling you ledger.

Report every ledger `Ruling:` line with its cost if wrong under "Rulings I made"; a ruling that dies with the workspace was made in secret. Once the review is clean and fixes are committed, delete this plan's workspace (not its siblings) and use `clavain:land`.

## Red Flags (Subagent-Driven)

| Excuse | Reality |
|--------|---------|
| "Close enough on spec" | Spec gaps mean not done. Fix, or reach the cap and adjudicate. |
| "I'll fix it myself" | Controller fixes pollute your context and skip review. |
| "One more round will converge" | Past the cap the failure is structural. Adjudicate. |
| "This finding is obviously wrong" | Adjudicate only at the cap, and ledger it. |
| "The fix was small, skip re-review" | Unreviewed fixes are how regressions land. |
| "The ledger is overhead" | Controllers without one re-dispatched finished tasks after compaction. |
| "The implementer's own reviewer is extra assurance" | A duplicate seat; flag it as a defect. |
