---
name: aleph-debug
description: Systematic root-cause debugging before proposing any fix — use on bugs, test failures, build failures, or unexpected behavior; supersedes intertest:systematic-debugging.
---

# Aleph Debug — Systematic Root-Cause Investigation

**Core principle:** Always find root cause before attempting fixes. Symptom fixes are failure.

## The Iron Law

```
NO FIXES WITHOUT ROOT CAUSE INVESTIGATION FIRST
```

Do not propose fixes until Phase 1 completes. This applies even under time pressure or when a "quick fix" seems obvious.

## The Four Phases

Complete each phase before advancing. Keep an investigation notebook during debugging using [references/investigation-notebook.md](references/investigation-notebook.md).

### Phase 1: Root Cause Investigation
1. **Read errors completely:** Full stack trace, error codes, file paths, line numbers. *Done when:* exact symptom and location are recorded.
2. **Reproduce consistently:** Build one fast command (aiming for seconds) that exposes the exact bug. For intermittent failures, run a bounded loop recording `failures/runs`, attempt limit, and elapsed time. Withhold causal explanations until this command is established. *Done when:* executed command, rate, and timing are recorded.
3. **Check recent changes:** `git diff`, recent commits, dependency/config/env deltas. *Done when:* candidate deltas are recorded.
4. **Instrument component boundaries (multi-layer systems):** Log inputs, outputs, and env/config across each boundary to pinpoint which layer fails. Tag every temporary diagnostic log or block with `DEBUG-TEMP:` so cleanup finds every site via `rg -n --hidden 'DEBUG-TEMP:' .`. *Done when:* failing boundary is isolated (or confirmed single-component) and all temporary logs carry `DEBUG-TEMP:`.
5. **Trace data flow backward:** Trace bad values to their origin rather than patching the symptom site (see [references/root-cause-tracing.md](references/root-cause-tracing.md)). *Done when:* origin is traced or confirmed local.
6. **Shrink the failing case:** Remove inputs/setup one piece at a time while preserving the failure. *Done when:* reduced command and its failure rate are recorded.

### Phase 2: Pattern Analysis
1. Locate a comparable working path in the codebase and read reference implementations completely (do not skim).
2. List every difference between working and failing paths, however small.
3. Enumerate required dependencies, config, permissions, and environment assumptions.
*Done when:* working reference and explicit difference list are recorded.

### Phase 3: Ranked Hypotheses & Controlled Testing
1. **Rank 3 to 5 guesses** in the investigation notebook before testing any, each with a falsifiable prediction and disproof criterion.
2. **Test minimally:** One variable at a time against the Phase 1 command.
3. **Record verdicts:** Mark each hypothesis `supported`, `ruled out`, or `inconclusive` (never delete ruled-out entries). Restore experimental edits before testing the next guess. If the list exhausts, return to Phase 1 evidence gathering.
4. **Be explicit about unknowns:** State "I don't understand X" and gather evidence rather than guessing.

### Phase 4: Implementation & Verification
1. **Failing regression test:** Follow `clavain:aleph-tdd` to capture the reduced failing case before fixing.
2. **Single root-cause fix:** Address the evidenced cause in one focused change — no bundled refactors or "while I'm here" edits.
3. **Verify & clean up:** Re-run the Phase 1 reproduction command with the same run count and record `Rate after`. Run the project test suite under `clavain:aleph-verify`. Clean up temporary diagnostics by running `rg -n --hidden 'DEBUG-TEMP:' .` from repo root: inspect every match, remove temporary statements and marked diagnostic blocks **while retaining the underlying operation**, and keep permanent skill instructions that describe the `DEBUG-TEMP:` prefix.
4. **3-Fix Architectural Stop:** If a fix fails, count total failed fix attempts. If `< 3`, return to Phase 1. If **`>= 3`**, **STOP** — do not try Fix #4. Repeated cascading failures signal an architectural flaw; discuss fundamentals with the user/owner before editing further.
5. **When no root cause exists:** If full investigation proves the failure is environmental, external, or timing-dependent (rare — 95% of "no root cause" cases are incomplete investigation), document what was investigated, add appropriate handling (timeout/retry/error message labeled `WORKAROUND:`), and add observability.

## Red Flags — STOP and Return to Phase 1

Stop and return to Phase 1 if you propose a "quick fix" before investigating ("Just try changing X"), bundle multiple speculative fixes in one test run, skip the reproduction or regression test, propose a 4th fix after 3 failed attempts, or treat a timeout, retry, sleep, or skipped check as a fix (label it `WORKAROUND:` with what it hides).

## Closing Report Contract

Every completed investigation report must include:
1. Root cause and supporting notebook entry.
2. **Falsified hypotheses** (each ruled-out guess and what disproved it; write `none` if none were ruled out, and list inconclusive entries separately).
3. Exact reproduction command with `Rate before` and `Rate after`.
4. Any remaining `WORKAROUND:` entries.

## Supporting References (Load on Demand)

- [references/investigation-notebook.md](references/investigation-notebook.md) — structured notebook & closing report template
- [references/root-cause-tracing.md](references/root-cause-tracing.md) — backward call-stack tracing
- [references/defense-in-depth.md](references/defense-in-depth.md) — multi-layer validation after fixing root cause
- [references/condition-based-waiting.md](references/condition-based-waiting.md) — replacing arbitrary sleeps with condition polling
- `references/find-polluter.sh` — bisection helper for state-polluting tests

Legacy compatibility: supersedes `intertest:systematic-debugging`.
