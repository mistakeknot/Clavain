# Hooks

`hooks/hooks.json` registers hooks on **6** events: `UserPromptSubmit`,
`SessionStart`, `PreToolUse`, `PostToolUse`, `Stop` and `SessionEnd`.

Registered entries per event: `UserPromptSubmit` 1, `SessionStart` 1,
`PreToolUse` 5, `PostToolUse` 6, `Stop` 1, `SessionEnd` 1. The `hooks/` directory holds **43** shell scripts; some are
libraries (`lib-*.sh`) sourced by the registered hooks.

`review-launch-gate.py` refuses T3 `delegate_task` calls, in any role, that name a
gpt-6.2 model or one marked `status: forbidden` in `config/routing.yaml`. It covers
only hosts that run this hook.

It also limits review rounds on `delegate_task`. A call with
role `review` must start its task with a `Review: bead=<id> round=<n>
class=prototype|live|protected` line; the second prototype review and the third
live review of a bead are refused. Protected work has no launch limit, but three
failed rounds still stop every class.

An experiment that asks reviewers to review practice changes has its launches
registered first, by request ID and exact task text. A person runs
`scripts/review-experiment.py register MANIFEST.json` in their own terminal and
types the number of launches to approve them. The command refuses to run inside an
agent session or without a terminal. That stops an agent using the command to get
extra reviews; it cannot stop a process that fakes a terminal or edits the state
files.

The hook admits each registered launch once, without the `Review:` line, and
records it under `~/.local/state/clavain/review-experiments/launches/`, apart from
the review receipts. A repeat of the same request ID is refused, even after a
launch that failed to start: check what happened, then have a replacement
registered under another name. Whitespace around the whole task text is ignored;
any other difference from the registered text is refused.

A task whose first nonblank line starts with `Review:` is never an experiment. In
the exact form above it counts as a review round; in any other form it is refused.
