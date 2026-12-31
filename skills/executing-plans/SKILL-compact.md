# Executing Plans (compact)

Unified execution engine across three modes:
- **Native** *(default)*: branch off `main`/`master` first; in-session execution running helpers by absolute path from the working tree (`scripts/task-start` / `scripts/task-done`), `references/native-execution.md`, closing plan sections, and one final independent whole-branch review. (If `.exec.yaml` or `.claude/clodex-toggle.flag` exists, read `references/execution-modes.md`; Pattern F requires `references/pattern-f-contracts.md`.)
- **Subagent-Driven**: fresh implementer per task, per-task review, 5-round fix loop + breaker, one final independent review; shares `.clavain/sdd/<plan-basename>-<hash>/progress.md` with Native.
- **Parallel Agents**: 2+ independent tasks/domains with no shared state, explicit model pinning, plus Coordinator Burn Discipline.

## Shared Rules & Stops

Follow `docs/canon/reasoning-routing.md`. Preserve unrelated changes; use the existing project tracker. Missing authentication is an operational blocker, not permission to change the required reviewer or destination. Execute continuously; rule on ambiguities/plan defects against the spec and ledger `Ruling: <decision> — <why> — <cost if wrong>`. Stop only for destructive/security/external-authority actions (merge, shared push, publish), scope change, missing info/authority (including auth-gated steps), required checkpoint, Critical/Important still open after final re-review, or a broken plan where every path is a guess. While a stop awaits an answer, continue unaffected work.

Verification requires a zero exit code plus the declared expectation; missing tools, malformed inputs, or unavailable services stay UNVERIFIABLE. Validate all required outcomes and consumer connections after implementation — **Source presence is not invoked behavior.** Retain fresh host, play, device, or production evidence where required; incomplete must-haves remain open (never accept a task from structural checks alone). Two demonstrated capability failures require policy escalation; a disproven premise requires immediate escalation. Commit and push when already authorized; publication retains its own authority. Close only tasks whose required implementation and acceptance evidence exists. Finish via `clavain:land`.

## Mode B: Subagent-Driven (Per-Task Loop)

1. Isolated worktree (never main/master without consent). Run `bash scripts/sdd-workspace PLAN_FILE` (and all helpers) by absolute path from the working tree → `<workspace>/progress.md` (`# SDD ledger — plan: <plan file path>`). Trust ledger + `git log` after compaction. Run pre-flight scan table before Task 1.
2. Explicit model per seat (`routine-execution` / `deep-execution`, reviewers `validation` with `--producer-identity`); never run implementers in parallel; hand artifacts as files.
3. Per task: `BASE=$(git rev-parse HEAD)`; `bash scripts/task-brief PLAN_FILE N`; dispatch `implementer-prompt.md` (batch small same-shape edits); handle status (never retry BLOCKED unchanged).
4. Review: `bash scripts/review-package PLAN_FILE BASE HEAD` (never `HEAD~1`) + `task-reviewer-prompt.md` + verbatim Global Constraints. Never tell a reviewer what not to flag.
5. Fix loop (spec ❌, Critical, Important): minors deferred to ledger; plan-mandated findings get a ruling first. Rounds 1–3 resume implementer; rounds 4–5 fresh, more capable seat. Never fix code yourself. Each round ends with scoped `re-review-prompt.md` over `FIX_BASE..HEAD` + ledger line. After round 5, adjudicate (park or rule on load-bearing findings). Ledger `Task <N>: complete (commits <base7>..<head7>, …)`. Never advance with an open Critical or Important finding that is neither fixed nor parked.
6. Final review: finish closing plan sections, then `bash scripts/review-package PLAN_FILE MERGE_BASE HEAD` → `../code-review-discipline/code-reviewer.md` on most capable independent seat (blocked if none: ledger it, keep gate open). ONE fix dispatch + ONE scoped re-review; residual Critical/Important escalates to human as blocker (verbatim, trigger + consequence). Report every `Ruling:`, delete this plan's workspace, then use `clavain:land`.

## Mode C: Parallel Agents & Coordinator Burn Discipline

Use for 2+ independent failures/tasks with no shared state; skip for related failures or shared files. One focused Task per domain (scope, context/errors, constraints, output format), launched in one message with explicit model (`model: sonnet` execution, `model: opus` validation, `model: inherit` frontier-in-the-loop; `commands/model-routing.md`). Review summaries, check conflicts, run full suite. Patterns: Parallel Specialists, Pipeline, Fan-out/Fan-in. Cross-AI variant: `clavain:delegate-work` (`/clavain:interserve`).

Coordinator Burn Discipline (owner ruling 2026-09-25):
1. Hand off or compact at 80-100k context, for yourself and for workers. Do not run to the ~165k limit.
2. Workers report only DONE or BLOCKED. Wait on a thread instead of checking in; answer batched reports in one reply.
3. Waits and wakeups stay under 270s or go to 1200s or more. A ~300s wait expires the 5-minute cache and rewrites it in full.
4. Run at most 2-3 concurrent workers per coordinator; stagger the rest.
5. Relay work uses `"${CLAVAIN_SELECTED_ROOT:?}/scripts/dispatch.sh" --role coordination`. Spawn a new coordinator thread on its own seat and pass the seat in its spawn prompt: `(seat="$(mktemp)"; trap 'rm -f "$seat"' EXIT; if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role coordinator-seat --project "$project_slug" --seat-out "$seat"); then bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" --prompt "…Seat: $(cat "$seat")"; else echo "Coordinator routing failed; no thread spawned" >&2; fi)`. A running session cannot change its own model. Planning and review keep their roles.
6. Broad searches and log dumps run in a subagent, so your context carries only the conclusion.
7. Keep reports and messages terse: output costs five times input.
8. Resolve bb lanes first: `if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role lane --lineage "$coordinator_id" --project "$project_slug"); then bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" …; else echo "Lane routing failed; no thread spawned" >&2; fi`. Frontier lanes use `--role frontier-planning`, or `plan-review` / `validation` with `--producer-identity` from the producer's receipt.
9. Until Quilan carry-forward ships, pinned self-handoffs pass their seat: set `seat_json` to the JSON after "Seat: " in your own spawn or handoff prompt, then `if P="$(jq -er '.provider | strings | select(length > 0)' <<<"$seat_json")" && M="$(jq -er '.model | strings | select(length > 0)' <<<"$seat_json")" && E="$(jq -er '.reasoning_level | strings | select(length > 0)' <<<"$seat_json")"; then bb handoff --self --to "$P" --model "$M" --effort "$E" --instructions "Seat: $seat_json" …; else echo "No Seat block; not handing off" >&2; fi`. Each handoff passes the Seat block on, so every generation has it. Without a Seat block (spawned before `--seat-out`), report it and do not guess. Never type model literals on spawn or handoff lines.
10. Campaign sessions (`CLAVAIN_POLICY_PROFILE` nonempty and not `default`) must supply campaign-scoped context; `CLAVAIN_DECISION_CONTEXT` is inherited unless `--context-file` overrides it. Governed roles skip the pool probe and retain dispatch-time capacity handling. A stderr `fallback` line naming the head and chosen seat means the spawn used a fallback seat.

Per `config/fleet-policy.yaml`, `gpt-6.2-astra` and `gpt-6.2-sol` are forbidden as primary or fallback models; use `gpt-6.3-astra` when Claude is exhausted. Note: `route-spawn` currently refuses only `gpt-5.6-sol` in code and `config/routing.yaml` still contains legacy forbidden `gpt-6.2-*` fallback entries until routing migration completes — verify the resolved model before spawning and stop rather than launching any forbidden `gpt-6.2-*` seat. `gpt-6.1-sol` is allowed where policy permits. With no eligible seat, route-spawn exits 3: report it and do not spawn. A family counts as exhausted by bb's own rule (the pool `switchThreshold`) only when every up Claude account has an active family window.

Measure with `scripts/burn-report.py --since <ISO time>`: weighted burn by thread lineage, model, hour and context size, plus the 5-hour pace.

---

*For full protocols, prompt templates, and rationalizations, read SKILL.md and `references/`.*
