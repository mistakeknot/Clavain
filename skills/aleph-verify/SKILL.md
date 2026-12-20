---
name: aleph-verify
description: Use before claiming work is complete, fixed, or passing, or before committing, opening PRs, or handing off — requires running fresh verification commands and confirming output before any success claims; supersedes intertest:verification-before-completion.
---

# Aleph Verify — Verification Before Completion

**Core principle:** Evidence before claims, always. Violating the letter of this rule violates its spirit.

## The Iron Law

```
NO COMPLETION CLAIMS WITHOUT FRESH VERIFICATION EVIDENCE
```

If you have not run the verification command fresh in this turn after your last edit and read its full output, you cannot claim it passes.

## The Gate Function

Before claiming any status, opening a PR, or expressing satisfaction:

1. **IDENTIFY:** Which command proves this exact claim?
2. **RUN:** Execute the full command fresh against the current state (no cached or pre-edit output).
3. **READ:** Inspect full output, exit code, and failure/skip counts.
4. **VERIFY:** Confirm the output actually proves the claim.
   - If **NO**: Report actual status, failing items by name, and exact output.
   - If **YES**: State the claim WITH the command, exit status, and counts.
5. **ONLY THEN:** Make the claim or hand off.

## Execution Integrity Rules (Non-Negotiable)

- **Piped exit-code masking:** Never trust exit code `0` from a piped command (`pytest | tail`, `go test | grep`) without `set -o pipefail` (or checking `PIPESTATUS[0]`) **AND** reading the runner's actual printed pass/fail summary line (`0 failed`, `0 errors`, exact passed/skipped counts).
- **Test-environment isolation:** Verify tests run against declared project dependencies and isolated temp state — never rely on leaked user-site packages, shared fixture caches, or leftover state from a prior run.

## Verification Claims vs. Required Evidence

| Claim | Requires | Not Sufficient |
|---|---|---|
| Tests pass | Full project test command output: 0 failures, exact counts | Previous run, single file only, "should pass" |
| Linter / static check clean | Linter output: exit 0, 0 errors | Partial check or extrapolation |
| Build succeeds | Build command: exit 0 | Linter passing or syntax check only |
| Bug fixed | Original symptom reproduction command passes | Code changed, assumed fixed |
| Regression test catches bug | Red-first failure (or non-destructive bug-plant) then green | Test passes once without proving failure mode |
| Requirements met | Line-by-line check against acceptance criteria | Tests passing alone |
| Subagent / delegate completed | Independent VCS diff + test verification | Trusting agent's self-reported "success" |

## Policy & Authority Boundaries

- **Local execution is not acceptance:** A green local test or CI run never replaces required independent cross-lab review, human merge approval, or publication authority (`config/fleet-policy.yaml`).
- **Missing evidence stays explicit:** When host, device, live-service, or independent-CI evidence cannot be gathered, state what is missing and keep that gate open — never substitute a weaker check as "verified".
- **Non-destructive regression checks:** When verifying a new guard/characterization test catches a bug, plant the bug on a scratch copy or hand-revert a single edit — never run destructive git reverts on shared work.

## Red Flags — STOP

- Wording like "should work", "probably fixed", "looks good", "seems clean"
- Expressing satisfaction ("Great!", "Perfect!", "Done!") before running the command
- Committing, pushing, opening a PR, or handing off without fresh post-edit verification
- Reporting only a passing subset while omitting unrelated failing tests in the same suite
- Treating a subagent's summary as verified without checking the diff and command output
- Reading exit `0` from a piped command (`cmd | tail` / `cmd | grep`) without `set -o pipefail` / `PIPESTATUS[0]` and the runner's printed summary line
- Accepting a green test run that depended on user-site packages, shared caches, or leftover temp state from an earlier run

## Rationalization Prevention

| Excuse | Reality |
|---|---|
| "Should work now" | Run the verification command. |
| "I'm confident" | Confidence is not evidence. |
| "Just this once" | No exceptions. |
| "Linter passed" | Linter does not prove compilation or runtime behavior. |
| "Only edited one file" | A green file is not a green suite; run the project's documented suite. |
| "The delegate said it passed" | Verify the diff and output independently. |
| "The pipe exited 0" | Without `set -o pipefail` (or `PIPESTATUS[0]`), pipes return the last command's status; inspect both status and printed pass/fail counts. |
| "It passed in my shell" | Verify against declared project dependencies and clean isolated temp state, not ambient user-site packages or leftover state. |

## Related Skills

- Use `clavain:aleph-tdd` to write failing-first tests before implementing behavior or fixes.
- Use `clavain:aleph-debug` before proposing fixes for any bug or unexpected failure.
- Legacy compatibility: supersedes `intertest:verification-before-completion`.
