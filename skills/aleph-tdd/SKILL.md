---
name: aleph-tdd
description: Implement, fix, or lock existing behavior with a failing regression or characterization test first (confirming it fails on a planted bug), then verify the minimal change against the full suite; supersedes intertest:test-driven-development.
---

# Aleph TDD — Test-Driven Development

Start by loading `clavain:aleph-verify` (invoke the skill in Claude Code, or read its installed `SKILL.md` in Codex) before starting the red-green cycle so its evidence rules govern the work. Reuse it if already loaded this session; recollection alone does not count. Never reuse stale check results.

## Red-Green-Refactor Discipline

1. **Bug fix entry:** For an existing bug, load `clavain:aleph-debug` first. Reproduce and diagnose root cause before writing the regression test.
2. **Write the failing test first:** For new behavior, bug fixes, and significant refactors, write a meaningful test and observe its expected failure before implementing. The failure must expose missing behavior, not a broken import, syntax error, or missing dependency. If it passes immediately, determine whether the behavior already exists or the assertion misses the bug.
3. **Bug-plant guard for existing-behavior tests:** Before trusting a new property, invariant, guard, or characterization test (or any test that passed on its first run), plant a temporary bug in production code that breaks the exact behavior the test names (flip the condition, return a default, drop the side effect), run the test, and confirm it fails with the expected message. Undo the change by hand (or test on a scratch copy) — never run a destructive git revert of shared work — then confirm it passes. Report the planted bug and failing output. A test that stays green with the bug planted is tautological; fix the test. This guard applies to tests over existing behavior and never excuses new behavior from writing its failing test first.
4. **Minimal implementation:** Write the smallest correct change that makes the failing test pass. Run the new test and inspect its output.
5. **Full documented suite:** Run the repository's documented test command (`pytest`, `bats`, `go test ./...`, `pnpm test`, or reproducible CI baseline check), even if the task named a single file. Task scope bounds the deliverable, not verification: a green file is not a green suite. Report every failure by name, including pre-existing ones — omitting a red test falsifies the report.
6. **Refactor while green:** Clean up only while tests remain green, re-verifying after the final edit.

## Test Quality & Proportionate Risk

- Express observable contracts and edge cases; prefer real components over mocks that merely mirror implementation details. Do not add production-only seams solely to test mocks.
- Choose verification proportionate to risk: reversible prose or config edits need their schema/structural validators, not artificial behavioral tests.
- User instructions and runtime policy govern procedure; do not invent extra approval rituals for already-authorized exceptions while preserving repository-required checks and independent review.

## References (Load on Demand)

- [references/examples-and-troubleshooting.md](references/examples-and-troubleshooting.md) — test shapes, red-green examples, diagnosing hard-to-test dependencies.
- [references/writing-good-tests.md](references/writing-good-tests.md) — writing durable assertions, avoiding mock-mirroring and test anti-patterns.
- [references/defect-and-boundary-patterns.md](references/defect-and-boundary-patterns.md) — author-side test patterns for logic/spec drift, security boundaries (fail-closed `INCOMPLETE` scan guardrail), concurrency races, contracts, spend/quota limits, and failure paths.

## Completion Gate

Before claiming completion, committing, opening a PR, or handing off, verify fresh post-edit results under `clavain:aleph-verify`. An observed red-first failure already proves the regression test catches the bug; do not repeat it via destructive git reverts. Local test output never replaces required independent review or real host/device/production evidence — report missing evidence explicitly and keep its gate open.

Legacy compatibility: supersedes `intertest:test-driven-development`.
