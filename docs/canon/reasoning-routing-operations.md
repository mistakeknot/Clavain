# Reasoning routing operations

Operational recipes and historical rationale for the [required routing canon](reasoning-routing.md). Read the relevant section when the task needs capacity recovery, host synchronization, or calibration. The short canon governs if wording differs.

Clavain owns model assignments and the executable policy in `config/routing.yaml`.
Sylveste owns the principle; Intercore enforces declared judgments; adapters carry
the packaged contract to each host. A standalone Clavain checkout contains this
canon, policy, instructions, adapters, and dispatch scripts. Intercore (`ic`),
Python 3, jq, and the selected model CLI are runtime dependencies.

## Capacity failure and fallback

Capacity exhaustion is an operational failure. It consumes no capability strike,
and it must neither silently downgrade the work nor silently stall it. The remedy
is a declared, ordered fallback that is visible in the receipt.

The user's 2026-09-10 ruling makes Opus the capacity substitute for a frontier
seat, including independent plan review. That substitution lives in
the packaged default policy rather than in a per-caller snapshot. Since
2026-09-25 Opus 5.5 (`claude-opus-5-5`) has replaced both Fable 5.1 and Opus 5
in every default Opus seat: it is the
`plan-review` primary and the `planning` primary (`planning-opus`);
`deep-opus`,
`routine-sonnet`, `scout-sonnet` and `release-sonnet` are the last entries of the
chains that reach them. `plan-review`, `deep-execution`, `routine-execution`,
`scout` and `release-preparation` therefore each have a reachable destination
outside the Codex lane. Ordering carries the preference: a substitute is selected
only after the seats ahead of it are excluded, so the default routes are unchanged
while the primaries are up.

One role deliberately has no capacity substitute. `release-authority` belongs to
the running main session; substituting it is an authority change rather than a
fallback, and that stays unchanged — commit/push/deploy/publication approval
stays with the main integrator regardless of Codex availability.

`main-integrator` previously had no capacity substitute for the same reason
(resolving it elsewhere would not change the running parent model). mk ruled
2026-09-25 that Codex exhaustion must never block development on any project,
so `main-sol` now falls back to `pilot-opus`. That fallback is informational,
not delegated: it tells the running session which model it should itself claim
when both Astra and Sol are out, the same way the `ci-campaign-pilot` profile
already used `pilot-opus` for this role in its scoped campaign. `pilot-opus`
declares `backend: main`, and `_dispatch_role_profile` (`scripts/dispatch.sh`)
still refuses to spawn any `backend: main` candidate as a delegated subprocess
— a `main-integrator` fallback_chain entry is read by the running session
choosing its own model, never fed to a dispatched worker.

Ordinary execution roles reached the same floor earlier: `fast`/`fast-clavain`
(routine-execution/scout tier aliases) fall back to the Sonnet capacity seats
`routine-sonnet`/`scout-sonnet` already declared for those roles, and
`deep`/`deep-clavain` fall back to `deep-opus`, matching `deep-astra`'s own
Opus terminus. These tier names are resolved by bare `--tier <name>` (not
`--role`), a separate surface `ic route dispatch --tier=...` does not walk —
`scripts/dispatch.sh` reads each tier's `fallbacks:` directly (see
`scripts/tier-fallback-chain.py`) and retries through the same
`quota_exhausted`/`model_unavailable`/... classes as role dispatch.

`validation-sol` gained the same terminal fallback: `[validation-opus,
validation-sonnet]`. Before this it was the one Codex seat in the `validation`
chain with no declared exit — reachable as the *first* candidate whenever
`cross_lab_first` reorders a Claude producer's chain ahead of `validation-opus`
(see below), so a Codex outage on a Claude-authored review had nothing to fall
to in that reordered position. `producer_model_conflict` and the existing
`validation-opus -> validation-sonnet -> validation-sol -> validation-kimi`
chain are unaffected: Intercore dedupes an already-visited profile_ref, so the
new edge cannot reintroduce a seat the walk already excluded or already used.

The role-resolved kimi seat (`validation`, `cross-lab-review`, `plan-review`)
is asked to use Bash, Read, Glob and Grep and not Write or Edit, so it can run
a plan's Verification the way the claude seat does. That tool list is a request
to kimi, not a barrier: a shell can write anywhere the process can. Dispatch
adds the following, each with the condition under which it holds:

- **Copies.** The seat runs in a disposable copy of the checkout detached at
  HEAD (a plain copy when the directory is not a git work tree), with a copy
  of the plan directory, not the originals. Uncommitted changes are not in
  the copy; a warning says so.
- **Change detection, copies only.** Both copies are fingerprinted (file
  content, modes, symlinks, ignored files, everything under `.git`, and `.git/index` by mode, raw
  bytes and staged contents) before and after the run. A difference, a
  copy that was removed, or a copy that cannot be read completely is an error
  verdict and a failed dispatch. The fingerprint says nothing about any other
  path. A seat can also change a file and change it back; nothing records
  that.
- **Filesystem boundary, only with `bwrap`.** The seat runs with tools only
  where `bwrap` can create a sandbox. Where it cannot (or
  `CLAVAIN_SEAT_BWRAP=0`), dispatch prints a warning and gives the seat the
  toolless profile, the same as a direct `--to kimi` dispatch (no Bash, no
  `--add-dir`, no stream-json); it cannot run verification, so it is expected
  to answer `UNRUN` (the verdict word is not enforced), and the
  sandbox mode is reported as a toolless fallback. This choice is made before
  the agent file and arguments are built. Where `bwrap` works, the run gets a
  read-only root with only the copy and its temp dir writable, in its own
  process namespace so nothing it starts outlives it.
  kimi's own state directories (`~/.kimi-code`, `~/.kimi`,
  `~/.config/kimi-code`, whichever exist) are replaced inside the sandbox by
  scratch copies that are discarded after the run: small entries are copied
  (large ones such as sessions and caches start empty), kimi's `credentials`
  entry is a copy because kimi rewrites it on start, and entries named like
  login or token material, plus the binaries, are mounted read-only. So a
  write by the seat does not reach the real state directory, and a token
  refreshed inside the seat is lost with the copy. The ruling file is outside
  the writable mounts.
- **Credential directories, only with `bwrap`.** Under `$HOME`, each of these
  that exists is masked for the seat (an empty tmpfs for a directory, an empty
  read-only file for a file): `.ssh`, `.gnupg`, `.aws`, `.config/gh`,
  `.config/jev`, `.netrc`, `.git-credentials`, `.docker/config.json`,
  `.codex`, `.claude`, `.config/claude`, `.anthropic`, `.config/gcloud`,
  `.kube`, `.password-store`, `.local/share/keyrings`. Paths are compared
  after resolving symlinks, and a masked symlink is masked at its target.
  Two exceptions leave a listed path unmasked, with a note: it holds the kimi
  binary (either its entry on `PATH` or the target that entry resolves to) or
  the seat's sandbox directory, because the launch needs it. kimi's state
  directories are not an exception: one that resolves onto, into or above a
  masked location (for example `~/.kimi` as a symlink to `~/.ssh`) is not
  bound, a note says so, and the seat sees that location as masked. The same
  check applies to each state entry that would be mounted from the host (the
  login-like entries and binaries): an entry that resolves, through a symlink
  or a symlinked ancestor, onto, into or above a masked location is skipped
  with a note and the other entries are bound as usual. A symlink nested
  inside a bound or copied entry resolves inside the sandbox, where masked
  locations are empty. This is a fixed list of known locations, and the checks
  are by path. Credential locations outside the list, other readable home
  directories, and hard links and other aliases of a credential file can stay
  readable.
- **`--kimi-unsafe`.** It runs plain kimi with no sandbox and no tool
  restriction. It is refused (error, exit 1) with `--role validation`,
  `--role cross-lab-review` and `--role plan-review`, so a review seat gets
  tools only inside the `bwrap` sandbox. It still works for direct
  `--to kimi` dispatches with trusted input.
- **Not restricted either way.** Reads of any other file the user can read.
  kimi's own login material is readable by the seat (kimi needs it to call
  its API; a known limit), and the seat has network access.
- **Reading the ruling.** The ruling is kimi's final assistant message
  (`--output-format stream-json`), taken from a stream with no malformed
  record (a line starting with `{` that is not a JSON object) and nothing but
  blank lines and `meta` records after that message. That message must have no
  `tool_calls`, or a null or empty list (any other value, an empty object
  included, makes it not a final message). It must open with a `VERDICT:`
  line whose value is exactly the bare token `PASS`, `FAIL` or `UNRUN`; any
  other value, decorated or suffixed forms included, is an error.
  It must hold no other line that starts with `VERDICT:` (a list, quote or
  heading marker before it still counts) and must not name a different verdict
  word after a `VERDICT:` elsewhere. Narration, quoted output and tool results
  are never read. Any other shape is an error verdict, not a pass. Not
  detected: a record forged into the stream by a process the seat started,
  while kimi was still running, that looks like kimi's own last record. Under
  `bwrap` the process namespace stops such a process surviving kimi; without
  it nothing does.

A direct `--to kimi` dispatch stays toolless because it may carry untrusted
input.
Distinct profile_refs can still name one seat (`crosslab-opus` and
`validation-opus` are both Opus 5.5), so the dispatch walk also skips a
candidate whose backend and model already failed on capacity in the same walk.

Frontier authoring — `planning`, `frontier-planning`, `escalation` — runs
`planning-opus` first (Opus 5.5 plans first), then `planning-astra`,
then `planning-sol` for plain `planning`. Astra is the cross-lab reviewer of
Opus-authored plans and the fallback author when Opus is unreachable. Frontier-required
routes exclude Sol and Sonnet, so they end at Astra; plain `planning` can continue
through Sol to its Sonnet fallback. An Opus-authored plan still gets a different-model
reviewer: with Astra out, plan review fails closed and the agent runs the declared
adversarial Opus review by hand.

The review and authoring lanes remain separate profile chains
(`review-opus`/`review-astra` against `planning-opus`/`planning-astra`) so that
adding a seat to one cannot reach the other. That separation, not a refusal, is what keeps a
review-side substitute from silently changing who authors a plan;
`tests/routing/reasoning-contract-test.sh` asserts an authoring receipt is
unchanged by edits to the review lane, and that Opus is still preferred for
authoring (Astra only when Opus is unreachable).

**Scope correction.** The earlier wording — *scope a capacity snapshot
to reviews of the bound producer from another lab; reviews of Claude-authored work
keep the default independent route* — excluded the exact failure it existed to
remedy. Routing-table v2 put the `strategized` and `planned` phases on Fable, so
most plans are Claude-authored; "keep the default independent route" sent those
reviews back to Astra, the seat that was down, and `plan-review` resolved with an
empty `fallback_chain`. The rule is corrected to read: **a capacity substitute is
scoped by the seat that failed, not by the producer's lab.** Cross-lab review
remains preferred and is still ordered first; same-lab review by a distinct
frontier model is the declared degradation when no cross-lab seat is reachable.
The preference is a preference, not a gate — a stalled review gate is the worse
outcome, and the receipt records which seats were excluded and why.

**Both directions walk at runtime.** The chains were symmetric, but only a Codex limit classified as `quota_exhausted`. The Claude CLI
reports a subscription limit as `error: "rate_limit"` — the same code as a
transient 429 — with the limit named in the text ("You've hit your weekly
limit · resets …"), so a Fable seat out of quota landed as `terminal_error` and
dispatch suppressed its fallback: an Opus-authored plan review blocked instead of
reaching Astra. `scripts/provider-errors.py` now classifies that text on a Claude
error event as `quota_exhausted`; a `rate_limit` without it stays terminal.
`tests/routing/plan-review-capacity-test.sh` drives the real dispatch walk in both
directions, and the case where every non-producer seat is out still blocks.

**Opus 5.5 replaces Fable 5.1.** the owner ruled on 2026-09-25 that Opus 5.5
outperforms Fable 5.1 and takes every Fable and Opus 5 seat. Fable is removed from
routing entirely. `plan-review` now has two frontier seats, Opus 5.5 then Astra,
so each reviews the other's plans. An Opus-authored plan with Astra out therefore
has no distinct routed reviewer, and routing fails closed rather than admitting a
same-model review. The agent then applies mk's adversarial orthogonal same-model
Opus review by hand and declares it as such in the receipt and evidence; a routable
seat for that review is still to be added. The same-lab degradation still
applies where a distinct same-lab seat exists. Two plan-review paths qualify: a
Sol-authored plan whose Opus reviewer fails on capacity (the walk reaches Astra,
another OpenAI model), and, since plan-review was put in
`cross_lab_first`, a Sonnet-authored plan whose Astra reviewer fails on capacity
(the walk reaches Opus, another Anthropic model). Both are provisional capacity
substitutes and the same-lab one is declared as such.
A pooled Codex lane whose own retries ran out (`exceeded retry limit, last
status: 429`) now classifies as `rate_limited` rather than `terminal_error`. An
exhausted-retries 429 is capacity, not a reason to keep hammering the same
model: it gets the identical single account-pool retry `quota_exhausted` gets,
then walks to the profile's declared fallback (owner ruling 2026-09-25;
`tests/routing/role-dispatch-test.sh`).

A Claude review also has to show which model answered. Claude Code can answer
with another model and still exit 0. So for `cross-lab-review`, `plan-review` and
`validation`, dispatch turns off both of its automatic model switches (for a
flagged request and for an unavailable model), empties the list of fallback
models and sets the selected effort. It passes these with `--settings`, because
the reviewed repository's own settings outrank the shell. A flagged review then
stops and dispatch starts no fallback for it. Dispatch names
`content_filter_refused` on stderr, and in the verdict file if the run has one,
even when the review also spent its token budget. These reviews may not start
helper agents or skills.

Only managed settings outrank `--settings`. If a managed settings file on the
machine sets one of these differently or cannot be read, the review does not
start. Hidden files in `managed-settings.d` do not count, because Claude Code
skips them. Dispatch does not see managed settings from a server or a device
profile, or an effort cap in any settings file. The check below covers those: it
refuses a review that another model or effort answered.

Dispatch also chooses the session id and reads that session's record afterwards.
Every answer in it must carry the selected model and effort. The result, if saved,
must be the text of the last answer. If anything is missing, mixed or different,
or the selection states no effort, the run receipt has no `verdict_class`. A run
that exited 0 then exits nonzero as `reviewer_identity_unproven`, its verdict is
an error, and dispatch starts no fallback for it. A run that had already failed
keeps its own failure class and the fallback rules for that class. Do not count
an unproven review and do not relaunch it to get around the check.

The check covers the reviews that dispatch runs itself. A review sent with
`--via bb` runs in BB, which reports neither the answering model nor its effort,
so it is refused as unproven. One sent with `--via zaka` is not checked.

The session record is a local file that Claude Code writes. The check catches a
switched model or effort that the record shows. It does not detect a wrong or
altered record, and it refuses an honest run whose record leaves out an effort.
It covers role-based Claude launches. Codex launches record the observed model
and effort but are not refused on them, Kimi launches record neither, and a
`--tier` launch without a review role is not checked.

Reviewer separation is not part of that degradation. It is enforced structurally,
below the policy layer: a candidate whose canonical identity matches the producer
is removed with reason `producer_model_conflict`, primary and fallbacks alike, and
no policy edit can express "the author reviews itself". A capacity fallback must
therefore always resolve to a model distinct from the bound producer. Graceful
degradation never becomes collapsed independence. `review-opus` carries no
fallbacks of its own, so Opus cannot review Opus.

Selecting a substitute takes **two gates, not one**: `reasoning.frontier_models`
supplies eligibility and `dispatch.roles.<role>` plus the tier's ordered
`fallbacks` supply selection. Setting only the second returns
`role "plan-review": no eligible model satisfies reasoning contract`.

### Code review goes to another lab first

Mk ruling 2026-09-24. A static chain
cannot prefer "the other lab" for every producer, so `dispatch.cross_lab_first`
names the review roles (`validation`, `cross-lab-review`) where the resolver,
after removing the producer, stably moves seats from a frontier lab other than
the producer's ahead of same-lab seats. Frontier labs are those of
`reasoning.frontier_models`; Kimi keeps its policy position. The receipt records
any change as `cross_lab_reorder: {from, to}` over the seats that survive the
reasoning contract. For `validation`, Claude-produced code therefore reaches Sol
first. When the Codex lane is out, observed as a capacity failure, the same-lab
substitute is Opus 5.5, or Sonnet 5.5 when Opus produced the work. Do not wait for
the Codex reset; Fable is retired. Codex-produced work keeps the policy
order, with Opus first. `cross-lab-review` keeps its Claude first-pass seat, now
`crosslab-opus` (it was `crosslab-fable`); for a Claude producer it resolves Sol
first, then the Astra seat `crosslab-astra` (GPT-6 Astra at xhigh, Codex >= 0.153.1)
when Sol is unavailable, and never the producer's own model. The chain is
`crosslab-sol -> crosslab-astra -> crosslab-opus` (mk-xlio); an Astra-produced
review drops `crosslab-astra` by `producer_model_conflict`. Requires Intercore `ic` at or
after commit 2caa435; an older `ic` ignores `cross_lab_first` and keeps the
policy order.

### Refusals, failed logins and denied accounts stop the work

A provider safety refusal, an expired login or denied account access stops the
dispatch and reports the reason. No other model gets the prompt, on role, tier
and `--to auto` launches alike. When one of these arrives with an error that
would normally try the next model, the stop wins, with these exceptions:

- When Codex's event stream reports a usage or rate limit, that limit wins over
  a 401 in Codex's error output.
- When Claude's event stream reports both a usage limit and a login error, the
  limit wins, whichever came first.
- Claude's error output is checked only on its last nonempty line. A login error
  followed by another error line is not recognized.
- Refusals, login errors and account denials are recognized by known wording or
  error codes. Any other wording stops as a general error when it arrives alone,
  but beside a usage limit, rate limit or missing model it goes unseen and the
  next model runs.

### Capacity-substitute reviews are provisional, never blocking

A `plan-review`, `validation` or
`cross-lab-review` candidate counts as a capacity substitute when an *earlier*
candidate in the same walk was skipped or failed for an OPERATIONAL reason —
either actually attempted and failed with a real capacity class
(`quota_exhausted`, `rate_limited`, `model_unavailable`), or skipped pre-run/post-run for
`insufficient_codex_version`, `unsupported_adapter` or
`usage_reporting_unavailable` — and this candidate's lab matches the
producer's; all of these set `capacity_failure_class` in
`_dispatch_role_profile`. An operational skip is not a policy
decision that the other lab shouldn't review, so per canon it must still mark
the substitute the same as an actually-attempted capacity failure does — an
earlier version of this walk let `insufficient_codex_version` and
`usage_reporting_unavailable` skips through *without* setting
`capacity_failure_class`, so a plan-review that only ever hit those skips
before landing same-lab was wrongly reported as an ordinary, fully
independent review. The ONLY thing that must *not* mark a substitute by
itself is a pre-walk `ic` `fallback_reason` such as `producer_model_conflict`
(seeded before any candidate in this loop has run, e.g. from
`cross_lab_first` reordering) — that is a POLICY exclusion baked into the
resolved route before the loop ever sees a candidate, never a skip/failure
the loop itself observed, and it leaves `capacity_failure_class` unset.
`_dispatch_model_lab` in `scripts/dispatch.sh` ports
intercore's `modelLab` (`internal/routing/identity.go:138-148`) from the model
identity prefix (`gpt-` → openai, `claude-` → anthropic, `kimi` → moonshot;
anything else never counts as same-lab). When it fires, the reviewer prompt
gets a fixed paragraph naming the review as a same-lab capacity substitute and
asking the output to end with a `## Re-check by the other lab` section: claims
confirmed without running anything, and judgments the reviewer is unsure of,
one per line, or the single line `None.` if there is nothing to flag. The
receipt (`_role_audit_context`) always carries `capacity_substitute` (`null`
when the review was not a substitute, otherwise `{failure_class, producer_lab,
reviewer_lab}` with the triggering capacity class), `recheck_items` (an int, or
`null` when not a substitute) and `recheck_source` (`"listed"`, `"none"` or
`"missing"`, or `null` when not a substitute). The verdict itself is never
withheld for this. After a successful substituted review, dispatch parses that
section from `OUTPUT`: a heading with `- ` items writes `recheck_source:
"listed"`; an explicit `None.` body writes `recheck_source: "none"` and files
nothing; a missing heading *or* a present heading with no items under it both
write `recheck_source: "missing"`, fabricating the single item "reviewer did
not list re-check items; re-check the whole review" — a present-but-empty
section is not read as `None.`, only an explicit `None.` is. `"listed"` and
`"missing"` both write `${OUTPUT}.recheck.md` and file one `bd create` (label
`capacity-recheck`, `--deps discovered-from:$CLAVAIN_BEAD_ID` when set) so the
other lab re-verifies (while the workspace tracker is on Beads; see `bb-integration.md`). `CLAVAIN_RECHECK_BEADS=0` disables filing the bead but
still writes the sidecar; a `bd` failure prints to stderr and never fails the
dispatch. `tests/routing/plan-review-capacity-test.sh` drives all these
outcomes plus the different-lab case where no paragraph or bead is expected,
the producer-conflict-only case where no capacity failure occurred, and the
tracker-resolution cases below.

Bead filing never lets `bd` resolve its own tracker (`bd -C
$WORKDIR` from a worktree with no local `.beads` walked up past the repo root
into an unrelated ancestor tracker and filed real beads there). If
`CLAVAIN_RECHECK_BEADS_DIR` is set, dispatch runs `bd -C` there — but only
when that directory itself contains `.beads` (the canonical host points it at its hub checkout);
an override pointed anywhere else is refused with the same warning as no
tracker resolving at all, rather than trusted to let `bd` walk up from there.
Otherwise dispatch resolves `WORKDIR` to its repo's own top level (mirroring
`scripts/next-goal-candidates.sh`'s `tracker_home()`): a non-worktree
`WORKDIR` (including a subdirectory of a checkout) resolves via `git
rev-parse --show-toplevel`; a linked worktree resolves to its main checkout
via `git rev-parse --git-common-dir`, but only when that common-dir is
literally named `.git` — a bare repository's shared worktrees have a
common-dir that *is* the bare repo itself, one level above every checkout, so
that case is refused rather than treated as a checkout. Either way, dispatch
files there only if `.beads` actually exists at that resolved directory — it
never falls through to letting `bd` search further on its own. Resolution
requires `WORKDIR` to actually be inside a git checkout: a plain non-git
directory with its own `.beads` no longer files there (it did before this
fix, since the old code ran `bd -C $WORKDIR` directly with no git dependence
at all) — real dispatch `WORKDIR`s are always git checkouts, so this is not
expected to matter in practice, but it is a real behavior change from before
When no tracker resolves, dispatch files nothing, still writes the sidecar, and
prints a loud stderr warning naming the sidecar and
`CLAVAIN_RECHECK_BEADS_DIR`. The receipt carries
`recheck_bead` (the filed bead's id, or `null` when nothing was filed).

### When Fable reaches a usage limit

Opus 5.6 (`claude-opus-5-6`) at high takes over the same work (bead mk-6b3r5).
It has two routes, and no other seat selects it.

- **One-shot authoring is automatic.** `one-shot-author` is the only default role
  that runs Fable. When the Claude CLI reports a Fable usage limit, the ordinary
  `scripts/dispatch.sh --role one-shot-author` launch records the failed Fable
  attempt and retries on `one-shot-opus`, with no flag, profile or saved receipt.
  A run with `CLAVAIN_REQUIRE_USAGE=1` or `--submit-held` never retries on another
  seat. A measured run ends as an accounting error, because the CLI's limit
  message carries no model or tokens; the limit text is in its raw event stream.
- **A plan review that was running on Fable outside this policy is opt-in.** No
  default review seat runs Fable, so there is nothing to fall back from. After
  the limit, run the review with `--role plan-review --policy-profile fable-limit`,
  the plan author's `--producer-identity`, and a decision context containing
  `"scope": "fable-limit"`. Without that scope the profile is refused.

A timeout, a passing 429, an overloaded server or a bare nonzero exit stops and is
reported, and so do the three failures that never walk (above). Dispatch's other
availability failures, such as a missing model, still move on to the next declared
seat; the receipt records them under their own failure class.

Three facts decide whether a review is independent, and none stands in for
another:

- **Requested identity** is the model dispatch asked for. Reviewer selection uses
  it with the `--producer-identity` the caller gives: another lab goes first for
  Claude-authored work, and the producer's own model is never selected. An
  Opus 5.5 review of Opus 5.6 work is a provisional same-lab substitute.
- **Observed identity** is the model and effort that answered. A Claude review
  counts only when its session shows the selected ones (above).
- **Producer identity** is what the caller states. Dispatch cannot check it, so
  take it from the receipt of the model that answered, not the one requested. On
  other Claude runs, authoring included, the receipt records the answering model
  when the session shows it, but nothing is refused.

### Execution headroom forecasts

Before role resolution, dispatch may read `bb pool status --json` for
`routine-execution`, `deep-execution`, `scout`, and `coordination`. A forecast excludes a
candidate only when every enabled account for its provider/family is below the
floor: less than 10% weekly headroom, or five-hour utilization at or above the
pool's `switchThreshold` (0.98 when absent). Provider and family limits both
apply. Missing telemetry is unknown; an unreachable pool leaves routing intact.

The snapshot is saved as `.clavain/capacity/<date>-<unique>-headroom.json` in
the task checkout. `capacity-fallback.sh --forecast --seat ...` derives a context
whose rationale says `forecast from bb pool headroom`. It preserves existing
availability exclusions and re-resolves through Intercore. No model assignments
change. Receipts label these exclusions `headroom_exclusion`, separately from
observed `model_unavailable` failures.
If every eligible seat is below the floor, resolution fails before a model starts;
the evidence and derived context remain available for inspection.

### Receipt attribution fields

Governed dispatch receipt context keeps the backward-compatible `profile_ref`
as the primary route profile and adds `primary_profile_ref` with the same value.
Per-change attribution must key on `executed_profile_ref`, which identifies the
candidate that actually ran after any fallback; it falls back to
`resolved_profile.profile_ref` when the explicit resolved reference is absent.

`dispatch.sh --bead <id>` attributes the receipt to a bead. The first non-empty,
valid ID wins in this order: the flag, `CLAVAIN_BEAD_ID`, then the first trimmed
line of `/tmp/interstat-bead-${DISPATCH_SESSION_ID}`. Tests may override that
directory with `CLAVAIN_INTERSTAT_BEAD_DIR`. IDs accept only letters, digits,
underscore, period, colon, and hyphen; invalid candidates are ignored. The
receipt records `bead_source` as `flag`, `env`, `interstat-session`, or `none`.

### Per-run dispatch receipt

Each governed dispatch (a `--role` run past resolution) appends one JSON object
to a single JSONL file, `${CLAVAIN_DISPATCH_RECEIPT_FILE:-${XDG_STATE_HOME:-$HOME/.local/state}/clavain/dispatch-receipts.jsonl}`,
when the run ends. `schema_version` is 1. Fields: `role`, `backend`, `model`,
`effort`, `producer_identity`, `bead_id`, `decision_context_sha256` (the hash of
the `CLAVAIN_DECISION_CONTEXT` file, never its content), `thread_id`,
`session_id`, `dispatch_id`, `attempt_id`, `started_at` and `ended_at` (UTC),
`exit_code`, `outcome` (`completed` or `failed`), and `tokens_in`/`tokens_out`
when the backend reported them. The
[attribution schema](../../schemas/dispatch-receipt-attribution.v1.schema.json)
defines three top-level fields on new receipts. Historical receipts may omit them.

- `project` is the BB project name used by reporting when a standard BB
  environment matches the dispatch checkout. Personal workspaces, missing or
  unverifiable BB context, and a review target that conflicts with the
  checkout's GitHub origin leave it `null`.
- `repository` is the validated review target or the dispatch checkout's
  GitHub `origin` as `owner/repo`. Missing or ambiguous origins leave it
  `null`. Credentials and remote URLs are excluded.
- `pr_number` is a positive JSON integer scoped to `repository`. A validated
  review target supplies it directly. Otherwise BB must report an open or
  draft PR for the matching non-default branch and repository. Unresolved
  values are `null`.

The receipt holds
identifiers and counts only: no prompt text, secrets or file contents. Writing
is best-effort and isolated, so a write failure never changes the dispatch exit
status or verdict. Both writers lock a sibling `.lock` file. When the
`flock` executable is missing, ordinary runs use Python 3 and
`fcntl.flock`. Experiment and held runs still require the executable.
Without a working lock, the writer refuses to append.

Both writers check the last byte under lock and attempt to undo a failed
write before unlocking. If a receipt stops midway through a line, further
appends stop. Pause writers, save a private copy, validate each complete
JSON line and restore only the verified records before restarting writers.
Leave missing evidence unknown. An incomplete line cannot establish an outcome.

The record is built after the exit status is final, and SIGINT and SIGTERM are
ignored only for the short lock and append, so `exit_code` and `outcome` always
match the process exit status. The directory and files are created owner-only
(0700 and 0600). A run killed by SIGINT or SIGTERM is receipted once with
`exit_code` 130 or 143 and outcome `failed`. Runs dispatched with `--via zaka` write no receipt: they hand off to a
steerable session and exit before the run has an outcome, so a receipt there
would claim a completion that has not happened. Tokens by role over a period is a `jq` group-by on this file,
for example `jq -s 'group_by(.role)[] | {role: .[0].role, in: (map(.tokens_in // 0) | add)}'`.

Terminal receipts also expose `result.findings`. A model-authored verdict count
has precedence; otherwise the parser counts top-level severity-tagged headings
in the output body. A clean body produces observed zeroes. Ambiguous, missing,
or unreadable output produces `source: "unknown"` with null counts, never
fabricated zeroes. Pending receipts, Zaka dispatches, and results without a
readable non-empty output body record `result.findings: null`.

For routine and deep execution, dispatch stably orders known cross-provider
candidates from the eligible chain by remaining headroom. It compares the first
known candidate per provider and preserves policy order within each provider.
Headroom is the minimum remaining fraction across its known provider/family
windows. Unknown candidates retain their positions, and ties retain policy order. Scout may exclude exhausted
seats but does not reorder them. The receipt retains Intercore's `profile_ref`
and records `headroom_reorder: {from, to, snapshot_at}` alongside the actual
`resolved_profile`. `CLAVAIN_POOL_HEADROOM=0` disables forecasts.

**Execution roles only:** `planning`, `plan-review`, `validation`, `escalation`,
and `cross-lab-review` receive no headroom input, even when Opus is below the
forecast floor. Those roles retain the observed-failure procedure below,
frontier eligibility and independent reviewer requirements.

### Portable execution scores

Use a local file to compare capacity across backends without running BB. This
is optional. The normal broker probe and its exclusions are unchanged when
`CLAVAIN_CAPACITY_FILE` is unset or empty. A file supplies ordering hints only. It
cannot add or exclude candidates, reserve capacity, choose an account, or
satisfy an approval. The provider still decides whether it can admit work.

An operator or local runner writes one JSON object with `version: 1` and an
`offers` array. Here is a short example with synthetic scores. Replace the
backend names with the public backend identifiers in your own resolved route.
Run from the Clavain root, with a decision context and policy already selected.

```bash
tmp=$(mktemp -d)
python3 - <<'PY' > "$tmp/capacity.json"
import json, time
now = int(time.time() * 1000)
print(json.dumps({"version": 1, "offers": [
    {"backend": "codex", "observed_at": now, "score": 0.2},
    {"backend": "claude", "observed_at": now, "score": 0.8}
]}))
PY
ic --json route dispatch --policy="$CLAVAIN_ROUTING_POLICY" \
  --role=routine-execution --context-file="$CLAVAIN_DECISION_CONTEXT" |
  bash scripts/pool-headroom.sh --capacity-file "$tmp/capacity.json" --preview
```

The preview reads the route's `requested_role`. It returns zero-based indices
in the original chain, starting with the primary at 0. For example, `[1,0]`
puts the first fallback first. It launches no model. Protected roles return
`not-applicable` without reading the file. Scout preserves policy order.

- Use UTC Unix milliseconds for `observed_at` and optional `reset_at`.
  A score ranges from 0 to 1, with higher scores indicating more capacity.
  Use `null` for unknown. Only an unknown score can have a null observation time.
- Use public names for `backend` and optional `family`. Names start with a
  lowercase ASCII letter and contain up to 48 lowercase letters, digits,
  hyphens or underscores. Use one offer per backend and family pair.
  A matching family score takes precedence over its backend default.
  Keep account names, personal data and credentials out of this file. Dispatch
  can retain the observations in its routing evidence.
- Write a regular file of at most 64 KiB and 128 offers. Replace it atomically.
  The reader rejects symbolic links to the file.
  Unknown fields, duplicate keys, duplicate offers and invalid types invalidate
  the document. An unavailable or invalid selected file leaves policy order
  unchanged and never triggers a replacement BB probe.
- Observations older than 30 minutes, from the future or at or past reset
  are unranked. Refresh measurements after reset. The clock never grants quota.

Where BB is available, `bash scripts/pool-headroom.sh --export-capacity`
requests one live status report. Export keeps the raw response in memory.
It neither reads nor updates the dispatch cache. A failed request exits
nonzero without an export. Add `--stdin` to convert a status response
offline. Keep that input private. Publish only a successful export to the
selected local file.

The export omits account identifiers. It checks each account before
ranking it for a backend or family. A rejected window, an expired reset
or an unreliable observation time makes that account unusable for the
affected score. After a hold, all contributing observations must be at
or after its end. The passage of time alone cannot restore a score.
Each supplied limit window or family reading needs its own observation
time. The account timestamp alone cannot refresh an older family reading.
If no account meets the broker floor, the score is `null`.
An explicit null family score prevents fallback to the backend score.
Export cannot carry over broker exclusions. Continue using the default
probe where those exclusions are needed.

To opt in, set `CLAVAIN_CAPACITY_FILE` to an absolute path in the environment
of a single dispatch. Relative paths resolve from the dispatch working
directory. Unset the variable to restore the default source.
`CLAVAIN_POOL_HEADROOM=0` still disables the dispatch probe completely.

### Recording an observed capacity failure

Do not edit the packaged policy for an outage, and do not infer a capacity failure
from a prior report. Probe the seat, keep the actual error, and record what was
observed:

1. Write the evidence to `.clavain/capacity/<date>-<seat>-<failure>.md`: the probe
   command and its verbatim output, the time of the probe, and the reset time if
   the provider gave one. Usage after a quota error is **unknown**, never zero, and
   a failed attempt is retained rather than rewritten.
2. Add `available_models` to the decision context with the models actually
   observed available. The field is authoritative when present: omission of the
   field means unprobed, an empty array means none, and any model absent from a
   present array is excluded. Unavailable seats then leave the chain with reason
   `model_unavailable` and the resolver walks to the next declared candidate.
3. Re-resolve and keep the receipt. The exclusions, the selected profile and the
   policy hash are the audit trail; no snapshot is needed for any chain that
   already reaches a distinct eligible seat.

```bash
scripts/capacity-fallback.sh --seat gpt-6.3-astra \
  --context .clavain/decisions/<plan>.json \
  --evidence .clavain/capacity/<date>-astra-usage-limit.md \
  --role plan-review --producer-identity claude-opus-5-5
```

The helper merges `available_models` into a copy of the decision context, refuses
to proceed without capacity evidence, re-resolves each named role, and fails when
a resolution would land on the producer. It changes no policy file.

A frozen policy snapshot remains the last resort, for the case where even the
widened chain reaches nothing eligible. Build it as the packaged default plus the
smallest possible addition, so the entire scope of the exception is visible in one
`diff`; bind its SHA256, the producer identity and the capacity evidence before
starting; and preserve the packaged default unmodified.

A started dispatch with incomplete accounting still stops its dependent work;
the fallback is a separately authorized attempt with its own receipt.

## Spawning bb threads

Resolve each bb worker lane through the policy before spawning. Set
`coordinator_id` to your coordinatorId and `project_slug` to your logical project
slug. Guard the spawn on the read: a failed resolver prints no tuple.

```bash
if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role lane --lineage "$coordinator_id" --project "$project_slug"); then
  bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" …
else
  echo "Lane routing failed; no thread spawned" >&2
fi
```

Never type a model id on a spawn line. Frontier lanes use `--role frontier-planning`, or
`plan-review` / `validation` with `--producer-identity` taken from the producer's
receipt. On a non-zero resolver exit, do not spawn; report it. Exit codes are
0 for success, 2 for usage errors, and 3 for resolution or receipt failures.

For a new coordinator thread, the spawner resolves its seat and passes it in
the spawn prompt:

```bash
(
  seat="$(mktemp)"
  trap 'rm -f "$seat"' EXIT
  if read -r P M E < <("${CLAVAIN_SELECTED_ROOT:?}/scripts/route-spawn.sh" --role coordinator-seat --project "$project_slug" --seat-out "$seat"); then
    bb thread spawn --provider "$P" --model "$M" --reasoning-level "$E" --prompt "…Seat: $(cat "$seat")"
  else
    echo "Coordinator routing failed; no thread spawned" >&2
  fi
)
```

Until Quilan carry-forward ships, a pinned coordinator's self-handoff passes
its own seat. Set `seat_json` to the JSON after "Seat: " in your own spawn or
handoff prompt; its `.provider`, `.model` and `.reasoning_level` become the
handoff tuple, and each must be a nonempty string. Each handoff passes the
Seat block on, so every generation has it. A coordinator spawned before
`--seat-out` has no Seat block: report it and do not guess.

```bash
if P="$(jq -er '.provider | strings | select(length > 0)' <<<"$seat_json")" && M="$(jq -er '.model | strings | select(length > 0)' <<<"$seat_json")" && E="$(jq -er '.reasoning_level | strings | select(length > 0)' <<<"$seat_json")"; then
  bb handoff --self --to "$P" --model "$M" --effort "$E" --instructions "Seat: $seat_json" …
else
  echo "No Seat block; not handing off" >&2
fi
```

Relay work uses `"${CLAVAIN_SELECTED_ROOT:?}/scripts/dispatch.sh" --role coordination`.

Each successful call writes an atomic JSON receipt under
`${ROUTE_SPAWN_RECEIPT_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/clavain/route-spawn}/`.
Relative `XDG_STATE_HOME` values are ignored in favor of `$HOME/.local/state`.
It records the requested role, project, profile source, lineage, arm, pool
availability, spawn tuple, policy hash and full `ic` route. A failed receipt
write prevents the tuple from reaching stdout. `--seat-out FILE` also writes,
atomically before the tuple is printed, a JSON seat: `provider`, `model`,
`reasoning_level`, `role`, `profile_ref`, `policy_profile` (null when none),
`policy_hash` and the absolute `receipt` path. A failed print exits 3 with the
seat already written.

Only role `lane` consults the rollout arm. Until Phase 2b of the rollout, the lookup
is a stub returning `control`, so landing this guidance keeps every lineage on
the status quo. Coordinator-seat and governed roles ignore `--lineage` for routing
and record a null arm.

Known slugs come from `reasoning.projects`. Project profiles come from
`reasoning.project_profiles`; dedicated bb project
ids resolve through `reasoning.project_aliases` before slug lookup. A project
profile applies only to roles in its `roles` map. `--project` is mandatory for
coordinator-seat and must resolve to a known slug. Shared projects `proj_personal`
and `proj_bnq4zi2wiv` ("projects/Sylveste") deliberately have no alias: pass the
logical slug. `project_profiles` is currently empty: mk ruled 2026-09-27
 that every coordinator seat resolves the fleet default,
coordinator-seat-sonnet, reversing the nine-project Opus coordinator-seat
table that an earlier ruling had established. All fifteen known slugs
keep fleet routing unless a future project profile overrides a role again.
Unknown projects on other roles warn and resolve with `project: null`.

Select the profile before changing context scope. A project profile requires
`project:<slug>` scope and rejects a conflicting caller scope. An explicit
`CLAVAIN_POLICY_PROFILE` (nonempty and not `default`) requires campaign-scoped
context and takes precedence for
other roles, but combining it with an applicable project coordinator-seat profile
exits 3. `CLAVAIN_DECISION_CONTEXT` is inherited unless `--context-file` overrides
it. Caller context files are never modified.

Only `lane`, `coordinator-seat` and `main-session` probe the pool. Governed roles
keep capacity handling in dispatch and retain the caller's available models.
Pool status restricts available models without removing caller exclusions;
unavailable, non-accepting or timed-out status probes and child hosts record
`fallbacks_evaluated: false`. Providers with pool routing disabled count as up.
A family counts as exhausted by bb's own rule (the pool `switchThreshold`,
default 0.98) only when every up Claude account has an active family window.
With Claude exhausted, spawn roles fall back to gpt-6.3-astra medium. route-spawn
refuses gpt-5.6-sol for every role, by any alias or case (mk 2026-09-27);
GPT-6.1 Sol is allowed (legacy GPT-6 Sol still is). With no eligible seat, exit 3: do not spawn.
The probe timeout is `ROUTE_SPAWN_POOL_TIMEOUT` seconds (default 20); the resolver
timeout is `ROUTE_SPAWN_IC_TIMEOUT` seconds (default 30, exit 3 on timeout).
Both must be finite and positive (otherwise exit 2); timeouts kill the whole
process group and close the child's pipes, so a descendant that left the group
cannot hold route-spawn or the caller's stderr. The pool status and config calls share one timeout budget.
A stderr `fallback from` line names the head and chosen capacity seat;
producer exclusions state their reason instead.

## Handoff and escalation

Keep frontier involvement while investigation or experiments change the plan.
Execution can hand off once `handoff` supplies nonempty `decisions`, `constraints`,
`verification`, and `escalation`, and `investigation_active` is false. Verification
must retain playtests, experiments, user evidence, or production canaries where
applicable; structural tests alone do not satisfy empirical acceptance.

`ic dispatch spawn --role=...` accepts the same policy/context/profile/producer
flags. Governed dispatch requires the packaged wrapper, records the contract
before execution, and preserves it in scheduled jobs and retry receipts. Legacy
model-only APIs remain available and are not classified as governed dispatch.

`ic dispatch retry --escalate --policy=... --failure-mode=...` counts capability,
verdict, and criteria failures as strikes. Two strikes request the policy's
escalation role; `premise-failure` requests it immediately. Authentication,
rate limits, permission, infrastructure, timeout, generic error, and unknown
failures remain operational and consume no capability strikes. The caller must
classify the failure; an exit code alone cannot establish capability failure.
Retries retain backend and effort in the decision receipt. Review escalation
requires a newly resolved independent review contract. Policy drift requires
reclassification. Retry commands create records, not running processes.

## Host delivery and evidence

`config/agent-instructions.md` is shared; `config/host-adapters.json` and the
small Codex adapter supply host details. The historical managed marker is retained
so upgrades replace the existing block once. Narrow sync follows instruction
symlinks, preserves unrelated bytes and modes, refuses malformed markers and
concurrent edits, and exposes package/contract/policy drift:

```bash
python3 scripts/sync-agent-instructions.py --source /selected/Clavain \
  --host codex --file /selected/profile/AGENTS.md --dry-run
python3 scripts/sync-agent-instructions.py --source /selected/Clavain \
  --host codex --file /selected/profile/AGENTS.md
python3 scripts/sync-agent-instructions.py --source /selected/Clavain \
  --host codex --file /selected/profile/AGENTS.md --check
```

Use the declared native surface: Claude `CLAUDE.md` plus session-start, Codex and
Kimi `AGENTS.md`, Gemini `GEMINI.md`, OpenCode `AGENTS.md`, Cursor an always-applied
`.mdc` rule, VS Code `.github/copilot-instructions.md` or a user
`prompts/*.instructions.md` file with `applyTo: "**"`. Select each profile's file
explicitly. Dotfiles consume the rendered block, never own a fork of the policy.
For Cursor, retain the native `alwaysApply: true` frontmatter outside the block.
The check reports potential unmanaged model overrides without copying local text.

For instruction files shared between machines through dotfiles, add
`--portable-policy` to sync and check. This keeps machine paths out of shared
content and selects `CLAVAIN_ROUTING_POLICY` when set, otherwise the installation
linked by `~/.agents/skills/clavain`. Each machine must have that managed link and
an Intercore version that resolves symlinks before parent-directory traversal.
Missing selections fail closed. The receipt identifies this selection mode;
rerender after installation changes to refresh the recorded policy hash. Keep
the default explicit selection for standalone installations without a managed link.

### Stale instruction block at session start

Session start compares the host instruction file with the selected installation's
rendered block and, when a managed block exists but differs, says what drifted
(`version`, `policy-hash`, `no-receipt` or `block-content`) and prints the narrow
remedy. Detection is read-only; a stale block is never duplicated or rewritten by
startup. Check explicitly, and as a rig-health probe, with:

```bash
python3 scripts/startup.py contract-check --host claude --instruction-file ~/.claude/CLAUDE.md
```

It reads the file as raw bytes (non-UTF-8 text elsewhere in the file cannot change
the verdict), prints a JSON report and exits 0 (current: exactly one managed block,
equal to the selected block), 1 (stale), 2 (no managed block; startup injects it
per session), 3 (duplicate: a marker appears more than once), 4 (malformed: a
marker is missing or the markers are reversed) or 5 (unreadable: the file could not
be read or exceeds the read budget; a missing file is "no managed block"). Statuses
3 to 5 are never "current" and are never repaired automatically: sync refuses them
and leaves the file unchanged, so fix the file by hand. `startup.py doctor` embeds
the same report under `instruction_contract` and exits non-zero unless it is current
or absent. To repair a stale block, run the narrow, explicit refresh:

```bash
python3 scripts/startup.py refresh --sync-instruction-block --host claude \
  --instruction-file ~/.claude/CLAUDE.md
```

It runs only `sync-agent-instructions.py` for that file (reusing the receipt's
policy selection), replaces the managed block and nothing else, and then writes
the startup snapshot against the repaired file. A plain `refresh` never edits an
instruction file. No installer, settings or plugin change is involved. For a file
shared through dotfiles, the change reaches the shared copy, so review it as an
instruction-file change.

Hermes: use the selected Hermes virtualenv's Python (with PyYAML) to run:

```bash
python scripts/sync-hermes-adapter.py --source /selected/Clavain \
  --home /selected/hermes-profile --dry-run
python scripts/sync-hermes-adapter.py --source /selected/Clavain \
  --home /selected/hermes-profile
python scripts/sync-hermes-adapter.py --source /selected/Clavain \
  --home /selected/hermes-profile --check
```

This links `adapters/hermes` into that profile and enables only `clavain` using
the native plugin allowlist. It preserves config bytes outside the plugin section,
unrelated plugin settings, symlinks and file modes. Unsupported YAML structures
and unmanaged adapter targets fail explicitly. It runs no migrations or model
calls. The native plugin
uses `pre_llm_call`, `pre_tool_call`, `on_session_start`, and `subagent_stop`;
`clavain_dispatch` carries role/context/producer to the shared wrapper. Native
`delegate_task` is blocked to prevent silent inheritance. Session and child
observation remain in Hermes telemetry. No profile personalities or credentials
are rewritten. The installed Hermes hook API was inspected; hook registration
alone does not prove behavioral enforcement. Older hosts that ignore blocking
directives are unsupported. See the [Hermes plugin hook contract](https://hermes-agent.nousresearch.com/docs/user-guide/features/hooks).

Governed dispatch supplies the shared contract and resolved decision to the child
after context compaction. It verifies the policy hash again before execution and
rejects drift. This is needed for Claude review seats, which intentionally exclude
user settings: that also excludes the global instruction file, as described in
the [Claude Code settings-source contract](https://code.claude.com/docs/en/agent-sdk/claude-code-features).
Resolving a role does not itself establish kernel spawn or budget admission.

The wrapper's `--role` entry point tries the eligible ordered fallbacks when an
adapter reports a recognized availability or unsupported-adapter failure. Kernel spawn
admits one resolved candidate and records its outcome; it does not repeat the
wrapper's availability loop. A caller must resolve another eligible candidate
after an operational failure. Such failures do not consume capability strikes.

Instruction sync reports `instructional`, wrapper calls produce
`dispatch-enforced` receipts, and only a fresh-session probe can establish
behavioral verification. Changing settings does not switch a running parent
model. Report missing tools, unsupported native routing, and absent frontier
access explicitly. Do not claim all hosts verified from a renderer test.

## Calibration and rollout

Use existing `routing_decisions.policy_hash` and `context_json` for decisions,
exclusions, profile, failure class and per-attempt results. The dispatch audit
and existing Interstat/Interspect outcome pipeline retain actual execution,
accepted outcomes, defects, retries and attributable usage. QA must record the
validator model and policy hash from its receipt, never hard-coded constants.
Missing or blank identity/hash makes conformance unknown and acceptance false.
Unknown usage or
unrun empirical acceptance stays unknown. Calibration may change eligible choices
but cannot relax frontier requirements, reviewer independence, quality floors,
or authority gates.

Run routing, retry, adapter synchronization and host integration tests; retain
fresh-session model/effort receipts. Compare identical contexts from nested repos,
outside Git roots, standalone installs and alternate profiles. Upgrade only the
selected instruction block or adapter. Roll back by selecting the previous
version's policy and rerendering its block; preserve receipts and local content.
Build/release/deployment automation remains independently scheduled on zklw.
