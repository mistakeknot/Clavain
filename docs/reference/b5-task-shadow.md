# B5 task shadow

Clavain owns the decision. Alephforge (formerly Interfer) serves inference.
The task policy only forecasts a model and effort. It never loads a model,
dispatches work, changes a budget or grants a permission. B5 defaults to off.

## Offline replay

Use Python 3 with PyYAML. Pipe one JSON object per line. Send only metadata.
Exclude prompts, paths, free text, IDs, secrets and tool results.

```sh
printf '%s\n' '{"role":"routine-execution","task_class":"coding","complexity":"C2","privacy":"public","pinned":false,"available":true,"budget_ms":15000}' |
  bash scripts/routing-b5-shadow-report.sh --tasks
```

Each result says `applied: native`, with a candidate or an abstention reason.
Native means leave the original path and all its restrictions intact.
Malformed input and unknown fields abstain. A candidate requires the caller
to attest a routine-execution or scout role, public data, no pin, availability
and C1 or C2 complexity enabled for local work. Supply the agent name when
applicable. Safety and correctness agents are excluded. Preliminary review
means informal feedback only. Independent review and planning are excluded.

The mapping in `config/routing.yaml` names experimental builds. The p95
estimates came from a mixed set of 30 tasks per build on a 4090. They do
not measure the current queue or predict per-class accuracy. An optional
positive integer `budget_ms` excludes unmeasured or slower models. Omit the
budget only when exploring fit without a deadline.

## Resolver observation

Set `ALEPHFORGE_ROUTING_MODE=shadow` before sourcing the library. With
complexity routing active, pass e.g. `--complexity C2 --task-class design
--task-role routine-execution --task-public-unpinned --task-available`
to `routing_resolve_model_complex`. Supply flags only from trusted metadata.
The task branch prints a bounded forecast to stderr and leaves the native
selection on stdout. It makes no health probe. Use offline replay for budgets.
Missing Python dependencies yield an unavailable notice on this path.

The new alias takes precedence over `INTERFERE_ROUTING_MODE` and accepts
only shadow. Other nonempty values switch B5 off. Unset both to return to
the configured default. Untagged calls retain the existing complexity path,
including its shadow health probe. Do not use legacy enforce for task trials.

## Caller metadata in dispatch receipts

Add `--b5-task` before the prompt on a governed dispatch. This optional
argument describes one bounded subtask. The existing `--class` option
controls automatic executor selection and stays independent. For example,
add this option to a routine public coding task when placement is unpinned,
a suitable model is available and the caller allows 15 seconds.

```sh
--b5-task '{"task_class":"coding","complexity":"C2","privacy":"public","pinned":false,"available":true,"budget_ms":15000}'
```

Use only allowed metadata. Never put prompts, identifiers, filenames or
secrets in the argument. Omit it for private or sensitive work. A class
alone is enough to measure demand. Missing eligibility signals abstain.

| Field | Allowed value |
|---|---|
| task_class | Required. tagging, extraction, classification, summarization, compression, coding, brainstorming, design or preliminary-review |
| complexity | C1 through C5 |
| privacy | public |
| pinned, available | JSON booleans supplied by the caller |
| budget_ms | Positive integer up to 86400000 |
| agent | Only fd-safety or fd-correctness to mark a protected agent. Omit for standalone work. |

Dispatch rejects duplicate fields, repeated flags, unknown values and
objects over 1024 UTF-8 bytes before a worker runs. The normalized object
travels across internal retries. Each terminal dispatch receipt gets
`task_class` and `b5_task`. No new fields are written for untagged calls.
Caller metadata cannot set the actual dispatch role, select a provider,
change effort, or authorize a placement. No second inference is requested.

For offline analysis, pipe dispatch receipts to
`bash scripts/routing-b5-shadow-report.sh --receipts`. The report skips
experiment start records and retains each terminal attempt, including
retries. It uses the recorded role, checks that the two class fields agree, and applies the
checkout's current B5 mapping. An untagged or malformed receipt produces
an invalid abstention. Count attempts separately from unique dispatches
when measuring fallback rates. The forecast says nothing about success.
