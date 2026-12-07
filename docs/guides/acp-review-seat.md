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
   below). Subscription sign-in is the only accepted credential. Create the
   worker's private staging root before anything can be copied into it.
2. Read the prompt from stdin (bounded in size and by the deadline) and require
   it to carry exactly one `EXACT-DIFF-BEGIN ... EXACT-DIFF-END` block whose
   bytes hash to the `--diff-sha256` dispatch passed (see "Exact diff"). Then
   read the push counters through `bb` (found on `PATH`), which must all be 0.
3. Run the confinement probe: `launcher --workspace DIR --staging DIR --probe`
   must exit 0 and print `CONFINE-PROBE: PASS` as its last line. The probe's
   staging directory is deleted when it ends.
4. Start `launcher --workspace DIR --staging DIR -- acp --disable-telemetry`
   with a minimal environment (no `BB_*`, no host secrets) and speak ACP over
   its stdio. No client file-system or terminal capability is offered. Requests
   are written without blocking, so an agent that stops reading a large prompt
   cannot hang the worker past its deadline; the agent's output is buffered up
   to 8 MiB and a larger unparsed buffer fails the run.
5. Read the model list from the `session/new` result, then send `session/set_model`
   with the session id and `modelId` `gemini-4-neon` and require a successful
   response before any `session/prompt`. A missing model list, a list that does
   not offer the model, or a refused or malformed selection ends the run with
   no prompt sent (failure class `model_unavailable` or `model_selection_failed`).
6. Answer the agent's permission requests from an allowlist (see "Permission
   scope"). `allow_always` is never chosen.
7. Accept review text only from `agent_message_chunk` updates whose `sessionId`
   is the selected session and that arrive while that session's `session/prompt`
   request is outstanding. Chunks from initialization, model selection, any
   other session or after the response are ignored. The chunks are joined as
   emitted: the worker never inserts a separator. Require stop reason
   `end_turn` and a review whose last non-blank line is exactly `VERDICT: PASS`,
   `VERDICT: PASS WITH NOTES` or `VERDICT: FAIL` (no `BLOCK` or other alias, no
   markup), preceded by a truly empty line, with no verdict line opening the
   review. An empty prompted session fails even if another session spoke.
8. Stop the agent, delete the session staging directory, read the push counters
   again, persist the evidence exclusively (failure to do so exits 74 and prints
   no review), and only then print the review.

### Permission scope

One read-only shell command (grep, egrep, fgrep, rg, cat, ls, head, tail, wc, nl,
cut, tr, sort, uniq, diff, find, file, stat, tree, basename, dirname, pwd, and
`sed -n N,Mp`; the set is unchanged). The command text is tokenized and judged
per command and per argument:

- no redirection, substitution, `..`, `~`, `$`, control character, unquoted
  glob (`*`, `?`, `[`, comma braces; quote them to pass a pattern) or
  `find -exec`-style action;
- per-command option refusals apply to combined short flags and to abbreviated
  long options: `sort -uo out`, `sort --out=x`, `--compress-program`, `-T`,
  `rg --pre`/`-z`/`--follow`/`-L`, `grep -R`, `ls -L`/`-H`, `find -L`/`-follow`,
  `tree -o`/`-l`, `stat -L`, `diff -l`, `wc --files0-from`, any `file` flag but
  `-b`/`-i`/`--mime*`, and a second operand to `uniq`;
- every path-like argument must lie inside the repository by its text. An
  absolute path outside it is refused even if it does not exist on the host:
  paths such as the sandbox's `/tmp` or its staged `$HOME` exist only inside the
  sandbox, so the host's disk says nothing about them;
- repository symlinks are not followed: a path component that is a symlink is
  accepted only when its target is relative and stays inside the repository.
  Absolute and escaping targets are refused rather than judged, because the
  host cannot tell where a link resolves inside the sandbox. This is a
  host-side text-and-disk check of the requested names, not proof about what
  the sandbox resolves; the read-only mount and the sandbox's filesystem view
  remain the boundary;
- a request that names a working directory other than the session's (`cwd`,
  `workdir`, `directory`, ... however spelled), carries an environment, or lists
  a location outside the repository is refused.

Everything else is rejected, including every non-command request.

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
It prints a `CONFINE-INFO` line naming the `bwrap` and `agy` binaries and their
sha256 before the result; the worker records it as informational evidence.

**Staging and credentials.** The worker owns staging: it creates one private
root, gives the launcher an empty subdirectory per step (`--staging DIR`), and
deletes each after the step and the root on every exit, including a timeout,
a signal and an error. The launcher arms its own cleanup before it copies
anything and refuses a non-empty, linked or foreign-owned staging directory.
Staged sign-in material is **discarded**. Nothing is ever copied back to the
host: a sandbox process that replaces its staged token changes only a copy that
is then deleted, and cannot touch the real sign-in. A token that needs
refreshing is refreshed by a separately authorized host sign-in flow, not by
this launcher. Helpers and the agent run in their own process group; teardown
sends SIGTERM and then SIGKILL (bounded) to the group and to every descendant
of the worker, whether or not the launcher already exited (the worker marks
itself a child subreaper on Linux so orphans and `setsid` helpers stay
reachable).

**Seeded configuration.** The copied `settings.json`, `jetski_state.pbtxt` and
every file under the copied `config/` are inspected before anything launches
(`acp-review-worker.py --check-config`). A key or value that selects an API key,
a cloud project or AI credits, an `auth_type`-style setting that names one, or
Google API key material makes the launcher exit 72 (the probe prints
`CONFINE-PROBE: FAIL`). Only a category and the file are reported, never a value
or a key name. A linked or oversized config file is refused as unscannable. The
sign-in token file itself is not scanned; the sign-in destination is unchanged.

| Variable | Meaning |
|---|---|
| `CLAVAIN_ACP_LAUNCHER` | Launcher to run (default `scripts/confine-agy-review.sh`). A trusted operator seam: it must honor the same `--workspace`, `--staging`, `--probe` and `--` contract. See "Trust and limits". |
| `CLAVAIN_ACP_AGY` | agy binary copied into the sandbox (default: `agy` on `PATH`). |
| `CLAVAIN_ACP_AGY_HOME` | agy sign-in source directory (default `$HOME/.gemini`). |
| `CLAVAIN_ACP_TIMEOUT` | Deadline in seconds (default 1200) for the whole worker run: prompt read, both push-count reads, the confinement probe and the ACP turn. Must be a finite number above zero; anything else is refused before anything starts. Each preflight subprocess gets at most the time that is left. Stopping the agent after expiry may take about 12 s more. |

`bwrap` and `bb` have no override variables: both are found on `PATH`, and the
resolved real path and sha256 of `bb` and of the launcher are recorded in the
evidence.

## Trust and limits

`CLAVAIN_ACP_LAUNCHER` is documented and kept as a trusted operator seam; the
engine trusts the probe result of whatever launcher it is given. To keep that
from silently counting as the normal sandbox proof, evidence records the
launcher's real path and sha256, and the receipt re-derives whether it is the
bundled `scripts/confine-agy-review.sh` of this checkout (same real path and
sha256). A receipt from any other launcher is still written but carries
`gate_review_eligible: false`, so it cannot satisfy an ordinary review gate; the
offline tests that stand in for the launcher (a fake launcher and agent, a fake
`bb` first on `PATH`) therefore produce ineligible receipts, while the
real-`bwrap` test, where the bundled launcher really confines the stand-in
agent, produces an ordinary one.

Every script, the evidence and the receipt are files written by the same
operating-system account that runs them. A caller under that account can edit
any of them. The attempt id, digest and hash bindings, the exclusive evidence
creation and the ineligibility mark are procedural integrity checks against
mistakes, stale files and cross-wired runs; they are not operating-system
authorization and not resistance to a malicious same-account caller. The `bb`
counters are the invoking thread's own and are read from whichever `bb` is on
`PATH`.

## Exact diff

The reviewer's filesystem view has no git directory (a linked worktree keeps it
outside the mounted path), so the current files are not evidence of the
reviewed change. A counted run therefore requires the receipt flags (`--repo
--repo-id --pr --head --base`); dispatch runs `git diff --no-ext-diff
--no-textconv --no-renames --binary BASE HEAD` on the host, requires its sha256
to equal the receipt's `diff_sha256`, and places it in the prompt between
`EXACT-DIFF-BEGIN repo=... pr=... base=... head=... sha256=... bytes=N` and
`EXACT-DIFF-END sha256=...`. The worker re-verifies the block (exactly one,
exact byte count, digest equal to `--diff-sha256`, trailer in place, no second
header outside it) before any model runs and fails with 64 otherwise. The run
is refused before launch when the diff is empty, over 4 MiB, not UTF-8, or does
not match the digest. The packet is read-only text in the prompt: nothing from
git is exposed inside the sandbox, and the checkout is not required to be at the
head.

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
blank line (for this engine the shared parser's other spellings, `BLOCK` and a
first-line verdict, are not accepted). The reviewer identity is `gemini-4-neon`
(lab `google`).

Evidence is private to the attempt. The worker writes
`<output>.<attempt id>.acp-evidence.json` by exclusive create: a file already
there (stale or planted) is an error, never overwritten or adopted. If it cannot
be written the worker exits 74 and prints no review. The file carries the
attempt id, the digest of the exact diff, the digest of the review bytes printed,
the session that produced them, the launcher and `bb` identities, the push
counters and the confirmed `session/set_model` selection. The receipt copies
`engine`, `model`, `model_selection`, `push_counts_before`/`push_counts_after`
and `acp_*` fields from it only when it reports outcome `ok`, a passed probe,
the same model, all counters 0, a selection of that model in the same session
that produced the review, **and** the attempt id equals this dispatch's
`ATTEMPT_ID`, the diff digest equals the receipt's `diff_sha256`, and the review
digest equals the sha256 of the `-o` file. A stale file from another attempt, an
evidence file paired with other output, or output replaced afterwards fails one
of those bindings.

No counted receipt is written when the launcher is missing or not executable,
the confinement probe fails (including a metered setting in the seeded config),
the prompt lacks the exact diff, the model is not offered or its selection
fails, a push counter is nonzero or unavailable, the deadline expires, the agent
stops with anything but `end_turn`, the review is empty or its verdict line is
not exact, or fresh evidence cannot be persisted. Evidence is still written
where possible with the failure class so the cause is visible.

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
  It gets the exact reviewed range as text in the prompt instead (see "Exact diff").
- The host does not check that the checkout under review is at `--head`; the
  exact diff is the evidence for the range, the current files are not.
- The engine does not support held prompts, usage budgets or review scratch.
