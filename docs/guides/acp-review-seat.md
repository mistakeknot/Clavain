# Confined ACP review seat (crosslab-neon)

`--to acp` is a review engine for one seat: `crosslab-neon`, model `gemini-4-neon`
(Google lab), in the `cross-lab-review` role. It is reached only through
`--role cross-lab-review`; the resolved child receives `--to acp`. Direct use
outside that role, with any other model, or with `--via`, `--tier`, images,
passthrough flags, `--review-scratch` or a writable `-s` is refused before any
process starts.

## Routing

`crosslab-neon` is listed as the last fallback of `crosslab-opus`, so it follows
`crosslab-sol`, `crosslab-astra` and `crosslab-opus` for a non-Google producer.
No other role lists it. `ic` removes it by `producer_model_conflict` when the
producer is a Gemini or Google model, and dispatch refuses a Google or
unidentifiable `--producer-identity` again before launching, so Neon never
reviews its own lab's work. It is not a frontier seat: reviews that require a
frontier reviewer never resolve to it.

The profile declares `reasoning_effort: medium` because the resolver requires an
effort. The engine does not set or enforce the effort; the seat runs at whatever
the agent defaults to. The model is different: the agent starts on its own
default, so the worker selects `gemini-4-neon` explicitly (step 5 below) and a
session that was not switched never reviews.

## What the engine does

`scripts/acp-review-worker.py` runs one turn and prints the reviewer's message
on stdout, which dispatch writes to the `-o` file like any other review. Steps:

1. Start one deadline for the whole command (`CLAVAIN_ACP_TIMEOUT`, below).
   Refuse when any API-key, cloud-project or AI-credit variable is set (see
   below). Subscription sign-in is the only accepted credential.
2. Read the prompt from stdin (bounded in size and by the deadline), then the
   push counters through `bb` (see below), which must all be 0.
3. Run the confinement probe: `launcher --workspace DIR --probe` must exit 0 and
   print `CONFINE-PROBE: PASS` as its last line.
4. Start `launcher --workspace DIR -- acp --disable-telemetry` with a minimal
   environment (no `BB_*`, no host secrets) and speak ACP over its stdio. No
   client file-system or terminal capability is offered. Requests are written
   without blocking, so an agent that stops reading a large prompt cannot hang
   the worker past its deadline; the agent's output is buffered up to 8 MiB
   and a larger unparsed buffer fails the run.
5. Read the model list from the `session/new` result, then send `session/set_model`
   with the session id and `modelId` `gemini-4-neon` and require a successful
   response before any `session/prompt`. A missing model list, a list that does
   not offer the model, or a refused or malformed selection ends the run with
   no prompt sent (failure class `model_unavailable` or `model_selection_failed`).
6. Answer the agent's permission requests from an allowlist: one read-only shell
   command (grep, egrep, fgrep, rg, cat, ls, head, tail, wc, nl, cut, tr, sort, uniq,
   diff, find, file, stat, tree, basename, dirname, pwd, and `sed -n N,Mp`), with no
   redirection, substitution, `..`, `~`, `$`, control character, absolute path
   outside the repository, `find -exec`-style action, `rg --pre` or `sort -o`.
   Everything else is rejected, including every non-command request.
   `allow_always` is never chosen.
7. Require stop reason `end_turn` and a nonempty review, stop the agent, read
   the push counters again, and only then print the review.

The repository is mounted read-only by the launcher; the allowlist is a second
layer. Nothing writes to the repository, and the prompt file lives outside it.

## Launcher

`scripts/confine-agy-review.sh` is an unprivileged `bwrap` launcher adapted from
the Neon shadow-review confinement: read-only system directories, a tmpfs home
seeded with only agy's own sign-in and configuration files, a cleared
environment, private `/tmp`, shared network, and the repository mounted
read-only at its own path as the only exposed host directory. It refuses to
launch without `--disable-telemetry`. Its probe checks inside the sandbox that
the repository and a file in it are not writable, that the host home entries
`.ssh`, `.config`, `.aws`, `.gnupg` and `projects` are absent, that no
credential-shaped variable exists, and that only the private `/tmp` is writable.

| Variable | Meaning |
|---|---|
| `CLAVAIN_ACP_LAUNCHER` | Launcher to run (default `scripts/confine-agy-review.sh`). Must honor the same `--workspace`, `--probe` and `--` contract. |
| `CLAVAIN_ACP_AGY` | agy binary copied into the sandbox (default: `agy` on `PATH`). |
| `CLAVAIN_ACP_AGY_HOME` | agy sign-in source directory (default `$HOME/.gemini`). |
| `CLAVAIN_ACP_BWRAP` | `bwrap` binary (default: `bwrap` on `PATH`). |
| `CLAVAIN_ACP_BB_BIN` | `bb` binary for push counts (default `bb`). |
| `CLAVAIN_ACP_TIMEOUT` | Deadline in seconds (default 1200) for the whole worker run: prompt read, both push-count reads, the confinement probe and the ACP turn. Must be a finite number above zero; anything else is refused before anything starts. Each preflight subprocess gets at most the time that is left. Stopping the agent after expiry may take about 10 s more. |

Another launcher can replace the bundled one only if it enforces at least the
same confinement; the engine trusts the probe result of whatever launcher it is
given.

## Push counts

The engine runs agy as a plain confined subprocess and spawns no bb thread. It
measures `bb push-notifications counts --thread "$BB_THREAD_ID" --json` before
and after the run and requires `question`, `turn-end` and `error` to be integers
equal to 0 both times. The counters are the invoking thread's; they show that
thread stayed quiet while the review ran, and cannot attribute a push from
another source. A missing `BB_THREAD_ID`, a missing or failing `bb`, malformed
counters, or any nonzero counter before or after fails the run. A thread that
has already pushed therefore cannot run this seat.

## Subscription only

The run is refused, before any process starts, when the environment contains any
variable whose name starts with `GEMINI_`, `GOOGLE_API`, `GOOGLE_GENAI_`,
`GOOGLE_CLOUD_`, `GOOGLE_APPLICATION_`, `VERTEX`, `CLOUDSDK_`, `AISTUDIO` or
`AI_STUDIO`, contains `AI_CREDIT` or `AICREDIT`, or starts with `AGY_` or
`ANTIGRAVITY_` and contains `KEY`, `TOKEN`, `CREDIT` or `SECRET`. Presence is
enough; an empty value is refused. The message names the variable, never its
value. The sandbox starts with a cleared environment in any case.

## Receipt and evidence

A requested review receipt is written by the existing cross-lab review receipt
path (`scripts/lib-review-receipt.sh`) only when the final line is
`VERDICT: PASS`, `VERDICT: PASS WITH NOTES` or `VERDICT: FAIL`, preceded by a
blank line. The reviewer identity is `gemini-4-neon` (lab `google`). For this
engine the receipt also carries `engine`, `model`, `model_selection`,
`push_counts_before` and `push_counts_after` (each `{question, turn-end, error}`),
copied from the worker's evidence file `<output>.acp-evidence.json` only when
that file reports outcome `ok`, a passed confinement probe, the same model, all
counters 0, and a `model_selection` that records the worker's confirmed
`session/set_model` of that same model (`method`, `session_id`, `model_id`,
`default_model_id`, `available_model_ids`, `confirmed`). The top-level `model` is
only what was requested; the selection is what happened on the wire.

No counted receipt is written when the launcher is missing or not executable,
the confinement probe fails, the model is not offered or its selection fails, a push counter is nonzero or unavailable, the
deadline expires, the agent stops with anything but `end_turn`, the review is
empty, or the verdict line does not parse. The evidence file is still written
with the failure class so the cause is visible.

## Not covered

- `session/set_model` and the `models` block of `session/new` follow the ACP
  specification's session-model extension and have been exercised only against
  offline stand-ins, never a live agent. If the real agent differs, the run fails
  closed (no prompt, no receipt); it does not fall back to the agent's default.

- The agent's permission-request payload shape follows the ACP specification and
  has been exercised only against an offline stand-in. A request the allowlist
  cannot read as a command is rejected, so an unexpected shape costs review
  depth, not safety.
- A repository that is a linked git worktree has its git directory outside the
  mounted path; the reviewer can read files but not run git history commands.
- The engine does not support held prompts, usage budgets or review scratch.
