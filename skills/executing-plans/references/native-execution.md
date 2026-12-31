# Native execution

Native execution (Step 2B, the default) implements every task in this session:
no implementer or reviewer per task, one independent review of the whole branch
at the end. The brief is the spec, the ledger is your memory, test-first work is
the per-task gate and the final reviewer is the second pair of eyes. A fully
specified plan runs well on a mid-tier session model. Prefer
Subagent-Driven mode in `clavain:executing-plans` when a review gate per task is wanted or
the plan is long enough that later tasks would run on a compacted context.

## Setup

- **Branch before your first edit.** Never start implementation on `main`/`master`
  without explicit consent: run `git branch --show-current` and switch to a
  feature branch or worktree before touching any file (name the branch in your
  final message). "Execute the plan" or "go ahead" is consent to do the work,
  not to commit on `main`.
- Run `bash scripts/sdd-workspace PLAN_FILE` by its absolute path from the
  working tree you're executing in (never `cd` into the skill directory). It
  prints this plan's git-ignored directory,
  `<repo-root>/.clavain/sdd/<plan-basename>-<hash>/`, which holds the ledger, briefs,
  test logs and review packages. Another plan's directory is never yours. The
  workspace and ledger format are shared across Native and Subagent-Driven modes, so a
  plan can change executors mid-flight.
- The ledger is `<workspace>/progress.md`; its first line is
  `# SDD ledger — plan: <plan file path>`. If that line names your plan, every
  `Task <N>: complete` task is done: trust the ledger and `git log` over your own
  recollection after compaction and resume at the first unrecorded task. A ledger
  naming a different plan belongs to that plan; leave it and start fresh.
  `git clean -fdx` destroys the workspace; recover completed tasks from `git log`
  (rulings and deferred minors are not in git and are lost).
- Read the plan once, its Global Constraints and its Spec. Plan conflicts resolve
  against the spec; with no reachable spec, ledger that rulings are provisional.
- Pre-flight scan: for each task that consumes what an earlier task produces
  (see the Interfaces blocks), write one ledger row comparing the two and rule
  on any conflict. A plan whose tasks share nothing gets
  `Pre-flight: no shared interfaces`.

## Task loop

1. `bash scripts/task-start PLAN_FILE N` (run by its absolute path from the
   working tree you're executing in) prints the brief path and BASE in one
   call. Read the brief every time; memory is a summary, the brief has the
   values. Mark the task in progress in the project tracker.
2. Work the steps in order under `clavain:aleph-tdd`. Run every
   command and compare its output with the plan's `Expected:` line. Code wrong:
   use `clavain:aleph-debug`; never patch the symptom. Plan wrong:
   rule on the smallest change that satisfies the spec and ledger
   `Task <N>: Ruling: <finding> — <decision and why> — <cost if wrong>`. Commit as
   the plan says; the review range is BASE..HEAD, never `HEAD~1`.
3. Completion contract, with evidence from this session: every named test exists
   and ran, the final run passed, every `Expected:` line and `<verify>` block was
   checked against real output, and every deviation has a ledgered ruling.
   `clavain:aleph-verify` governs the claim.
4. `bash scripts/task-done PLAN_FILE N BASE -- <test command>` (run by its
   absolute path from the working tree you're executing in) runs the full
   suite (or the plan's declared gate), keeps the full log in the workspace and, only on success, appends
   `Task <N>: complete (commits <base7>..<head7>, tests: <command> → exit 0 — <last line> (log: task-<N>-tests.log))`.
   A failing run records nothing.

Redirect long output to the workspace and read its tail. Append ledger lines in
the same call as the work they record.

## Final review

Before building the review package, finish the plan's closing sections. The last
task's brief ends at the first plan-level heading after it (`task-brief` names
it), so nothing from there on is in any brief. Read those sections and run every
check they name, comparing each `Expected:` line; fix any failure before
building the package. Plan-authoring notes (self-review, execution handoff) are
not steps.

Run `bash scripts/review-package PLAN_FILE MERGE_BASE HEAD` by its absolute path
from the working tree you're executing in
(MERGE_BASE is Task 1's recorded BASE, else the merge base with the default
branch). Resolve
the review role through routing with `--producer-identity` and dispatch it with
`code-review-discipline/code-reviewer.md`, the package path, plan and spec paths,
the plan's Review Focus verbatim and a pointer to the ledger's `Ruling:` lines.
Your own read of the diff does not replace it. If no independent reviewer can
run, ledger `Final review: blocked (<reason>)` and keep the gate open.

Re-grade findings by effect: what a reasonable user gets if it ships, not whether
the spec named the input. Each item on the reviewer's "Declined to judge" list is
a ruling you ledger. Then:

- **Critical and Important:** fix them in one pass. Each fix gets a test that
  fails first, then passes, then a green suite; ledger
  `Final: fixed <finding> — <test> RED→GREEN, suite <N>/<N>`. You may not
  leave one with a ruling. Then dispatch one scoped re-review of the fix
  range with `re-review-prompt.md` on the same
  seat, passing the plan as the brief, the ledger's `Final:` lines as the
  report and the final Critical/Important findings; it may not be you. No
  further rounds: a Critical or Important finding still open stops the run.
  Ledger `Final review: escalated (<findings>)` and escalate it to a human as a
  blocker, with the findings verbatim, each with its trigger and consequence.
- **Minor:** ledger `Final: minor (deferred): <one-liner>`; do not fix it.

## Finish

List every `Ruling:` line (with its cost if wrong) and every deferred minor in
the final report. Once every Critical and Important finding is fixed and
re-reviewed clean, or a human has ruled on it, and the fixes are committed, delete
this plan's workspace directory, then use `clavain:land`.

| Excuse | Reality |
|--------|---------|
| "They said implement it, and the repo is on main, so main is fine" | The request is to do the work, not where to put it. Branch first; they merge when they're ready. |
| "I remember what Task N says" | You remember a summary. Read the brief. |
| "The plan is wrong, I'll just do the right thing" | Do it and ledger the ruling; an unledgered deviation is a secret decision. |
| "I'll write the ledger after a few tasks" | Compaction does not wait. One line per task, with its commit. |
| "I read my diff carefully; the final review is redundant" | Same author, same blind spots. |
| "The reviewer said Minor" | The label may grade the spec's silence. Grade the effect. |
