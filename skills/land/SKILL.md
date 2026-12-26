---
name: land
description: Finish verified work across three modes — trunk-land (verify, evidence checklist, commit/push or finish branch/worktree), quick-ship (one-shot commit, push, close beads, sync when already verified), and pr-full-stop ("full stop" — own a change end to end to a merge-ready pull request, then stop; never merges).
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. The compact version preserves all three modes, hard limits, and invariants. -->

# Land

Unified finish and handoff workflow (`landing-a-change` + `ship` + `full-stop`).

**Announce:** "I'm using the `land` skill (`trunk-land` | `quick-ship` | `pr-full-stop`)."

## Mode Selection

Pick the single matching mode before taking any git or tracker action:

| Mode | When to use | Authority boundary |
|------|-------------|--------------------|
| **`trunk-land`** *(default)* | Land verified work on trunk or finish a branch/worktree (`/clavain:land`). | Asks user before pushing or merging locally. |
| **`quick-ship`** | Already verified at `HEAD`; one-shot commit, push, close beads, sync. | Never force-pushes; stops on clean tree with no beads. |
| **`pr-full-stop`** | "Full stop" — own change end to end to a merge-ready PR, then stop. | **Never merges**; pushes work branch only; PR ready (not draft); decision-card escalation. |

If verification is not confirmed at `HEAD`, use `trunk-land`, never `quick-ship`.

## Shared Verification Gate (`trunk-land` & `pr-full-stop`)

1. **Verify Tests:** Skip only if sprint artifact `test-pass-sha` matches `HEAD` ([snippet](references/verification-and-worktree.md#artifact-cached-test-skip-step-1)). Otherwise run full test suite (`go test ./...` / `npm test` / `pytest` / `cargo test`). **On failure: stop and fix.**
2. **Verify Plan Compliance:** Check checkboxes, unresolved TODOs, and agreed scope; invoke `verification-before-completion` if a plan exists.
3. **Evidence Checklist:**
   - [ ] Tests pass; plan checkpoints complete; no unresolved TODOs or debug artifacts (`console.log`, `fmt.Println`); logical commits; deploy verification plan if deploy-relevant (consider `fd-safety`).
   - [ ] **Shipped-surface sweep** (user/reader-visible changes): judge as a *fresh reader* — no pipeline vocabulary, affordance parity, audience parity, one CTA per action/view, scope-distinct controls, spatially true status ([rubric](references/verification-and-worktree.md#shipped-surface-sweep-step-3)).

## Mode A: `trunk-land` (Default)

Run Steps 1–3, then Steps 4–6. Shell scripts: [verification-and-worktree.md](references/verification-and-worktree.md).

- **Step 4 (Options via AskUserQuestion):**
  - *Trunk:* **Commit and push** | **Commit locally** | **Changelog first** (`/clavain:changelog`) | **Review first** (`git diff`, return here).
  - *Branch / linked worktree:* detect via `--absolute-git-dir` vs `--git-common-dir`, record path/branch in conversation, confirm `<base>`, commit pending work, and offer: **Merge locally into `<base>`** | **Push and open PR** | **Keep branch** (**Discard** only if asked; detached `HEAD`: Keep or `git switch -c <name>`).
- **Step 5 (Execute):** Stage specific files (never `git add .`), commit with `Co-Authored-By: Claude <noreply@anthropic.com>`:
  - *Commit and push:* `git push`. (`Commit locally` leaves beads open until pushed.)
  - *Merge locally:* in the clean `<base>` checkout, `git pull --ff-only`, `git merge <branch>`, re-run full tests; on failure stop and keep branch/worktree. Beads stay open until `<base>` is pushed.
  - *Push and open PR:* `git push -u origin <branch>`, `gh pr create`; in a T3 Code thread call `watch_pull_request`, then run [pr-follow-up.md](references/pr-follow-up.md) per update. Keep branch, worktree, and beads open until merge (skip Steps 5.5–5.6).
  - *Discard:* show commits + worktree path; require typed `discard`, clean worktree (Step 5.7), then `git branch -D <branch>`.
- **Step 5.5 (Post-Push Canary & Landed Artifact):** After a base-branch push succeeds (skip for PR, kept branch, local commit, or discard), register the landed artifact first, then run `sprint_canary_check` when `CLAVAIN_BEAD_ID` is set (`CLAVAIN_SKIP_CANARY=true` overrides; on failure warn, emit `quality_failure` to Interspect, do NOT close beads):
  ```bash
  clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "landed" "$(git rev-parse HEAD)" 2>/dev/null || true
  ```
- **Step 5.6 (Close After Push):** Only after base-branch push + canary succeed (PR pushes do not qualify), close via the canonical gate, then run sync and push as separate commands:
  ```bash
  for bead_id in <issue-ids>; do
    "${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$bead_id" "Landed in pushed commit $(git rev-parse --short HEAD)"
  done
  bd dolt push
  git push
  ```
  If the gate rejects a bead, leave it open and report the gate.
- **Step 5.7 (Worktree Cleanup & Release Reporting):** After a green local merge, typed `discard`, or PR merge, skip cleanup if there’s no worktree or `HEAD` is detached. Defer cleanup until background jobs and waits using this worktree finish. Remove only worktrees under `.worktrees/` or `worktrees/` (or if asked) from the base checkout after verifying `git -C <worktree-path> status --porcelain --ignored` is empty, using `git worktree remove <worktree-path>` (never `--force`) before deleting the branch (`-d`, or `-D` after typed `discard`).
  Report **code-ready**, **deployed**, and **behavior-verified** as **three separate facts**. Deployed requires `scripts/check-version-endpoint.sh` to match the commit; capabilities marked off in `agents/development.md` are unavailable. Say "not deployed" / "not verified" when so.
- **Step 6 (Learnings, optional):** Run `/clavain:compound` or record project memory.

## Mode B: `quick-ship` (One-Shot Session Close)

Use only when already verified at `HEAD`. Ask for Bead IDs if omitted; draft commit message if omitted.

1. **Check State:** `git status && git diff --cached --stat`. Unstaged → ask what to stage. Clean tree, nothing staged, no beads → say **"Nothing to ship"** and stop.
2. **Commit:** Stage specific files (never `git add .` / `-A`); commit with `Co-Authored-By: Claude <noreply@anthropic.com>`.
3. **Push:** `git push`. If diverged, stop and report — never force-push.
4. **Close Beads:** Close via `"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$bead_id" "Shipped after successful push"` (list `in_progress` beads and ask if no IDs given).
5. **Sync Beads:** `bash .beads/push.sh`
6. **Final Push:** `git push` (run separately from step 5 so a missing/failed beads sync never skips push).
7. **Confirm:** Report commit hash/message, files changed, beads closed, push status, plus **code-ready**, **deployed**, and **behavior-verified** separately (pushing is neither deployed nor verified; see `agents/development.md`).

## Mode C: `pr-full-stop` (End-to-End Merge-Ready PR)

Own the change to a merge-ready PR, then stop. Full commands, caps, and footer spec: [pr-full-stop-protocol.md](references/pr-full-stop-protocol.md).

**Hard Limits:**
- **Never merge**, enable **auto-merge**, enqueue a merge, or ask another agent to merge. The merge belongs to whoever the project's rules name (the vizier under the standing approvals, or the owner).
- Never **force-push**, delete a branch, touch tags/releases, push the default branch, or bypass hooks/guards (report denials and stop). Push a work branch only.
- Ask humans only via the **decision card** channel (a thread question is not asked).
- Public repos (`gh repo view --json isPrivate`; unknown = public): zero ruling IDs, card keys, private paths, hostnames, or secrets in any posted payload, review excerpt, or CI log.

**Process:**
1. **Verify:** Run Shared Verification Gate (Steps 1–3) on a work branch; commit logically.
2. **Open PR ready:** Push branch, open PR **not draft** (`gh pr create`, body via `/describe-pr`), then in a T3 Code thread call `watch_pull_request` (PR precedes review because receipts key to PR number + head SHA).
3. **Cross-lab review loop:** Run `dispatch.sh --role cross-lab-review -s read-only --producer-identity <authoring model, from receipt>` with `--repo --repo-id --pr --head --base`. Prompt ends `Verdict: PASS|PASS WITH NOTES|FAIL`; receipts normalize `FAIL` to **BLOCK**. Record every round (never drop a BLOCK). Fix findings with new commits and re-review under `clavain:code-review-discipline` (prior findings verbatim, `ADDRESSED`/`NOT ADDRESSED`; fresh PASS never closes an unaddressed finding). Escalate immediately on disproven premise, after two failures (stop if Critical/Important survives a fix), or before a 4th failed round (inside `clavain:executing-plans` final review: 1 fix round + 1 scoped re-review). Operational failures are not verdicts.
4. **CI & Footer:** Watch checks, fix with new commits, re-verify and re-review at final head (merge-ready = green checks + passing receipt at current head/base). Set `/describe-pr` review footer (rounds, model, per-round verdicts including any BLOCK, final verdict, final head SHA).
5. **Escalate and stop:** Send PR URL, merge effect, review evidence, standing-class coverage, and any instruction/hook/settings/credentials/CI touches to the escalation channel, then stop.

## Red Flags (All Modes)

- Never push without verified tests (except `quick-ship` verified at `HEAD`) or push authorization
- Never skip the evidence checklist (`trunk-land` / `pr-full-stop`)
- Never close a bead before its commit is pushed (base-branch push in `trunk-land`/`pr-full-stop`)
- Never `git add .`, `git worktree remove --force`, `git branch -D` outside typed `discard`, or remove a worktree with untracked or ignored files
- Never delete a merged branch before re-testing the merged result
- Never force-push in `quick-ship`/`pr-full-stop` (or unasked in `trunk-land`); a rejected push means fetch/stop and investigate
- Never merge or enable auto-merge in `pr-full-stop`

## References

[verification-and-worktree.md](references/verification-and-worktree.md) · [pr-follow-up.md](references/pr-follow-up.md) · [pr-full-stop-protocol.md](references/pr-full-stop-protocol.md)
