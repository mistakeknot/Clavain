# Parallel Agents & Coordinator Burn Reference

On-demand prompt templates, orchestration patterns, and burn-discipline context for `skills/executing-plans/SKILL.md` (`Mode C: Parallel Agents & Coordinator Burn Discipline`).

## When to Use / Not Use Parallel Agents

- **Use:** 3+ (or 2+) failures or tasks with different root causes, no shared state, each problem self-contained.
- **Skip:** Failures are related (fixing one might fix others), agents would edit the same files, or you do not know what is broken yet.

## Parallel Dispatch Pattern

1. **Identify Independent Domains:** Group by what is broken (e.g., File A = tool approval flow, File B = batch completion, File C = abort). Each domain must be independent.
2. **Focused Agent Tasks:** Give each agent specific scope, clear goal, constraints ("Do NOT change production code"), and expected output format (summary of root cause and changes). Never paste session history.
3. **Dispatch in Parallel:** Every spawn names a model — execution `model: sonnet`, validation `model: opus`, frontier-in-the-loop `model: inherit` (routing doctrine, `commands/model-routing.md`). Unpinned spawns inherit the session model. Multiple dispatch calls in one response run concurrently; one per response runs sequentially:
   ```typescript
   Task("Fix agent-tool-abort.test.ts failures", model="sonnet")
   Task("Fix batch-completion-behavior.test.ts failures", model="sonnet")
   Task("Fix tool-approval-race-conditions.test.ts failures", model="sonnet")
   // All three run concurrently
   ```
4. **Review and Integrate:** Read each summary → verify fixes do not conflict → run the full test suite → spot-check for systematic errors.

## Agent Prompt Structure

```markdown
Fix the 3 failing tests in src/agents/agent-tool-abort.test.ts:

1. "should abort tool with partial output capture" - expects 'interrupted at' in message
2. "should handle mixed completed and aborted tools" - fast tool aborted instead of completed
3. "should properly track pendingToolCount" - expects 3 results but gets 0

These are timing/race condition issues. Your task:
1. Read the test file and understand what each test verifies
2. Identify root cause - timing issues or actual bugs?
3. Fix (replace arbitrary timeouts with event-based waiting, fix bugs, adjust expectations)

Do NOT just increase timeouts.
Return: Summary of what you found and what you fixed.
```

## Common Prompt Mistakes

- **Too broad:** "Fix all the tests" → agent gets lost. Use: "Fix agent-tool-abort.test.ts".
- **No context:** "Fix the race condition" → agent does not know where. Paste error messages.
- **No constraints:** Agent might refactor everything. Add: "Do NOT change production code".
- **Vague output:** "Fix it" → you do not know what changed. Use: "Return summary of root cause and changes".

## Orchestration Patterns

- **Parallel Specialists:** 3+ independent modules, no shared files — launch all `Task(...)` calls in one message.
- **Pipeline:** Sequential handoff when tasks have strict data dependencies (Agent 1 design → Agent 2 implement → Agent 3 tests).
- **Fan-out / Fan-in:** N agents examine the same question from different perspectives (security, performance, UX) → synthesize findings.
- **Cross-AI Variant:** For well-scoped implementation tasks with clear file lists and separate sandboxes, delegate via `clavain:delegate-work` (or `/clavain:interserve`); keep deep cross-file architecture and exploratory investigation in Claude.

## Coordinator Burn Discipline Notes

Owner ruling 2026-09-25: cost scales with context size times calls — over half of measured Claude burn was cache reads, mostly from calls carrying over 100k context.

- **Cache window & concurrency:** waits and wakeups stay under 270s or go to 1200s+ (a ~300s wait expires the 5-minute prompt cache and rewrites it in full). Run at most 2–3 concurrent workers per coordinator and stagger the rest.
- **Session seat immutability & carry-forward:** a running session cannot change its own model; planning and review keep their roles. Until Quilan carry-forward ships, each self-handoff passes the `Seat:` block on so every generation has it.
- **Campaign context:** campaign sessions (`CLAVAIN_POLICY_PROFILE` nonempty and not `default`) must supply campaign-scoped context; `CLAVAIN_DECISION_CONTEXT` is inherited unless `--context-file` overrides it. Governed roles do not probe the pool; capacity handling stays in dispatch. A stderr `fallback` line naming the head and chosen seat means the spawn used a fallback seat.
- **Model policy & exhaustion:** per `config/fleet-policy.yaml`, `gpt-6.2-astra` and `gpt-6.2-sol` are forbidden as primary or fallback models; use `gpt-6.3-astra` when Claude is exhausted. Note: `route-spawn.sh` currently refuses only `gpt-5.6-sol` in code — verify the resolved model before spawning and stop rather than launching any forbidden `gpt-6.2-*` seat (`gpt-6.1-sol` is allowed where policy permits). With no eligible seat, `route-spawn.sh` exits 3: report it and do not spawn. A family counts as exhausted by bb's `switchThreshold` rule only when every up Claude account has an active family window.
- **Measurement:** run `scripts/burn-report.py --since <ISO time>` for weighted burn by thread lineage, model, hour, and context size plus 5-hour pace.
