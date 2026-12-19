---
name: aleph-debug
description: Four-phase root-cause debugging with notebook, DEBUG-TEMP cleanup, and 3-fix architectural stop; supersedes intertest:systematic-debugging.
---

# Aleph Debug (Compact)

**Iron Law:** No fixes without root-cause investigation first.

## Four Phases
1. **Investigate:** Read full errors; build a fast reproduction command with `failures/runs` rate and timing; check recent diffs/env; instrument boundaries with `DEBUG-TEMP:` tags; trace bad values backward; shrink the failing case.
2. **Pattern Analysis:** Compare against a working path completely; list every difference and dependency.
3. **Hypothesize:** Rank 3–5 falsifiable guesses in [references/investigation-notebook.md](references/investigation-notebook.md) before testing; test one variable at a time; restore experimental edits; keep ruled-out entries.
4. **Fix & Verify:** Write failing regression test (`clavain:aleph-tdd`); apply one focused root-cause fix; verify `Rate after` and full suite (`clavain:aleph-verify`); run `rg -n --hidden 'DEBUG-TEMP:' .` and inspect every match — remove temporary statements/blocks while retaining the underlying operation, and keep permanent instructions describing the prefix.

## Hard Stops & Reporting
- **3+ failed fixes:** STOP — question architecture with the user before Fix #4.
- Label any retry/sleep/skipped check as `WORKAROUND:`.
- Final report must include: root cause, **Falsified hypotheses** (write `none` if none were ruled out; list inconclusive entries separately), `Rate before` vs `Rate after`, and any `WORKAROUND:`.

Load references on demand: [references/investigation-notebook.md](references/investigation-notebook.md), [references/root-cause-tracing.md](references/root-cause-tracing.md), [references/defense-in-depth.md](references/defense-in-depth.md), [references/condition-based-waiting.md](references/condition-based-waiting.md), and `references/find-polluter.sh`. Replaces `intertest:systematic-debugging`.
