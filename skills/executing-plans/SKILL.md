---
name: executing-plans
description: Execute written implementation plans or parallel independent tasks across three modes — Native (default, in-session with ledger and final independent review), Subagent-Driven (fresh implementer + per-task review + 5-round fix loop + final review), and Parallel Agents (2+ independent domains with no shared state, plus coordinator burn discipline). This is the execution engine; /execute-plan is the gated entry that wraps it.
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. The compact version preserves all three execution modes, stop conditions, and coordinator seat recipes. -->

# Executing Plans

Unified execution engine (`executing-plans` + `subagent-driven-development` + `dispatching-parallel-agents`).

Announce mode (**Native** | **Subagent-Driven** | **Parallel Agents**), read the plan/task list, and check current files and repo instructions. Treat the plan as intent; resolve material contradictions before dependent work. Preserve unrelated changes. Use the existing project tracker. Follow `docs/canon/reasoning-routing.md` from the selected installation: record rationale, resolve execution role, preserve frontier planning and independent review. Hand off with decisions, constraints, verification, and escalation conditions. Missing authentication is an operational blocker, not permission to change the required reviewer or destination.

## Mode Selection

| Mode | When to use | References |
|------|-------------|------------|
| **Native** *(default)* | In-session execution + final independent review. | [native-execution.md](references/native-execution.md) |
| **Subagent-Driven** | Fresh subagent + per-task review + 5-round fix loop. | [subagent-driven-protocol.md](references/subagent-driven-protocol.md), [implementer-prompt.md](implementer-prompt.md), [task-reviewer-prompt.md](task-reviewer-prompt.md), [re-review-prompt.md](re-review-prompt.md) |
| **Parallel Agents** | 2+ independent tasks/domains, no shared state, or coordinating threads. | [parallel-agents-and-burn.md](references/parallel-agents-and-burn.md) |

Native and Subagent-Driven share `.clavain/sdd/<plan-basename>-<hash>/progress.md` and switch mid-flight. If `.exec.yaml` or `.claude/clodex-toggle.flag` exists, read [execution-modes.md](references/execution-modes.md); Pattern F requires [pattern-f-contracts.md](references/pattern-f-contracts.md). Use only authorized delegation and available host capabilities.

## Shared Execution & Stop Rules

Per task: mark progress, implement with `clavain:aleph-tdd` for behavior changes, run/inspect checks, and preserve review evidence. Execute continuously without pausing for progress check-ins. Rule on conflicts/plan defects against the spec and ledger `Ruling: <decision> — <why> — <cost if wrong>`.

**Stop and ask only for:** irreversible/destructive or security-sensitive actions; external-authority side effects (merge, shared push, publish); a decision that changes authorized scope; missing info/authority (including auth-gated steps); explicit plan/user checkpoints; a Critical/Important finding still open after final re-review; or a plan where every path is a guess. Done when the task's checks have been inspected and its progress and review evidence recorded, or a stop condition has been reported. Continue unaffected work while a stop awaits an answer.

**Verification & acceptance:** Verification blocks require exit 0 plus the declared expectation (reject unknown syntax; output never overrides nonzero exit); missing tools/inputs/services stay UNVERIFIABLE. Validate all required outcomes and consumer connections after implementation — **Source presence is not invoked behavior.** Retain fresh host/play/device/production evidence where required; incomplete must-haves stay open (never accept from structural checks alone). Done when every required outcome and consumer connection has acceptance evidence, with incomplete must-haves left open. Fix bugs and blockers introduced by this work within scope. Two demonstrated capability failures require policy escalation; a disproven premise requires immediate escalation. Commit and push when authorized; publication retains its own authority. Close only tasks whose required implementation and acceptance evidence exists. Finish via `clavain:land`.

## Mode A: Native Execution (Default)

Branch off `main`/`master` first. Run helpers by absolute path from the working tree (`task-start`/`task-done`), finish closing sections, then run final review. Read [native-execution.md](references/native-execution.md) before Task 1.

## Mode B: Subagent-Driven Development

Fresh implementer + task review per task + final independent review. Full setup, status rules, breaker details, and red flags: [subagent-driven-protocol.md](references/subagent-driven-protocol.md).

1. **Setup:** Isolated worktree (never main/master without consent). Run helpers by absolute path from the working tree: `bash scripts/sdd-workspace PLAN_FILE` → `<workspace>/progress.md` (`# SDD ledger — plan: <plan file path>`); after compaction trust ledger + `git log`. Run a pre-flight scan table before Task 1.
2. **Seats:** Explicit routed model (`routine-execution` / `deep-execution`, reviewers `validation` + `--producer-identity` from the producer's receipt; stronger seat for rounds 4–5 and final review). Never run implementers in parallel or nest subagents; pass artifacts as files.
3. **Per Task:** `BASE=$(git rev-parse HEAD)` → `bash scripts/task-brief PLAN_FILE N` → [implementer-prompt.md](implementer-prompt.md) (batch small same-shape edits) → handle status (never retry `BLOCKED` unchanged) → `bash scripts/review-package PLAN_FILE BASE HEAD` (never `HEAD~1`) + [task-reviewer-prompt.md](task-reviewer-prompt.md) with verbatim Global Constraints. **Never tell a reviewer what not to flag.**
4. **Fix Loop (max 5 rounds):** On spec ❌, Critical/Important, or confirmed ⚠️ gap (defer Minors; rule first on plan-mandated findings). Rounds 1–3 resume implementer; rounds 4–5 fresh stronger seat. **Never fix code yourself.** Each round ends with scoped [re-review-prompt.md](re-review-prompt.md) (`FIX_BASE..HEAD`) + ledger line. After round 5, adjudicate open findings (park isolated issues or rule on smallest load-bearing unblock). Ledger `Task <N>: complete (...)` and close tracker item. **Never advance with an open Critical or Important finding that is neither fixed nor parked.**
5. **Final Review & Finish:** Finish closing sections, then `bash scripts/review-package PLAN_FILE MERGE_BASE HEAD` → `clavain:code-review-discipline`'s [code-reviewer.md](../code-review-discipline/code-reviewer.md) on strongest independent seat (if unavailable: ledger `Final review: blocked (<reason>)`, keep gate open). **ONE** fix dispatch + **ONE** scoped re-review; residual Critical/Important escalates verbatim to a human blocker. Report every `Ruling:` with cost if wrong, delete its workspace, then `clavain:land`.

## Mode C: Parallel Agents & Coordinator Burn Discipline

Use for 2+ independent failures/tasks with no shared state; skip for related failures or shared files. Launch focused `Task(...)` calls concurrently with explicit models (`model: sonnet` execution, `model: opus` validation, `model: inherit` frontier; `commands/model-routing.md`), then integrate and test. Templates & burn notes: [parallel-agents-and-burn.md](references/parallel-agents-and-burn.md).

**Coordinator Burn Discipline** (owner ruling 2026-09-25):
1. Hand off/compact at 80–100k context (self and workers); never run to ~165k.
2. Workers report only DONE or BLOCKED; wait on threads and batch replies; delegate broad searches/logs to subagents; keep output terse.
3. Keep waits/wakeups `<270s` or `>=1200s` (~300s expires the 5-minute cache); run at most 2–3 concurrent workers and stagger the rest.
4. Relay work uses `"${CLAVAIN_SELECTED_ROOT:?}/scripts/dispatch.sh" --role coordination`. A running session cannot change its own model; planning and review keep their roles. Spawn a new coordinator thread on its own seat and pass the seat in its spawn prompt: `(seat="$(mktemp)"; trap 'rm -f "$seat"' EXIT; if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role coordinator-seat --project "$project_slug" --seat-out "$seat"); then bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" --prompt "…Seat: $(cat "$seat")"; else echo "Coordinator routing failed; no thread spawned" >&2; fi)`.
5. Resolve bb lanes first: `if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role lane --lineage "$coordinator_id" --project "$project_slug"); then bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" …; else echo "Lane routing failed; no thread spawned" >&2; fi`. Frontier lanes use `--role frontier-planning`, or `plan-review` / `validation` with `--producer-identity` from the producer's receipt.
6. Until Quilan carry-forward ships, self-handoff passes the seat from the spawn prompt (`seat_json` = JSON after `"Seat: "`): `if P="$(jq -er '.provider | strings | select(length > 0)' <<<"$seat_json")" && M="$(jq -er '.model | strings | select(length > 0)' <<<"$seat_json")" && E="$(jq -er '.reasoning_level | strings | select(length > 0)' <<<"$seat_json")"; then bb handoff --self --to "$P" --model "$M" --effort "$E" --instructions "Seat: $seat_json" …; else echo "No Seat block; not handing off" >&2; fi`. Each handoff passes the Seat block on; without one, report and do not guess. Never hardcode model literals on spawn/handoff lines.
7. Campaign sessions (`CLAVAIN_POLICY_PROFILE` nonempty and != `default`) supply campaign-scoped context. Never launch forbidden `gpt-6.2-astra` or `gpt-6.2-sol` (`config/fleet-policy.yaml`; use `gpt-6.3-astra` when Claude is exhausted; `route-spawn` only refuses `gpt-5.6-sol` in code, so verify resolved model and stop if forbidden or exit 3). Measure burn via `scripts/burn-report.py --since <ISO time>`.

## Integration

`clavain:writing-plans` · `clavain:aleph-tdd` · `clavain:code-review-discipline` · `clavain:delegate-work` / `/clavain:interserve` · `clavain:land`.
