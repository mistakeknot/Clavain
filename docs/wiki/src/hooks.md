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

An experiment that asks reviewers to review practice changes registers its
launches first with `scripts/review-experiment.py register MANIFEST.json`, by
request ID and exact task text. The hook admits those launches without the
`Review:` line and records them under `~/.local/state/clavain/review-experiments/`.
They never count as reviews. A task with a `Review:` line always counts.
