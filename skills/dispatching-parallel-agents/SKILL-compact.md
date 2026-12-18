# Dispatching Parallel Agents (compact)

Dispatch one agent per independent problem domain. Let them work concurrently.

## When to Use

2+ independent failures/tasks with no shared state. Don't use for related failures, exploratory debugging, or shared-file editing.

## Pattern

### 1. Identify Independent Domains

Group by what's broken — each domain must be independent (fixing one doesn't affect others).

### 2. Create Focused Agent Tasks

Each agent gets: specific scope (one file/subsystem), clear goal, constraints ("don't change other code"), expected output format.

### 3. Dispatch in Parallel

Every spawn names a model — execution `model: sonnet`, validation `model: opus`, frontier-in-the-loop `model: inherit` (routing doctrine, commands/model-routing.md). Unpinned spawns inherit the session model.

Launch all Task calls in a single message:
```
Task("Fix agent-tool-abort.test.ts failures", model="sonnet")
Task("Fix batch-completion-behavior.test.ts failures", model="sonnet")
```

### 4. Review and Integrate

Read each summary → verify no conflicts → run full test suite → integrate.

## Agent Prompt Rules

- **Focused:** One test file or subsystem, not "fix all tests"
- **Context:** Include error messages and test names
- **Constrained:** Specify what NOT to change
- **Output:** Request summary of root cause and changes

## Orchestration Patterns

| Pattern | When | How |
|---------|------|-----|
| **Parallel Specialists** | 3+ independent modules | One Task per domain, all in one message |
| **Pipeline** | Strict data dependencies | Agent N output feeds agent N+1 |
| **Fan-out/Fan-in** | Diverse analysis needed | N agents same question, different perspectives, then synthesize |

## Coordinator Burn Discipline

Applies while you coordinate threads or workers (owner ruling 2026-09-25). Cost scales with context size times calls: over half of measured Claude burn was cache reads, and most of it came from calls carrying more than 100k context.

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

## Cross-AI Variant

For implementation-focused tasks (not exploratory), consider Codex agents via `clavain:interserve` — true parallel execution in separate sandboxes, preserves Claude's context for review.

---

*For real-world examples and detailed anti-patterns, read SKILL.md.*
