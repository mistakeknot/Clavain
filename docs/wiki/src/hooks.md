# Hooks

`hooks/hooks.json` registers hooks on **5** events:
`SessionStart`, `PreToolUse`, `PostToolUse`, `Stop` and `SessionEnd`.

Registered entries per event: `SessionStart` 1,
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

A session can run this hook twice for one launch: once from the plugin and once from
its own settings. On Claude Code both copies see the same session and tool call, so
the launch counts once, with or without a request ID. The record keeps a hash of the
two. On a host that does not name its tool calls, a launch without a request ID still
counts once per copy.

An experiment that asks reviewers to review practice changes has its launches
registered first, by request ID and exact task text. A person runs
`scripts/review-experiment.py register MANIFEST.json` in their own terminal and
types the number of launches to approve them. The command refuses to run without a
terminal, or when an environment variable shows that it is inside a T3, BB, Claude,
Codex or Antigravity session. That stops an agent using the ordinary command to get
extra reviews. It does not prove that a person typed the answer, and it cannot stop
a process that fakes a terminal or edits the state files.

The hook admits each registered launch once, without the `Review:` line, and
records it under `~/.local/state/clavain/review-experiments/launches/`, apart from
the review receipts. A repeat of the same request ID is refused, even after a
launch that failed to start: check what happened, then have a replacement
registered with a new request ID and another experiment name. Whitespace around the
whole task text is ignored; any other difference from the registered text is
refused. The manifest, each task file and the resulting registration may each be at
most 1 MiB.

A task whose first nonblank line starts with `Review:` is never an experiment. A
line with at least the fields above, and optionally `stage=`, `replaces=` and
`approved=`, counts as a review round; a malformed line is refused.

When `~/.config/clavain/job-models.json` (or `CLAVAIN_JOB_MODELS`) exists, a review must set its provider, an exact `target.model` and the effort option that the provider reads, as the file's `review` job lists them for that provider's plan, and have the line `Authors: <plan>[,<plan>]` below the header, without the reviewer's own plan. With `named="<where the owner named it>"` on that line, other settings are allowed too, but never a reviewer from an author's lab. Without that file the hook behaves as before; an unreadable, over-64 KB or malformed file refuses reviews only.
