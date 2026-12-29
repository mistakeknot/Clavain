# Code Review Discipline (compact)

Two sides: requesting reviews and receiving feedback. Technical correctness over social comfort.

## Requesting Review

**When:** After major features, before merge, and as SDD's final review (SDD reviews each task with its own `task-reviewer-prompt.md`).

**Risky surfaces:** if the change touches instruction files, hooks, settings, CI workflows or release scripts, run `/clavain:blast-radius` first and give the reviewer its writeup.

**Used by another program:** if the change touches a path, file name, hook input or message that another program reads or writes, name that program and test once against it, or against a message captured from its current version. No made-up example. Prefer a local instance or a sanitized capture. Use live services only when authorized, read-only, without sending real user data. Put only the relevant redacted result in the brief. If you cannot check safely, say so in the brief.

**Adds context or wakes:** if the change adds or alters text, hook output, tool definitions, a skill body or an agent message, or anything that starts a turn, state in the brief the tokens it adds to every conversation, the tokens that load only on use, the tokens each hook event adds and their cap, and what starts a turn and how often. Label estimates, and write `UNKNOWN` for what you can't measure. For a small change, one sentence with the token difference is enough. Have the reviewer check it against the diff. Saving tokens never justifies a skipped check or a delayed urgent message.

1. Get git SHAs: `BASE_SHA=$(git merge-base origin/main HEAD)` (or the commit before the work; never assume `HEAD~1`), `HEAD_SHA=$(git rev-parse HEAD)`
2. Classify tier via `scripts/clavain_verify_tier.py` against `config/fleet-policy.yaml` (`v1.3` Wave B pin; ratified `v1.4` enables native T3 `delegate_task` cross-lab review for T3-owned work) and dispatch an independent cross-lab / `pollard` reviewer (`scripts/clavain_review_gate.py`, template `code-reviewer.md`, never forbidden `gpt-6.2-*`)
3. Act on feedback: fix Critical immediately, fix Important before proceeding, note Minor for later
4. Re-review after fixes is scoped, for every reviewer including cross-lab. Record each round's `REVIEWED_SHA` and `REVIEWED_BASE`. Send the previous round's open findings verbatim, `git diff REVIEWED_SHA HEAD` (the fix range, not the whole branch) and the requirements the findings cite. Ask for a verdict per finding plus breakage in the range; the reviewer may read callers and dependencies, and a Critical or Important defect anywhere still blocks. Template: `executing-plans/re-review-prompt.md`. A `validation` dispatch still runs every acceptance check and evidence gate its contract mandates. After a rebase, send `git range-diff REVIEWED_BASE..REVIEWED_SHA NEW_BASE..HEAD` plus `git diff REVIEWED_BASE NEW_BASE` on the touched paths and what they depend on (callers, interfaces, configuration, manifests); if the base moved under any of those or conflicts were resolved, review in full. Full re-review also if the fixes rewrite most of the change or the last verdict rejected the design; name the reason in the brief.
4a. During the review-by-risk trial, run `git diff --no-relative --no-ext-diff --no-textconv --no-renames --ignore-submodules=none --raw -z BASE HEAD | python3 scripts/review_policy.py decide --raw`. Named documentation can skip, unprotected changes get one exact-head cross-lab review with another only for high or unknown severity, and protected or unclassifiable changes keep full review and 3+1. Freeze the first passing PR head, record notes as follow-up beads, and send the head to the registrar once the checks pass. Instruction PRs go to the repository owner for merge.

If the trial refuses another round, escalate to the review authority and record the decision. After approval, CLAVAIN_REVIEW_POLICY=off restores the baseline for one dispatch; the cumulative failure cap and signed decision requirements still apply. The refusal writes the private round-limit summary.
5. Converge: at most three fix rounds per change. Number the reviews and put the number in each brief. Reviews 1–3 fix every Critical/Important finding; each fix names its covering test, command and output, and the next brief carries them. Review 4 only confirms the third fix range. Any finding stops the change and escalates to a human as a blocker, findings verbatim, each with its trigger and consequence. A further round needs that human's ruling. Never land with an open Critical/Important. SDD's per-task loop keeps its own procedure. SDD's and executing-plans' final reviews keep one fix round and one scoped re-review; a Critical/Important that survives them escalates to a human as a blocker, never a controller ruling. The re-review template asks for the trigger and consequence behind each severity in every round; that never lowers a finding.

## Receiving Feedback

**Response pattern:** READ → UNDERSTAND (restate requirement) → VERIFY (check codebase) → EVALUATE → RESPOND → IMPLEMENT (one at a time, test each)

**Forbidden:** "You're absolutely right!", "Great point!", any gratitude expression, implementing before verification.

**Instead:** Restate technical requirement, ask clarifying questions, push back with reasoning if wrong, or just start working.

**External feedback** (including agent and cross-lab reviewers): Before implementing, check: technically correct for THIS codebase? Breaks existing? Reason for current approach? Conflicts with partner's decisions? → Stop and discuss. Can't verify? Say so and ask for direction.

**Implementation order:** Clarify unclear items FIRST, then: blocking issues → simple fixes → complex fixes. Test each individually.

**Push back when:** Breaks existing functionality, reviewer lacks context, violates YAGNI, technically incorrect, conflicts with architectural decisions.

**Rationalizations to reject:** reviewing the diff yourself instead of dispatching a reviewer; giving the reviewer your session history; assuming the reviewer is right; batching fixes before testing; starting on the items you understood; proceeding on what you can't verify. If pushing back feels uncomfortable, name the tension and raise the issue anyway.

**Acknowledge correctly:** "Fixed. [description]" or "Good catch - [issue]. Fixed in [location]." Never "Great point!"

---

*For full review template or GitHub thread reply protocol, read SKILL.md and code-reviewer.md; for defect & security-boundary verification patterns, load companion `aleph-tdd` reference [../aleph-tdd/references/defect-and-boundary-patterns.md](../aleph-tdd/references/defect-and-boundary-patterns.md).*
