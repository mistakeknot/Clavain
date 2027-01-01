# PR Full-Stop Detailed Protocol

On-demand cross-lab review, escalation, CI, and footer details for `skills/land/SKILL.md` (`Mode C: pr-full-stop`).

## 1. Cross-Lab Review Command & Receipts

Open the PR **ready for review, not draft** (`gh pr create`, body via `/describe-pr`), then call `watch_pull_request` if you are in a T3 Code thread. Elsewhere, check the PR yourself. The PR exists before review because the review receipt is keyed to the PR number and head SHA. Run the packaged reviewer against the exact head and base:

```bash
dispatch.sh --role cross-lab-review -s read-only --producer-identity <model that authored the change, from its receipt> \
  --repo OWNER/NAME --repo-id ID --pr N --head <head sha> --base <base sha> \
  --prompt-file review.prompt -o review.out -C <worktree>
```

- The prompt ends with `Verdict: PASS|PASS WITH NOTES|FAIL`.
- A bare transcript is not a receipt. Receipts normalize `FAIL` to **BLOCK**.
- Record every round: round number, head SHA, reviewer model, and verdict. A **BLOCK** is never dropped from the record, even when a later round passes; state how each BLOCK was resolved.

## 2. Fix Loop, Re-Review & Escalation Caps

- Fix findings with new commits, then re-review at the new head under `clavain:code-review-discipline`: the brief carries the previous open findings verbatim, the reviewed head and base, and the fix diff, and the reviewer verdicts each finding `ADDRESSED` or `NOT ADDRESSED`.
- A fresh reviewer's `PASS` does not close an unaddressed earlier finding.
- **Escalation rules:**
  - A disproven premise escalates immediately.
  - Two demonstrated failures request escalation (`docs/canon/reasoning-routing.md`); do not start another autonomous round once a Critical or Important finding has survived a fix.
  - The loop cap is three failed rounds; escalate before a fourth.
  - If running inside the final review of `clavain:executing-plans` (Native or Subagent-Driven mode), its stricter limit governs: **one fix round and one scoped re-review**, then a human blocker.
  - One confirming review after a pass is allowed.
  - Do not add a commit solely to obtain a fresh receipt after a BLOCK; escalate at that head.
- Operational failures (quota, auth, timeout) are not verdicts: retry or use the packaged fallback, and report an unavailable seat rather than skipping review.

## 3. CI Verification, Review Footer & Escalation

- **CI:** Watch the PR's checks and fix failures with new commits. After any commit, re-run verification and the cross-lab review at the final head. Merge-ready means: checks green, a passing receipt at the current head and base, and nothing changed since.
- **Footer:** Before escalating, set the PR body's review footer per `/describe-pr` rules: rounds, reviewer model, per-round verdicts, final verdict, and the final head SHA. If any round returned BLOCK, the footer must state it.
- **Public repo hygiene:** Determine visibility first (`gh repo view --json isPrivate`); if unknown, treat as public. Strip ruling IDs, card keys, private paths, hostnames, and secrets from PR titles, bodies, comments, footers, copied review output, and CI logs.
- **Escalate and stop:** Send the PR URL, what merging it does, and the review evidence to the project's escalation channel (ask humans only through the project's decision card channel — a thread message is not asked). State whether a standing merge class covers it or it stays with the owner. Flag any touches to instruction files, hooks, settings, credentials, or CI workflows. Then stop.
