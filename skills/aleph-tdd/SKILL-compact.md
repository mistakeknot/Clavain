---
name: aleph-tdd
description: Red-green-refactor workflow with bug-plant guard and full-suite verification; supersedes intertest:test-driven-development.
---

# Aleph TDD (Compact)

1. Load `clavain:aleph-verify` first (and `clavain:aleph-debug` first for any bug fix).
2. **Red:** Write a meaningful failing test and observe it fail for the right reason (missing behavior, not broken setup).
3. **Bug-plant guard:** For guard/invariant/characterization tests or tests passing on first run, plant a targeted production bug on a scratch copy or hand-reverted edit, confirm the test fails with the expected message, restore, confirm green, and report the planted bug and failing output. Never destructively revert shared work, and never let this guard excuse new behavior from test-first.
4. **Green:** Implement the smallest correct fix, verify the targeted test, then run the repository's full documented test suite (`pytest`, `bats`, `go test`, `pnpm test`, or CI baseline). Report every failing test by name.
5. **Refactor:** Only while green; prefer real components and observable contracts over mocks.
6. Verify fresh post-edit output under `clavain:aleph-verify`; never treat local tests as replacing independent review or live host/device evidence.

Load [references/examples-and-troubleshooting.md](references/examples-and-troubleshooting.md), [references/writing-good-tests.md](references/writing-good-tests.md), or [references/defect-and-boundary-patterns.md](references/defect-and-boundary-patterns.md) (defect & security-boundary patterns) when needed. Replaces `intertest:test-driven-development`.
