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
   read the push counters through the operator-pinned `bb` path, which must all
   be 0. PATH-only fallback is diagnostic. Counted eligibility also requires
   the recorded network-scope ruling and a re-verified resolver/candidate walk.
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
   response naming the requested model in the same session before any
   `session/prompt`. A missing model list, a list that does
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

**Seeded configuration.** A nonempty subscription token and a supported auth
selector are required. The source configuration is inspected for metered auth;
only the token and minimal selector are staged. General config, state and builtin
assets are not copied. `SUBSCRIPTION_MODES` is the launcher's one mode allowlist.
Unknown or missing modes refuse. Its compatibility and billing behavior remain
unverified pending the steward's live run.

## Trust and limits

`CLAVAIN_ACP_LAUNCHER` remains a trusted operator seam. Ordinary eligibility
requires the bundled launcher plus a matching operator pin file for all three
runtimes, matching probe/session identities, no agy/home override, and fresh
attempt-bound evidence. Missing or mismatched pins, PATH fallbacks, custom
launchers and stand-in runtimes produce diagnostic evidence. The real-bubblewrap
fixture verifies mounts but its stand-in agent and counter are diagnostic.
Diagnostic receipts are separate from ordinary numbered receipt chains and do
not consume ordinary review rounds. These controls are procedural for a shared
account, not a security boundary against the operator.

## Exact diff

The reviewer's filesystem view is an archive of the requested head with no Git
metadata or caller-local files. The exact base-to-head diff is delivered
separately as the evidence of the reviewed change. A counted run therefore requires the receipt flags (`--repo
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
- Both ordinary clones and linked worktrees expose only the archived requested
  head, without Git metadata or ignored/untracked files. Git history commands
  are not available; the exact reviewed diff is in the prompt.
- Archive export attributes may omit or substitute supplementary files. The
  exact diff remains unfiltered and digest-bound.
- The engine does not support held prompts, usage budgets or review scratch.

## Round-two integrity and residual gates

ACP parses, hashes and receipts one private review snapshot. Normal output is
published atomically from those bytes. Diagnostic receipts live outside the
ordinary numbered chain. Only validated, eligible, successful runs can consume
the ordinary review budget; provider failure and rejected evidence cannot.

The supplementary mount is an archive of the requested head. It excludes Git
metadata, ignored/untracked files and changes from the caller's current tree.
Archive export attributes may omit supplementary files; the exact diff remains
in the prompt. Failure to prepare the archive refuses the run.

Runtime recognition is procedural for processes sharing the account. The operator
pins canonical paths and SHA256 hashes in `CLAVAIN_ACP_RUNTIME_PINS` (default
`$XDG_CONFIG_HOME/clavain/acp-runtime-pins.json`, or
`$HOME/.config/clavain/acp-runtime-pins.json`). No file or no match means
 diagnostic evidence, not ordinary gate eligibility. The operator supplies the
real pins during the steward's live run and records them in the PR; this change
neither guesses those identities nor writes user configuration.

The JSON format is `{"schema_version":1,"binaries":{"agy":{"path":"/canonical/agy",
"sha256":"<64 lowercase hex>"},"bwrap":{"path":"/canonical/bwrap","sha256":"<64 lowercase hex>"},
"bb":{"path":"/canonical/bb","sha256":"<64 lowercase hex>"}}}`. A fixture pin file
can set `"diagnostic":true` to keep stand-in evidence diagnostic even when hashes
match. Explicit agy/home overrides remain diagnostic. With pins, commands are
selected by their canonical pinned paths; fallback PATH discovery is diagnostic.
Probe and session identities must agree and live hashes must still match.
These are same-account procedural checks, not an authorization boundary.

Subscription preparation requires a nonempty OAuth credential and the explicit
`oauth-personal` auth selector; unknown or missing selectors are refused. The
launcher keeps the permitted selectors in the named `SUBSCRIPTION_MODES`
constant so the steward can correct the allowlist after live verification. Only the token
and minimal selector are staged, without builtin assets or copied general
configuration. The real agy schema, confirmation extension, ability to operate
with this minimal home, and subscription-only billing remain UNVERIFIED and are
open gates for steward live acceptance. A model acknowledgement or model-state update must positively name the requested
model. Missing, unparseable, default or contradictory state refuses the turn;
empty acknowledgements alone never confirm selection. The real wire response
shape remains unverified until the live run.

Named residual risk — unrestricted network: the sandbox shares host networking.
It can reach host-local services and arbitrary destinations, not just Google.
No egress allowlist is implemented. Owner ruling on this surface is an OPEN GATE
before ordinary production acceptance. Runtime recognition is not that ruling.

## Final-round eligibility and deadline rules

Installing runtime pins alone never enables counted output. The operator pin
file must additionally contain `network_scope_ruling` with a nonempty
`ruling_id` naming the recorded owner ruling and `scope` equal to
`host-shared-network`. This field is absent by default; no real ruling is
provided or inferred here. Tests use fixture-only values, never installed data.
Until the owner rules, every ACP receipt remains diagnostic.

Dispatch re-resolves the captured routing decision and checks that the selected
`crosslab-neon` candidate follows an exhausted prefix. A Boolean resolved flag
or a policy hash alone cannot qualify. These are procedural consistency checks
for a shared account, not caller authentication.

Public output paths are made absolute before changing workdir. Atomic
publication treats the destination as a file, refusing directories and links to
directories. The public verdict sidecar uses the same basename, and private
snapshots and staging are removed at exit.

Stderr is captured through a pipe with a 128 KiB cap and bounded reads. The
whole-worker timer covers evidence fsync and output delivery; stdout writes are
nonblocking and deadline-aware. Stalled consumers refuse the run. Teardown is
attempted once per session, with independent staging/log/failure-evidence
cleanup and the documented separate teardown grace.
