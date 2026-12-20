---
name: aleph-verify
description: Fresh verification gate before completion claims, commits, PRs, or handoffs; supersedes intertest:verification-before-completion.
---

# Aleph Verify (Compact)

**Iron Law:** No completion, pass, or fix claims without fresh post-edit verification evidence.

## Gate Function
1. Identify the exact command that proves the claim.
2. Run it fresh after your last edit.
3. Read full output, exit code, and failure/skip counts.
4. Report exact status with evidence (including every failing test by name).

## Non-Negotiable Rules
- Never use "should pass", "looks correct", or "done" before running the check.
- **Piped exit-code masking:** Never trust exit code `0` from a piped command (`pytest | tail`, `go test | grep`) without `set -o pipefail` (or checking `PIPESTATUS[0]`) AND reading the runner's printed pass/fail summary line (`0 failed`, `0 errors`).
- **Test-environment isolation:** Verify tests run against declared project dependencies and isolated temp state (never leaked user-site packages, shared fixture caches, or leftover prior-run state).
- A single passing test file does not prove the suite passes; run the project's documented suite.
- Verify subagent/delegate changes via VCS diff and fresh checks; never trust self-reports alone.
- Local tests never replace required independent review, CI, device/host evidence, or human merge/publish gates (`config/fleet-policy.yaml`). Report missing evidence explicitly.
- Verify regression tests non-destructively (red-first or scratch/hand-reverted bug plant, never destructive git revert on shared work).
- Pairs with `clavain:aleph-tdd` and `clavain:aleph-debug`. Replaces `intertest:verification-before-completion`.
