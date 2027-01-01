# Changelog

## 0.6.357

### Changed

- The optional check before a small or routine Codex helper now follows one rule: the helper starts only when your plan checker, run at that moment, lists Codex among its choices and doesn't rank Neon High first. Before, a helper could also start when the checker failed, was slow, or left Codex out.
  - If the checker fails, takes over about 8 seconds, gives an answer that the guard sees as broken, or can't be run, the helper is refused. The message names the fault. Each entry under `plans` must name its own plan and give its `state` and `reasons` (none for an open plan), and must fit the advice. Launches without a readable ticket, or marked as harder work, still go ahead.
  - The guard no longer remembers an answer: the last refusal is forgotten, and each launch is checked afresh. It no longer writes `neon-cache`; you can delete that folder.
  - An exception with the code `explicit_pin`, for a model that the owner named, must now give that model, for example `"model": "gpt-6.3-astra"`, and covers no other. Older entries without it stop counting. It also covers a Codex that the checker leaves out, as long as the checker says Codex is open. Every other code needs the checker to offer Codex. No exception helps when Codex is on hold, the checker fails or the pass can't be written to the log.
  - **A computer without a checker now refuses these helpers too.** This affects you only if your launches start with a `Launch:` ticket marked routine or small. Launches without a ticket are not affected. To set a checker, save `{"version": 1, "check_cmd": "/full/path/to/checker"}` as `~/.config/clavain/neon-guard.json`, or set `CLAVAIN_LAUNCH_CHECK_CMD` to its path. If that variable is set, even to nothing, it counts instead of the file. To turn the guard off, start your sessions with `CLAVAIN_NEON_HELPER_GATE=0`. Removing the setting no longer turns it off. The guard no longer writes or reads `neon-guard-used`; you can delete that file.
  - **Known limits:**
    - Some answers that contradict themselves still get through, as in 0.6.355. The guard believes that Codex is open even if the same answer has `hard_floor_now` or `prior_hard_floor` true, `provider_floor_ok` false, or a pace hold. It believes an open Codex entry even if the answer says that no Codex model is configured. It believes the order of the choices even if the explanation gives another order.
    - A valid answer that uses the effort name `auto`, for any plan, is refused as broken. 0.6.355 allowed it.
    - A checker that takes longer than about 8 seconds always means a refusal, even if its answer would have allowed the helper.

## 0.6.356

### Added

- `clavain:open-asks`, a skill that lists what the user still has to do or decide, in the thread where they ask "what is waiting on me?" (PR #398). It is instructions only: no script, hook or service.
  - It covers the current project by default, every project with `all`, or one named project. It reads T3 Code threads through the T3 thread tools, and the Beads tracker through `bd`.
  - It only reads while it makes the list. If the user answers an ask there, it passes the answer to the thread that asked, after checking that the ask hasn't changed.
  - Every list ends with what was read and what wasn't. On a large project it can miss asks.
  - It needs T3 Code's thread tools. To find finished work items that are still open, use `/clavain:bead-sweep`.
- One line in the `using-clavain` router and one in `/clavain:clavain-help` point to it.

## 0.6.355

### Added

- The review launch check can also check who reviews. It does this only when `~/.config/clavain/job-models.json` (or the file named in `CLAVAIN_JOB_MODELS`) exists. A review started through `delegate_task` must then name its provider, an exact model and an effort that the file lists for reviews. It must also have a line `Authors: <plan>[,<plan>]` below the `Review:` line, and the check refuses a reviewer that it recognises as from an author's lab (PR #388).
  - `named="<where the owner named it>"` on the `Authors:` line allows another model or effort. The check still refuses a reviewer from an author's lab when it recognises the lab from the model's name, the file or the provider. A provider that runs several labs' models can hide the lab of a model that the check doesn't know. So whoever approves the review must check the lab of every named exception.
  - Without the file, reviews are checked as before. If the file can't be read, is over 64 KB or isn't valid, reviews are refused and other launches go ahead.
  - To turn this part off, move the file away. The `Review:` line is still required.
  - It covers only reviews started from Claude sessions that run this hook. Codex and Antigravity sessions have no such check, so follow the written rules there.
  - The authors are what the launching agent states. The check can't tell whether they are true.

### Changed

- In T3 Code threads, the managed instructions no longer choose the model for `delegate_task` with `ic`. They use the machine's launch check or job-models file, or else its standing rules. A model that the owner names and any stricter rule come first (PR #388).
- Shorter wording in two skills, `aleph-verify` and `code-review-discipline`: tables of common excuses are now short rules. No rule is meant to change (PR #396).
- `using-clavain`'s skill guide now also says what to do in hosts without a `Skill` tool, such as Codex or Neon: read the selected `SKILL.md` directly. Claude Code still uses its `Skill` tool (PR #396).

## 0.6.354

### Added

- An optional check before a Codex helper starts through `delegate_task`. It acts only on launches whose task text has a readable `Launch:` ticket line that marks the work as small or routine; any other launch goes ahead. It refuses the launch when your plan checker ranks Neon High first, unless an exception in `~/.config/clavain/neon-exceptions.json` applies, or when the checker says to wait because no plan has room. It says what to do instead. It is off until you name a plan checker in `~/.config/clavain/neon-guard.json` or `CLAVAIN_LAUNCH_CHECK_CMD`. Reviews and launches on other plans are left alone, and if the checker fails or is slow, the launch goes ahead (PR #393).
  - `CLAVAIN_NEON_HELPER_GATE=0` turns it off for sessions that have it set. To turn it off everywhere, remove `neon-guard.json` and unset `CLAVAIN_LAUNCH_CHECK_CMD` wherever you set it. Launches that start after that go ahead. Its records stay in `~/.local/state/clavain` (or `$XDG_STATE_HOME/clavain`): `neon-guard-used`, `neon-guard.jsonl` and `neon-cache`. Without a setting they refuse nothing, and older versions don't read them. While they are there, the check logs at each Codex launch that its setting is missing.
  - Neon can have room without ranking first. The launch then goes ahead.
  - After Neon fills up, or after you name another checker, a remembered answer can still refuse a helper for up to 120 seconds.
  - It sees only launches that pass through this hook.
  - If a plan other than Neon ranks first while Codex is below its reserve or on hold, a Codex launch still goes ahead and is logged.
- The burn watch can read several Claude folders and deliver alerts with a command that you choose. A missing or unreadable folder is an error instead of a silent zero (PR #384).

### Changed

- Plans and review requests state what a change adds to every conversation and what wakes a thread (PR #394).
- Review requests ask for one test against the real program when a change touches a path, file name, hook input or message that another program uses (PR #382).
- The install lists and the agent guidance no longer name fifteen companions that are being retired (PR #381). Known gap: the Codex installer's built-in lists, used only without `agent-rig.json` or `jq`, still name them.
- The `land` skill no longer mentions Sonnerie, which is retired. In a T3 Code thread it uses `watch_pull_request` (PR #385).
- Kimi's health check reports an installed plugin whose list of hooks is missing or empty (PR #385).
- The release checklist moves the skills link in one step that either finishes or stops and changes nothing (PR #385). It prints the old target, as a full path, before the move.

### Removed

- The Elench ranking program, which was an optional preview. `dispatch.sh` refuses its options and `--neon-scan-receipt` with exit code 2 before anything starts (PR #380).

## 0.6.353

### Changed

- Clavain no longer looks up code context before each prompt. That step, the context gateway, could hold up a prompt for up to 15 seconds. The dispatcher doesn't run it by default either. Set `CLAVAIN_CONTEXT_GATEWAY_MODE` to `auto` or `required` to switch it on for the dispatcher and for hooks still in your own settings. This doesn't bring back the step before prompts in Claude or in the Kimi plugin, because their hook is gone (PR #378).
  - Codex: if your hooks file runs `context-gateway.sh` from an older source checkout, the step stays on until you update that checkout or remove the line.
  - Kimi: if the installer wrote the hooks into Kimi's own configuration file, they name the checkout they came from. With an older checkout the step stays on until you update it or remove the hook. The health check no longer expects the hook in the plugin. After the update, it reports an installed Kimi plugin that still has it as out of date.
- Start with `/clavain:write-plan` and `/clavain:work` in the workflow guide and the README (PR #377).

## 0.6.352

### Changed

- Stop and report the reason when a provider refuses a prompt on safety grounds, a login has expired or an account is denied access. A role, tier or `--to auto` launch used to hand the same prompt to the next model. Known gap: some runs that report a usage limit and a refusal or denial together still move on (PR #363).
- Count a Claude `cross-lab-review`, `plan-review` or `validation` started through `scripts/dispatch.sh` only if Claude's own session record shows that the selected model and effort answered. Claude Code's automatic model switches are turned off for these reviews, and they can't start helper agents or skills. If a managed settings file overrides this or can't be read, the review doesn't start (PR #365).
- In T3 Code threads, run governed work through `delegate_task` instead of `scripts/dispatch.sh`, which would start on a separate login (PR #369).
- Start newcomers with `/clavain:write-plan` and `/clavain:work` in the README instead of `/clavain:sprint` (PR #375).

### Fixed

- Count one review launch once when a session runs the review-launch guard twice, from the plugin and from its own settings. A live review without a request ID used to use up both of its rounds. Review limits are unchanged. Both copies of the guard must run this version (PR #374).
- Use Pollard's current names in `/clavain:clavain-review`, `/clavain:distill`, `/clavain:work`, `/clavain:clavain-help` and the routing table. `/clavain:clavain-review` now reads the report files that Pollard writes (PR #370).
- Wait for background jobs before removing a worktree in the `land` skill (PR #361).

### Removed

- Remove the `elench baseline` command. It now exits with "invalid choice" (PR #373).

## 0.6.351

### Added

- Let a person register the launches of a review experiment, so the review-launch guard admits them without counting them as review rounds. Run `scripts/review-experiment.py register MANIFEST.json` in your own terminal and type the number of launches. Each registered request ID works once, and only with the exact task text that was registered. The command refuses to run inside an agent session or without a terminal, but it can't stop a process that fakes a terminal or edits the state files. Ordinary reviews are limited as before (PR #368).

## 0.6.350

### Changed

- Use the plugin name `pollard` for the skills, commands and agents that shipped as `interflux`. Saved sprint steps keep the former name and both names are read. The repository, folder, data and `INTERFLUX_*` setting names do not change.

### Removed

- Remove seven commands: `/clavain:fixbuild`, `/clavain:generate-command`, `/clavain:heal-skill`, `/clavain:sprint-dag`, `/clavain:review-doc`, `/clavain:freeze` and `/clavain:unfreeze`. What to do instead:
  - `fixbuild`: use `/clavain:repro-first-debugging`.
  - `generate-command`: write `.claude/commands/<name>.md` by hand, with `name` and `description` in its frontmatter.
  - `heal-skill`: edit the skill's `SKILL.md` and its reference files directly.
  - `sprint-dag`: run `clavain-cli cxdb-history <bead-id>`. It needs CXDB and prints the sprint's history as JSON. It does not draw a graph.
  - `review-doc`: use `/clavain:plan-review` for plans or `pollard:aleph-flux` for other documents. Their workflows differ from the old command.
  - `freeze` and `unfreeze`: nothing in Clavain replaces the edit block. It relied on hookify, which Clavain does not install and recommends disabling. Interlock can reserve files so that other sessions see the claim, but a reservation does not limit your own session's edits.
- To clean up after an old `/clavain:freeze`, first note the frozen paths in `.claude/hookify.freeze-scope.local.md`, then delete that file from the project. If that session also reserved files through Interlock, call `my_reservations` in the same session, find the reservations whose `path_pattern` matches those paths, and pass only their reservation IDs (not the paths) to `release_files`. Interlock also tries to release claims when a session stops; any that remain can last until they expire.

### Added

- Add `scripts/skill-eval-onoff.py`, which runs the same small coding task with and without a skill and scores whether the "done" claim was true. It ships with four `aleph-verify` cases. Live runs need an isolated guest and a `CLAUDE_CODE_OAUTH_TOKEN`; submitted code runs in a sandbox with no network, home or repository.

## 0.6.349

### Added

- Add a `PreToolUse` hook on T3 `delegate_task` that applies the review-round limit. A task launched with `role: "review"` must start with a `Review:` line naming its bead, round and class; the 2nd prototype review and the 3rd live review of a bead are refused unless the line records an approved extra round (PR #348).
- Refuse `delegate_task` launches that name a GPT 6.2 model, or any model marked `status: forbidden` in `config/routing.yaml`. The hook picks no replacement. A launch that names no model is not checked (PR #350).

### Fixed

- Stream Codex prompts of 131,072 bytes or more through stdin in `scripts/dispatch.sh`, so large prompts no longer fail with E2BIG on Linux (PR #352).

## 0.6.348

### Added

- Add an optional external quota router with advisory idle checks for T3, pinned to ratified policy v1.8, with its runtime catalog and rotating audit receipts. It is disabled by default (PR #341, PR #342).
- Add a local skill-router cross-model consensus funnel that runs in shadow mode only and never changes the applied route (PR #337).
- Add `--worker-thread-cmd` and `--worker-dispatch-cmd` hooks to `clavain-cli daemon`. A live daemon run now requires a worker-thread allocator, and Windows refuses live daemon runs (PR #345).

### Changed

- Support bd policies that require a thread ID or an explicit actor on claims: Wayfind, Waymap, sprint creation, claim and dispatch hooks now pass the actor through and report refusals. The daemon claims only with a dedicated worker identity, and no worker allocator ships with this release, so live claiming stays off (PR #344, PR #345).
- Bind Elench native T3 parity to ratified policy v1.8 when that policy file is supplied explicitly. The shipped default pin does not change (PR #340).

### Fixed

- Disambiguate the `aleph-tdd` and `refactor-safely` skill descriptions, sync external skill descriptions, and remove the 220-character prompt truncation in the skill routing eval (PR #336).

## 0.6.347

### Added

- Add opt-in Elench Wave 4 launch binding and #318 R2 hardening (PR #329).
- Add `skills/project-onboard/references/independent-ci-onboarding.md` and `skills/aleph-beads/references/worktree-safety.md`, and add `pipefail`/summary-count and test-environment isolation rules to `aleph-verify` (PR #332).
- Add `< 16 KB` skill budget and compact-manifest integrity test suite (`tests/structural/test_skill_budgets_and_manifests.py`) (PR #333).

### Changed

- Update `commands/tdd.md`, `commands/verify.md`, `commands/repro-first-debugging.md`, and `using-clavain` routing tables to point directly at live `aleph-*` skills (PR #332).
- Trim `delegate-work`, `executing-plans`, and `land` under 10 KB by extracting verbose protocols into `references/` with synced compact manifests (PR #333).
- Allowlist pre-existing `.codex/INSTALL.md` in `.public-hygiene-allow` (PR #331).

## 0.6.346

### Added

- Add 6-class defect and security-boundary test patterns reference (`skills/aleph-tdd/references/defect-and-boundary-patterns.md`) wired from `aleph-tdd` and `code-review-discipline` (PR #324).
- Add fail-closed opt-in fleet dependency and CVE campaign remediation mode (`skills/gardener/references/cve-remediation.md`) to `gardener` (PR #325).
- Expand skill routing evals to 99 cases covering all 17 live external `aleph-*` skills, add 4 behavioral and 12 paired `aleph-*` eval cases, and harden piped-`pytest` and structured-verdict graders (PR #326).
- Add declarative model catalog, capability slots, and semantic contract tests (PR #323).
- Add `spill_head_tail_lines` truncation helper in hooks (PR #328).

## 0.6.345

### Added

- Add 4 canonical Aleph discipline skills (`aleph-verify`, `aleph-tdd`, `aleph-debug`, `aleph-beads`) with compact variants, reference docs, and `tests/structural/test_aleph_discipline_skills.py` (PR #320, PR #321).
- Add public-only interim Funes lesson registry/injector and PR #311 hardening (PR #318).
- Add portable workflow doctor, portable receipts, portable capacity observations, and portable dispatch outcome/reporting suites (PR #278, PR #279, PR #280, PR #281, PR #287).

### Changed

- Check declared work against the start of each dispatch and compare verdicts
  with the prompt's filesystem timestamp. This keeps clock skew from hiding
  new work or a blocking verdict.
- Move all Astra and Sol routing seats to GPT-6.2, retaining efforts and fallback
  order. Update frontier eligibility, experiment bindings, roster identities and
  routing examples. Older roster identities remain available for attribution.
- Live effort-floor resolution requires the GPT-6.2 effort ladder from Intercore
  PR #72; installations without that support may reject floored seats.
- Retire `interject` consumer wiring and harden Track B5 guards (PR #313, PR #317).
- Update `using-clavain`, `gen-catalog.py`, and selector egress skill count for the 22-skill Clavain catalog (PR #320, PR #321).

## 0.6.344

### Migration

- Move review-round authority outside writable receipt storage (PR #290). After
  installing this version, mk must move existing review-round authority material
  before granting sandbox write access to the old state directory: stop decision
  writers and review dispatches that could claim a decision, run
  `python3 scripts/move-review-round-authority.py --reviews-dir <old-reviews-dir> --dry-run`
  to list the files, then re-run without `--dry-run` to move and verify them.
  Extra-round decisions are refused until the move; ordinary reviews continue to
  use the existing ledger, receipts, and summaries.

### Added

- Add Elench S1 offline telemetry and read-only Tier 2 promotion evidence
  (PR #297) plus the calibrating dynamic routing preview CLI and optional
  zero-spend `delegate-work` integration (PR #311).
- Add opt-in shadow Skaffen local-SLM/cascade dispatch adapter (PR #298) and
  confined Neon authoring for code slices (PR #272).
- Add opt-in `comms-polish` skill with frozen offline verification fixtures
  (PR #299).
- Add cryptographically signed route-only recovery recorder with durable replay
  and root-safe git handling (PR #293).
- Add deterministic CLI facades for `clavain-doctor` (`clavain-doctor.sh`,
  PR #307), `quality-gates` and `sprint` fail-closed gates
  (`quality-gates-gate.sh` / `sprint-gate.sh`, PR #310), and `next-goal`
  (`next-goal-gather.sh`, PR #312).
- Enforce proportional PR review (PR #265) and measure observed orchestration
  timing and coverage (PR #264).

### Changed

- Retire 6 legacy skills and align routing/gate documentation with fleet policy
  (Wave 1A, PR #300), consolidate landing and execution/delegation skills into
  `land`, `executing-plans`, and `delegate-work` (Waves 2A/2B, PRs #302 and
  #305), and shrink the top 5 command monoliths by 91.4% while pruning thin
  aliases (Wave 2C and Wave 3 Track 3-Infra, PRs #306, #307, #310, #312).
- Clean deprecated Wave 1 plugin consumer references under `mk-f313` (PR #304).
- Unify Option C verification tiers, review gate, and runner on ratified fleet
  policy v1.3 (PR #296), and consolidate checkpoint reader lookup (PR #261).
- Update `wayfind` guidance for decision cards, `bd` frontier queries, and
  label-inheritance hygiene (PR #271).

### Fixed

- Harden review gate and runner against r5-interop concurrency races (PR #308),
  isolate BB identity at review process launch (PR #291), and archive consumed
  review decisions before publishing replacements (PR #274).
- Enforce tri-state fail-closed sprint vetting and strict gates (PR #295) and
  close calibration-streak completion-window and strict-label validation gaps
  (PR #294).
- Fix `install-codex.sh` `${CLAUDE_PLUGIN_ROOT}` plugin-cache discovery
  (PR #312), silence raw Codex JSONL stdout in non-GNU awk fallbacks (PR #309),
  and harden macOS `/tmp` / `TMPDIR` symlinked roots in `token-leak-scan`
  (PRs #301 and #303).
- Accept audited Intercore scheduler schema 41 (PR #288), isolate Mac kernel
  test fixtures from ancestor databases (PR #289), and raise the
  `structural-and-shell` CI timeout from 25 to 40 minutes (PR #276).

## 0.6.343

### Fixed

- Skip learned-router shadow records during cross-lab review, plan review, and
  validation so Clavain leaves the reviewed checkout clean. Ordinary dispatch
  still records shadow decisions, and review still rejects checkout changes
  (PR #257).

## 0.6.341

### Added

- Compare conventional, upstream, and non-obvious approaches in non-trivial
  brainstorms, with a risk and an inexpensive first test for each (PR #241).

### Fixed

- Recognize Gemini model identities as part of the Google lab during dispatch
  review checks (PR #242).
- Resolve and record project, repository, and pull request attribution at
  dispatch launch and retain it in dispatch receipts (PR #248).

### CI

- Add the independent Plugin Tests recipe and record the two expected
  runtime-evidence canary skips in the fleet guest (PRs #245 and #246).
- Keep the review-policy CLI fixture active across trial expiry (PR #250).

## 0.6.340

### Fixed

- Strict Claude pool accounting accepts authenticated, finished metadata
  requests with a successful HTTP hop, an unknown hop state, and explicitly
  null model and usage. These requests count as zero usage. Inference still
  requires complete usage and a valid hop state (PR #239).

## 0.6.334

Summary of changes merged since 0.6.333.

### Added

- Review-round limit: one authenticated, single-use decision file can permit
  one further cross-lab review round for a named bead, exact review head and
  exact failed-round count. The gate verifies ownership, permissions and an
  HMAC over the decision, then atomically claims a consumption marker; reuse,
  tampering, mismatched counts or heads and unsafe files keep the refusal. The
  existing three-round threshold, counting and experiment exclusions are
  unchanged. It is a procedural integrity control for the local account, not an
  authority boundary (PR #192, mk-aptba).

### Documentation

- The README is rewritten to explain Clavain, how to install it and how to try
  it, and the docs are reorganized into separate install, workflow and
  troubleshooting guides (PR #194).

### Fixed

- Claude review seats using `dontAsk` now also allow the read-only Read, Glob
  and Grep tools; mutation tools stay denied (PR #191, mk-les9r).
- The pool eligibility probe returns exit code 4 for timeouts, transport errors
  and HTTP 5xx; dispatch retries twice with a short backoff, then selects the
  non-pooled path. Invalid origins, TLS and DNS failures, missing tokens,
  malformed responses and HTTP 4xx remain terminal (PR #193, mk-gzfpf.11.1).

## 0.6.333

Summary of changes since the 0.6.332 version commit. Some changes were
previously documented under 0.6.332 after that version was installed.

### Fixed

- `dispatch.sh` falls back to the non-pooled login when a thread has the BB
  pool route but no pool token (mk-wyvz6). The stale `ANTHROPIC_BASE_URL` (Claude)
  or `CODEX_OPENAI_BASE_URL` (Codex) is dropped from the child with a one-line
  stderr notice, so a Claude review seat no longer needs an `env -u` prefix. The
  Claude notice says whether `ANTHROPIC_API_KEY` is set, because a child that
  keeps it uses that metered key instead of the subscription login. A
  present token that is rejected, and every other eligibility failure, stay
  terminal. See `docs/canon/bb-integration.md`.
- Review output format failures identify the rejected rule, and dispatch prompts
  spell out the fence and HTML comment restrictions. Trailing negative verdicts
  retain their reviewer summary, while receipt collisions distinguish unsafe
  paths from the sequence limit (PRs #188, #189, #190).
- The Claude usage meter accepts the ephemeral 5m/1h cache-creation fields
  (`cache_creation.ephemeral_*_input_tokens` and
  `cacheCreationEphemeral{5m,1h}InputTokens`) as a breakdown of the cache
  creation total. They are validated, must not exceed it and are never added, so
  packaged Claude reviews no longer end `failed`; unknown token fields are still
  rejected (PR #187, mk-nthkv).
- Review audit receipts retain `ic_version` by passing the output variable
  required by the version helper. Routing, held-prompt, cancellation and
  receipt-lock fixtures now isolate caller state and synchronize their
  assertions with the events they check (PRs #184, #185).
- Claude dispatch children no longer inherit host-session identity variables,
  allowing subscription login in nested host sessions. Structured
  `authentication_failed` events and recognized authentication stderr endings
  are classified as account access failures for fallback (PRs #155, #171).
- Dispatch now scrubs secret-named environment variables with exact,
  provider-specific authentication exceptions. Codex preflight children drop
  bearer tokens; token leak checks cover routing and provider artifacts and
  fail closed on unreadable evidence. Provider stderr mirrors and audit error
  messages receive stricter redaction (PRs #150–#153, #156, #160, #163, #166).
- Kimi tool-enabled reviews use sandbox containment and credential-location
  masks, fall back to toolless operation when containment is unavailable, and
  refuse unsafe review-role overrides. Verdict parsing accepts only the
  complete allowed verdict tokens (PRs #142, #151).
- Review receipts and live orchestration cross-check verdict words against
  exit codes. Receipt readers handle aliases, numbering gaps, sidecar conflicts,
  and bounded findings; cancellation records an error verdict. Review-round
  accepts the documented block/verdict ordering (PRs #123–#125, #132, #143,
  #165, #168 and mk-47vtm.1).
- Scratch review mode isolates temporary state and inherited Git configuration;
  read-only BB review seats are admitted and receipts record observed models
  (PRs #128, #130, #131, #147).
- Fallback mutexes use exclusive creation. Suppression baselines have a
  deterministic count ratchet. Factory-stream arguments, script help and
  zero-count reports are corrected (PRs #133, #134, #157–#159, #161).
- Release bumps keep the wiki version figure synchronized with the manifest
  (mk-2npah).

### Workflow and evaluation

- Added the full-stop skill and PR review footer, UI review standards for
  relevant diffs, a vet-before-install checklist for outside skills, and basic
  UI motion/state guidance (PRs #109, #112, #127, #136).
- Added offline skill-routing evaluation/scoring and a guest-only behavioral
  harness, plus paired skill evaluation with observed model identities and
  per-attempt metrics (PRs #116–#120, #149).
- Handoff and resume now look up current reference state and write a dated
  facts block, preserving unresolved lookups (PRs #146, #148).
- Added a stale managed-instruction contract check. Intercore cleanup now
  prunes old routing decisions. Structural and shell checks gained hermetic
  fixtures, characterization coverage and a longer CI timeout (PRs #135,
  #137, #139, #162, #164, #167, #169).

### Changed

- Packaged review dispatch refuses another review after three failed rounds
  on one bead, counted across heads and the review roles. Copies of an attempt
  count once; PASS and neutral rounds do not reset the count, and experimental
  evidence is excluded. Refusal writes one summary with the park, redesign or
  accept-a-limit options, before a new seat starts (PR #186, mk-i16ab.6).
- Planning now selects Opus 5.5 first, with Astra as cross-lab reviewer and
  fallback. Routine and deep execution select GPT-6.1 Sol at high effort with
  Sonnet 5.5 high as fallback; pool headroom checks include freshness and pacing
  guards. The new one-shot-author role selects Fable 5.2 with Opus/Astra
  fallbacks (PRs #110, #114, #115, #170, #172).
- Review roles always receive tool-denial and URL-fetch boundaries, including
  dispatches without a review packet (PR #181, mk-6lv1a).

- The experiment tiers and profiles change the `routing.yaml` SHA256; this
  release carries the updated policy hash in managed contracts (PRs #179, #180,
  mk-47vtm.10).

- Pruned role boilerplate and redundant wording in five planning, execution and
  review skills and three authoring/execution commands; added step completion criteria
  while retaining review, evidence and authority gates (PR #176, mk-7k5v0.3).

### Added

- Added an opt-in, task-scoped Sol-medium advisory support/grouping profile for Astra-authored findings only, launch expiry checks and experimental receipts refused by ordinary review gates (mk-47vtm.10).
  Other producers are refused, and receipt reclassification flags experiment evidence
  as gate-ineligible regardless of its stored verdict. Missing or invalid experiment
  registries fail with a one-line error. Experiment launch admission is Linux-only and requires GNU `date`, `stat`,
  and `sha256sum`. The Fable arm is deferred pending Intercore support (mk-6oib0).
  Its throttle through 2026-11-14T02:00Z and pool-account limits remain operational
  gates held by the executor; they are not encoded in this profile.

- Default-off, evaluation-only three-label Jev support checks with pinned Git
  source provenance and per-attempt usage accounting (PR #178, mk-42j9.7.3). Live budget
  values remain unset. Selector read-phase failures no longer retry, and
  returned model names are recorded as hashes. Burn bounds require complete
  accounting and explicit finite weights. Default structural collection keeps
  namespace-only qualification separate, with an inventory guard tying its
  exclusions to the explicit qualification runner.
  Budget state uses atomic replacement and refuses unreadable or corrupt state;
  non-finite Retry-After values veto retries at the existing deadline cap.

- Governed dispatch can hold the final prompt for external manifest-digest approval,
  then submit those exact bytes once with bound decision and execution evidence.
  Receipts include final prompt hashes and transport tool isolation (PR #177,
  mk-47vtm.9).

- `/clavain:prototype` builds a disposable experiment for one design question,
  records observations and the answer, then removes or quarantines the code.
  Wayfind prototype tickets link to the command and retain their owner-pick
  resolution gate. Includes command registration, help and discovery coverage
  (PR #175, mk-7k5v0.5).

## 0.6.332

Release notes for everything merged since the installed 0.6.331. The version
files are bumped by the release step (`ic publish`), not by this change.

### Since 0.6.331

- **Ticket cutting guidance** (mk-7k5v0.2). Strategy and writing-plans now size implementation work as independently demonstrable end-to-end slices for one fresh session, name blockers and schedule preparatory refactors first.
- **Glossary discovery and creation agree** (mk-7k5v0.4). `grill-me --docs` and vocabulary capture check `docs/glossary.md`, root `GLOSSARY.md`, then legacy `CONCEPTS.md` at each directory from the repo to the workspace root. They reuse the first existing glossary or create `docs/glossary.md` when there are terms to record. TDD, planning and PR entry points read that glossary before naming tests, tasks and PR text.
- **Seat verdict word is cross-checked against exit codes in the live paths** (mk-6ohot). `orchestrate.py --pattern-f` no longer case-folds the validator's VERDICT word and no longer trusts a PASS whose validator dispatch exited nonzero (that becomes FAIL; a non-integer exit becomes UNRUN; FAIL and UNRUN are never raised; an invalid word is UNRUN and is not echoed), via a new `reconcile_seat_verdict`. Tests also pin the existing `dispatch.sh` kimi-seat behaviour (case-sensitive words, a PASS with a nonzero seat exit is an error verdict). Per-command exit codes inside a seat transcript are not parsed.
- **`one-shot-author` role routes to Fable 5.2** (mk-f0z9d). New role and tiers `one-shot-fable` (`claude-fable-5-2`, high), `one-shot-opus` and `one-shot-astra` as ordered fallbacks. `claude-fable-5-2` joins `reasoning.frontier_models` (eligibility) and the roster registry (marked UNVERIFIED until a snapshot lists it, as for Sonnet 5.5). Fable is in no other role's chain, so every existing role resolves as before and Opus 5.5 stays the plan-review seat. A Fable-produced artifact is reviewed cross-lab: `cross-lab-review`, `validation` and `plan-review` resolve to Sol or Astra. Known gap: under floored reasoning contexts the intercore effort ladder does not know Fable, so Opus 5.5 takes the seat. No resolver change.
- **Review packet cross-checks the seat's verdict word** (mk-y7zmk). `scripts/build-review-packet.py` accepts an optional `seat_verdict` input (exactly `PASS`, `FAIL` or `UNRUN`; any other value counts as `UNRUN`). The packet shows that claim beside an effective verdict that never exceeds it and is bounded by the `tests[].exit_code` values: a `PASS` with a nonzero exit code becomes `FAIL`, and one with missing or non-integer codes becomes `UNRUN`.
- **A cancelled `dispatch.sh` run writes an error verdict** (mk-47vtm.1). Since the signal traps began exiting at once (INT/TERM now `exit 130`/`143`), a run ended by a signal skipped the verdict step and left a stale or missing `.verdict`; the handler now records `STATUS: error` first. Three structural tests also became hermetic: the resume-guard test no longer inherits a host git template hook, and the concurrent-append test pins the `spawn` start method so Python 3.14's forkserver socket does not trip the loopback guard.
- **Secret-named variables stay out of seat commands** (mk-1w54d). `dispatch.sh` passes codex a `shell_environment_policy.exclude` list so the commands it runs for the model lose `*TOKEN*`, `*SECRET*`, `*API_KEY*`, `AWS_*`, `CLOUDFLARE_*`, `GH_*`, `GITHUB_*`, `OPENAI_*` and similar names, and starts the Claude and Kimi children through `env -u` for the same names except exact authentication names: Claude keeps `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN`, plus only the active cloud provider's own auth names (Bedrock, Vertex or Foundry flag); Kimi keeps `KIMI_API_KEY` and `MOONSHOT_API_KEY`. Any other secret-named `CLAUDE_*`, `ANTHROPIC_*` or inactive-provider variable is removed. There is no opt-out. For the validation, cross-lab-review and plan-review roles a `shell_environment_policy` passthrough is refused; other callers can still override codex's list with a later `-c`. A Claude seat's kept auth variables still reach its Bash tool; `--via bb` and `--via zaka` are unchanged. See `docs/canon/bb-integration.md`.
- **Kimi review seat fails closed and masks other credentials** (mk-47v1z). With no usable `bwrap` (or `CLAVAIN_SEAT_BWRAP=0`) the tool-enabled seat now takes the toolless profile with a warning instead of running with tools. `--kimi-unsafe` is refused for the validation, cross-lab-review and plan-review roles. Under `bwrap` a fixed list of credential locations under `$HOME` is masked for the seat, compared after resolving symlinks; a location is left unmasked, with a note, only when it holds the kimi binary or the seat's sandbox directory, and a kimi state directory, or an individual state entry, that resolves onto, into or above a masked location is not bound (the others are). Limits: locations outside the list, other readable home directories, hard links and other aliases of a credential file can stay readable; kimi's own login stays readable and the seat keeps network access.
- **`/clavain:waymap` and `wayfind render`** (#99, #102, #103, #104). A roadmap map kind for wayfind: bets in Now / Next / Not yet specified, a Destination and prose Out of scope, rendered to `docs/roadmap.md`. A roadmap is scoped to one project (`waymap:project:<name>`); progress counts come from one work tree shared by the bet list and the count; event beads no longer count as bet work; a misplaced `-C` errors with exit 2. Not in the installed 0.6.331: `wayfind render` is missing there.
- **`hooks/auto-push.sh` opt-outs, branch guards and a push log** (#93, mk-ge29k). It no longer pushes to a default branch.
- **`cross-lab-review` verdict words, failure on unknown verdict, append-only superseding receipts** (#94, mk-0ud4q), plus receipt-cap, fifo and prompt-word test coverage (#96, mk-6bdyb).
- **`dispatch.sh --to claude` classifies authentication failures as operational** (mk-bi91j). `claude -p` exits 1 for every failure, so dispatch reads its captured stderr: when the last non-empty line starts (optionally behind an `Error:` or `API Error:` prefix) with one of `invalid api key`, `please run /login`, `oauth token has expired`, `oauth token has been revoked`, `api error: 401` (also after claude's own `Failed to authenticate.` prefix) or `authentication_error` (case-insensitive), a claude `terminal_error` or `terminal_configuration` result is reclassified to `account_access_absent`, so the fallback walks continue, and the verdict reason and warning carry the fixed note "claude reported an authentication failure". No stderr excerpt is printed; the existing stderr mirror is unchanged. Remaining limit: a tool or hook that writes one of those exact shapes as the final stderr line could still trigger fallback. The shapes come from the installed binary's strings and are not a verified description of every claude output shape.
- **`dispatch.sh --to claude` no longer lets host-session variables reach the child** (mk-7bzyr). A parent running inside a host (a bb claude-code thread, the Agent SDK) carries `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST`, which tells a child `claude` the host owns the provider and makes it ignore the subscription login ("Not logged in", no receipt). The claude child is now started through `env -u` for `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST`, `CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_CHILD_SESSION`, `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_CODE_EXECPATH`, `CLAUDE_CODE_SESSION_ATTENDED`, `CLAUDE_AGENT_SDK_VERSION`, `CLAUDECODE`, `CLAUDE_PID`, `CLAUDE_EFFORT` and every `CLAUDE_CODE_MESSAGING_*` name, on both the plain and the usage-accounting (`claude_usage.py`) paths. `HOME`, `XDG_*`, `CLAUDE_CONFIG_DIR`, `PATH`, the engine's own auth names, the account-pool transport and every other `CLAUDE_CODE_*` setting are kept. Codex and Kimi children are unchanged; other `claude` launchers outside `dispatch.sh` are not covered. Separately, `scripts/provider-errors.py` now classifies claude's structured `authentication_failed` assistant event (the not-logged-in shape, which arrives on stdout, not stderr, so the mk-bi91j stderr check never saw it) as `account_access_absent` instead of `terminal_error`; it matches only that structured code, never free text, and absorbs only the one closing result that restates the same message: any other later result (a different message, an `errors` list, a usage-limit message) is classified as before.
- **`describe-pr` Merge Danger block** (#100) and **`/retro`** to propose environment changes (#101).
- **`review-round`** one-round review wrapper with strict terminal verdict block and CI-EXIT on failing CI (#81, #82, #83).
- **New commands**: grill-me, blast-radius, correct, show-me-your-work (#78); blast-radius and show-me-your-work are now model-invocable (#80); breadth review before cross-lab convergence (#77).
- **Upstream sync** of superpowers sdd-workspace fixes (#98); decision-log lock test (#79).
- **Dispatch audit surfaces ic recording failures; `skill-eval-paired` records routing** (mk-8m26b). When `ic` cannot record a routing decision, the message now names one fixed reason (`database could not be opened`, `database locked`, or `ic failed; stderr withheld`) chosen by matching `ic` stderr; no byte of that stderr is printed. Real `skill-eval-paired` runs now refuse early without `CLAVAIN_INTERCORE_DB`, and the failure message now carries a redacted reason.
- **`token-leak-scan` checks hit records against every token** (mk-47vtm.5). An explicit `--token-env` now adds to the default variables instead of replacing them. The whole hit output of a scan is checked as one document against all values before it is written. For a regular hits file the check also covers the last bytes already in the file, which must be readable (an existing non-empty hits file that cannot be read gets nothing written and the scan fails closed with exit 4, or 5 when a hit was also found); for `/dev/stdout`, `/dev/stderr` or `/proc/self/fd/2` the records join that stream's buffer, and when stdout and stderr are the same open file both buffers are checked as one document, in the order written. `report` uses the same set of values. Not covered: another pipe as the hits path is checked per scan only, and earlier content of a stdout or stderr that is a regular file is not checked.
- **Housekeeping**: public hygiene scrub (#91), interlens dropped from agent-rig and install fallbacks (#92), gitleaks fingerprints (#97), wiki version figure (#95).
- **Codex runs: `ANTHROPIC_AUTH_TOKEN` is unset before the `codex sandbox` preflight** (mk-47vtm.2). In a Codex run `dispatch.sh` now unsets it right after the pooled alias is built, so the sandbox preflight and later helpers do not inherit it (the value stays captured for the leak scan). The `codex --version` probe runs `codex`, `sed` and `tail` without any of the four bearer variables, and the sandbox preflight also runs without `CODEX_POOL_AUTH_TOKEN`. Children that start earlier in `dispatch.sh` (argument parsing, routing and other startup work) still inherit `ANTHROPIC_AUTH_TOKEN`. Tests in `tests/shell/dispatch_codex_preflight_token.bats`.
- **Provider stderr mirror replaces long token-shaped runs** (mk-47vtm.6). After the shared redactor, `dispatch.sh` replaces each run of 20 or more letters, digits, `+` or `=` in mirrored provider stderr with `<redacted>`, (the BB, Claude, Kimi and Codex mirrors; Zaka failure paths are not covered), so a bare 40- or 64-character hex value that is not a captured token value no longer passes as a possible SHA. The replacement also applies inside an error code, a timestamp or a path component. `-`, `_`, `.`, `/`, `:` and a newline end a run, so short runs and runs split by those characters pass, and the earlier shared redactor still applies. Git SHAs in mirrored stderr are replaced too. Not covered: verdict sidecars and other uses of the redactor. Tests in `tests/shell/dispatch_stderr_mirror_strict.bats`.
- **`routine-execution` and `deep-execution` resolve to GPT-6.1 Sol at high first, Sonnet 5.5 at high as the fallback** (mk-mhuo2.1; supersedes the Sonnet-first order of mk-hpwq). New `config/routing.yaml` tiers `routine-exec-sol` and `deep-exec-sol` (codex, `gpt-6.1-sol`, high, standard) head the two roles. `routine-exec-sol` falls back to `routine-exec-sonnet` and ends there; `deep-exec-sol` falls back to `deep-sonnet`, which keeps the Astra, Sol and Opus tail. Elevated contexts are unchanged: neither Sol nor Sonnet is frontier-eligible, so `frontier_required` still removes both and Astra, then Opus, answers. Every other role resolves as before. Tests that asserted the Sonnet-first default (`capacity-fallback-test.sh`, the orchcompat dispatch tests and goldens, the Sol seat test, and the headroom-dispatch and bb-seat receipt tests) now expect the Sol-first order; the Sol seat test also gains an execution-order test.

### Earlier unreleased entries

### Added

- **Dispatch leak scan for the bearer token, all engines** (mk-ouz83). `ANTHROPIC_AUTH_TOKEN` stays in a Claude child (and a zaka `claude` or `claude-code` agent) and is unset for every other backend; `BB_ACCOUNT_POOL_PARENT_TOKEN` and `CLAUDE_CODE_MESSAGING_TOKEN` are unset for all. The values of `ANTHROPIC_AUTH_TOKEN` and `CODEX_POOL_AUTH_TOKEN` are captured before any unset and `scripts/token-leak-scan.py` scans the listed artifacts of Claude, Codex, Kimi, Flere and BB seat runs (stderr, events, output and sidecars, prompt capture, state, interband, the review receipt, the run receipt and, for Flere, everything under `<output>.attempt`) before stderr is mirrored, after the last write and from the exit trap (Flere has its own trap). Any nonempty token is scanned. An artifact whose real path (every parent directory resolved, not just the last component) differs from its given path is followed only into the run's own output, receipt and interband directories; otherwise it is not opened and fails the run. A hit fails the run and redacts in place with a marker verified free of every value (`[REDACTED:anthropic-token]` unless that would leave a value behind; otherwise a fixed-width marker, else the file is left alone and the run fails). The `<output>.token-leak.json` report is written only when it is free of every value, and the optional `CLAVAIN_TOKEN_LEAK_HOOK` runs without any bearer token in its environment. If the fallback report path or a hit record would itself carry a value, a fixed value-free record (or no report, with a fixed message) is used and the run still fails. Scope: the main engine launches and the listed artifacts, not every child or file. Limits: the kimi seat's final-message capture and the routing and headroom evidence files are not scanned (mk-47vtm.3); already-mirrored stdout, the shared review events log, the Intercore routing database, zaka artifacts and Flere `--dry-run` are not scanned, and Flere's recorded attempt-file hashes do not match a redacted file; every message the scanner prints (including usage and `--help`) is queued and written once, at exit, after the whole buffer is encoded as the stream will write it and checked (boundaries and newline terminators included) against the values (abbreviated `--token-env` spellings included); if a value occurs, a fixed line is written instead (nothing if that line would contain a value) and the exit status alone carries the outcome; diagnostics therefore appear at exit, not as they occur; a failed write or flush ends silently with the outcome status; `SIGINT` ends the process by the signal (status 130, a scan error to `dispatch.sh`) with no traceback; output the interpreter writes before the script installs its handlers is not covered (mk-47vtm.4); the skipped-scan note is printed by Claude-engine dispatches only; the full list is in `docs/canon/bb-integration.md`. Tests in `tests/shell/dispatch_token_leak.bats`.
- **Stale instruction-contract drift check at session start** (mk-4xzwm.2). Startup now says what drifted in a stale managed block (`version`, `policy-hash`, `no-receipt`, `block-content`) and prints the narrow remedy instead of a bare "stale". New `startup.py contract-check` (read-only, byte-exact JSON; exit 0 current, 1 stale, 2 no managed block, 3 duplicate markers, 4 malformed markers, 5 unreadable; 3 to 5 are never current and sync refuses them) for rig-health probes, `instruction_contract` in `startup.py doctor` (non-zero unless current or absent), and the explicit `startup.py refresh --sync-instruction-block`, which replaces only the managed block through `sync-agent-instructions.py` and records the snapshot against the repaired file. A plain `refresh` still never edits an instruction file; no installer is involved. Tests in `tests/structural/test_startup.py`.
- **`next-goal-verify.sh` and `next-goal-candidates.sh` read bb tasks cards as well as beads.** An upper-case card key (`AFTM-38`) is read with `bb tasks show --json` (also when bd is missing or never answered for it); done and canceled cards are closed, in_progress and in_review warn. The candidates script takes `--bb-project PREFIX` (or `CLAVAIN_NEXT_GOAL_BB_PROJECT`, or a card-key scope argument) and adds the board's open cards via `bb tasks list`. Bead IDs and bd-only hosts behave as before, and without `bb` on PATH nothing changes.
- **`crosslab-astra` cross-lab-review seat**. New `config/routing.yaml` tier mirroring `review-astra` (codex, `gpt-6-astra`, xhigh, standard, Codex >= 0.153.1), inserted between `crosslab-sol` and `crosslab-opus`: `crosslab-sol -> crosslab-astra -> crosslab-opus`.
- **Every GPT-6 Sol seat moves to `gpt-6.1-sol`, each keeping its current effort** (the owner's 2026-09-29 ruling). All 14 Sol tiers in `config/routing.yaml` (medium: fast, fast-clavain, scout-sol, coordination-sol, routine-sol, validation-sol, release-sol, crosslab-sol; high: deep, deep-clavain, deep-sol, main-sol, planning-sol, release-authority-sol) now pin `gpt-6.1-sol`. Non-Sol GPT-6 seats (Astra) are unchanged, and effort cuts are a separate ruling. Requires `ic >= intercore a09735c`: without it effort floors exclude every floored gpt-6.1 seat (crosslab-sol and validation-sol) as `unsupported_adapter`, so a floored cross-lab dispatch skips both Sol seats (with an Opus producer it resolves to validation-kimi). The lab stays openai, so reviewer independence is unchanged. Seats not yet measured at their effort are listed in the routing.yaml note and get a receipt watch 2026-09-29..10-06. Roster snapshot names for `gpt-6.1-sol` are unverified placeholders (the interrank snapshot does not yet carry it); like the Sonnet 5.5 rows, they make `generate_roster` refuse the whole run (registry gap) until a snapshot carrying GPT-6.1 Sol is pinned.
- **Sonnet 5.5 (`claude-sonnet-5-5`) replaces Sonnet 5 in every Sonnet seat, capped at `xhigh`** (the owner's 2026-09-28 ruling). The `sonnet` alias, coordinator, main-session, scout, coordination, validation and release-preparation seats now run Sonnet 5.5. `routine-execution` heads with Sonnet 5.5 high (fallback Sol; medium until the 2026-09-29 ruling) and `deep-execution` with Sonnet 5.5 high (fallback Astra, then Sol/Opus); elevated and frontier contexts still skip Sonnet and run Astra then Opus. Planning, frontier/foundational authoring and the review seats (Opus 5.5 / Astra) are unchanged. `dispatch.sh` (direct and Zaka paths) and `bb-seat.py` refuse effort `max` for Sonnet 5.5 (model id, the `sonnet` alias, and `max` with no `--model`) because Anthropic reports its review subagents time out or make out-of-scope edits at max; `dispatch.sh` now also accepts `xhigh` for Claude. The same-lab review fallback is Sonnet 5.5 when Opus produced the work; cross-lab review stays first. `claude-sonnet-5` stays in the roster maps only, as the automatic cyber-fallback target. New `tests/routing/sonnet-effort-cap-test.sh`. Known gap: the pinned roster snapshot (2026-09-23) has no Sonnet 5.5 row, so the roster generator reports the new seats unverified until a newer snapshot is pinned; the `subagent:sonnet` waiver is PROPOSED, not ratified, for Sonnet 5.5.
- **One-pager as a first-class, mandatory artifact type** (mk's ruling, 2026-08-15). New `docs/templates/onepager.md` defines the type: the distilled spine of a design (~500 words — thesis · how it works · lineage · refusals · top-3 open calls · status), written at `/brainstorm` Phase 3, living in `docs/onepagers/`, frontmatter `artifact_type: onepager` + `distills:` pointing at the source brainstorm. REQUIRED at epic scale (multi-system/multi-session designs, new epics, or brainstorm docs past ~120 lines); optional but encouraged below. Phase 3b registers it via `clavain-cli set-artifact "onepager"`; the Output Summary lists it; `writing-plans` now reads the one-pager FIRST when present. Exemplar: uncrancher `docs/onepagers/2026-08-15-unc-network.md`.
- **Kill-safe orchestration** (goal e453fc6a; evidence: scene-pilot runs 3155e212 + 9d5d116d, both externally killed). Three fixes: (1) `orchestrate.py` journals every task completion to `<run_dir>/journal.jsonl` (fsynced, so SIGKILL loses only in-flight tasks) and **`--resume <run_id>`** skips journaled-complete (pass/warn) tasks with their dependency edges treated as satisfied — no more manual manifest surgery after a kill. (2) Stranded push guards are swept on the next invocation: a killed orchestrator skips its `finally` teardown, leaving `pre-push` blocking all pushes; the sweep detects a dead installing run via its `orchestrator.pid` liveness marker, removes the guard, and restores any backed-up original hook (live concurrent runs are left alone). (3) Honest timing under system sleep: `meta.json` gains `duration_monotonic_s`, a wall-vs-monotonic divergence >120s is annotated (macOS pauses the monotonic clock during sleep — pilot task-2 read as "2624s past an 1800s timeout" when it was ~15 min of compute plus a closed lid; the subprocess timeout was never broken), and the tmux stall detector now runs on the monotonic clock so sleep can't read as an output stall and falsely kill a task on wake. Covered by `tests/structural/test_orchestrate_resume.py` (7 tests), including the literal gate: SIGKILL mid-wave → `--resume` completes only the remaining tasks → guard restored.
- **Orchestrated delegation grows the review depth that kept it weaker than subagent-driven** (goal 7d610151). `orchestrate.py` now runs a per-task pipeline: implement → the plan's own `<verify>` blocks as machine gates (free, deterministic, run before any reviewer is paid for) → an INDEPENDENT reviewer reading the task-scoped git diff plus the sealed `<plan>.criteria.md` — never the executor's self-report — → a bounded fix/re-review loop (`ORC_MAX_FIX_ROUNDS`, default 2). Two strikes park the task as **`escalated`** for the controller instead of failing silently; an executor blocked on a decision reports `VERDICT: QUESTION <q>` and parks as **`question`** instead of guessing. Reviewer engine is tier-routed per mk's 2026-08-13 ruling — `fast` → codex, `deep` → claude — with `ORC_REVIEW_ENGINE` as the override and `--no-review` restoring legacy self-report gating. Reviewers that modify the working tree invalidate their own review. Summary gains ESCALATED/QUESTION buckets with controller guidance. Covered by `tests/structural/test_orchestrate_review.py` (18 tests).
- **`dispatch.sh --to claude` — first-class headless Claude engine** (`claude -p`, one-shot, kimi-style cd/tee execution + verdict sidecar). Built for the review seat: `--tier fast→sonnet, deep→opus` per the capability-routing doctrine's validator rule (`CLAVAIN_CLAUDE_MODEL_FAST/_DEEP` override), file-mutation tools disallowed unless `--claude-unsafe`, permission mode `dontAsk` (`CLAVAIN_CLAUDE_PERMISSION_MODE` override). Distinct from `--to claude-code`, which remains the zaka steerable-session adapter.
- **`scripts/plan-gauge-lint.py` — mechanical gauge dry-run, blocking as step 0 of `/plan-review`.** Applies a plan's own edits to a virtual copy of the tree, then runs the plan's verify commands against the result and compares with the plan's stated expectations. Five codes: `GAUGE001` self-match (a verify forbids text the plan itself writes) · `GAUGE002` unescaped metacharacter in a literal search · `GAUGE003` emitted text breaks the target file's shell quoting · `GAUGE004` a `cargo test` verify that cannot compile the tests it asserts on · `GAUGE005` a verify that runs a build artifact rebuilt only when absent. `--self-test` replays the six defects observed in shadow-work pilot 1, one Pattern F new-file defect (a verify that forbids text a `Create` block writes), plus a clean control; `--json` for machines. Validated against the two real pilot plans: it flags all four round-1/round-2 strikes before any execution, and a repair clears exactly the repaired class while the unrepaired class survives. Covered by `tests/structural/test_plan_gauge_lint.py` (15 tests).
- Agent-to-skill ports for cross-host use (Kimi Code / Codex): the 6 custom subagents (`plan-reviewer`, `data-migration-expert`, `bug-reproduction-validator`, `codex-delegate`, `pr-comment-resolver`, `ui-polish`) are now also available as skills under `skills/<name>/SKILL.md`, discoverable via `~/.agents/skills/clavain`. Original `agents/*/*.md` definitions are unchanged — Claude Code continues to use them. Skill count 20 → 26.
- **Coordinator-seat spawn role and no-Sol enforcement across every spawn chain**. New `coordinator-seat` role splits the coordinator thread's own seat out of the relay `coordination` role, resolved by `route-spawn.sh` and overridden per project profile. Per the owner's 2026-09-27 ruling, no lane, main-session, or coordinator-seat chain can resolve to `gpt-5.6-sol` (or its `gpt-5.6` alias) — `route-spawn.sh` refuses it case-insensitively on every role, canonicalized through `dispatch.model_aliases`; `main-session-sol` is replaced by `main-session-astra` (gpt-6-astra medium). `run_bounded` now pipes child stderr and, on timeout, kills the whole process group and waits with a bound, so a `setsid` descendant can no longer hold `route-spawn` or the caller's stderr open. `--seat-out` writes the resolved seat tuple atomically on success only, for the coordinator-seat recipe and self-handoffs to read.
- **Effort floors enforced on every expanded dispatch candidate, not just the primary**. `dispatch.effort_floors` (foundational-invariants / difficult-verification / capability-failure → high) is applied by intercore after fallback expansion, so a headroom or cross-lab reorder can no longer land on a fallback that skipped the floor. A floor never invents an effort level a backend can't run — an unenforceable floor excludes that candidate with `unsupported_adapter` instead of silently clamping. `main-opus` gets a floor-safe fallback for `main-integrator`.
- **GPT-6 Sol replaces GPT-5.6 Sol fleet-wide, split to its own migration**. Every Sol seat now pins GPT-6 Sol; roster Rule 6 bars Sol-medium from authority/judgment roles, so `main-sol`, `release-authority-sol`, `planning-sol`, and the deep-execution seats (`deep`, `deep-clavain`, `deep-sol`) run it at `high`, while every other Sol seat runs at `medium`. `tests/structural/test_sol_seats.py` pins the live `config/routing.yaml` so a regression toward `high`/`xhigh` fixtures elsewhere can't pass unnoticed.
- **All coordinator seats resolve to Sonnet 5, per-project Opus overrides removed** (the owner's 2026-09-27 ruling, reverses the earlier nine-Opus/six-Sonnet split). `config/routing.yaml`'s `reasoning.project_profiles` no longer overrides `coordinator-seat` for any project — every project resolves the fleet default `coordinator-seat-sonnet`. The `coordinator-seat-opus` dispatch tier stays defined and remains directly selectable via `--tier=coordinator-seat-opus`; it's just no longer chosen by role or project resolution (this is about resolution, not deletion); `reasoning.projects` keeps its flat 15-slug list since `route-spawn.sh` still needs it to validate `--project` and resolve aliases.
- **Dispatch receipts attribute a bead ID, an executed-profile ref, and structured finding counts**. `--bead` flag > `CLAVAIN_BEAD_ID` env > interstat's session→bead map resolves `bead_id` (recorded with `bead_source`); an invalid `--bead` flag fails dispatch outright, while an invalid env ID emits a warning and falls through to the session-map candidate — which can still supply `bead_id` if valid — with the outcome reflected in `bead_source`. `executed_profile_ref` sits alongside the existing primary `profile_ref` so fallback executions attribute to the profile that actually ran, not the one first requested — consumers must key on `executed_profile_ref`. `result.findings` carries structured P0-P3 counts parsed from the dispatch output body, with an explicit `unknown` (never a fabricated zero) when no verdict block or severity-tagged findings are present.
- **Opt-in review-packet boundary for gated review dispatch**. `dispatch.sh --review-input`/`--review-packet` is the explicit opt-in for `plan-review`/`validation`/`cross-lab-review` roles to receive a deterministic, bounded review packet (diff/plan, acceptance criteria, touched-file excerpts, producer receipt) instead of an ad hoc context dump; role names alone never activate packet mode, and every other dispatch path (`--plan`, `--prompt-file`, `--template`, positional prompt) stays byte-for-byte unchanged. Resolved children re-verify the packet's hash before backend execution; fallback and pool retry reuse the identical bundle. Also fixes a real bug this work's first non-dry-run fallback-chain test surfaced: `_run_candidate_with_policy` invoked each recursive fallback candidate with no explicit stdin redirection, so a candidate's child process could drain the parent's shared herestring file descriptor and silently truncate every fallback chain to its first candidate — fixed by isolating each candidate's stdin with `< /dev/null`.
- **Observe-mode context-reset hygiene telemetry** (narrowed scope per owner ruling). Detects exposure to untrusted content and approval-gated actions and records would-be resets plus resets-per-session frequency — enforces nothing: every verdict is unconditionally `allow`, no reset is ever performed, and origin-tagging/write-taint/attestation/autosync-taint-awareness stay out of scope. New `config/context-reset.yaml`, `hooks/lib-context-reset.sh`, `hooks/context-reset-{pre,post}.sh`, `scripts/context-reset-{verdict,report,audit}.sh`, wired into `hooks/hooks.json`. Docs state plainly this is telemetry only, not a security boundary.
- Plan doc for a compact role-briefing/lifecycle template: assembled as a view over existing CanonGraph/auto-memory/interknow + beads + git, not a new memory store — design only, execution not yet landed.

### Removed
- **`interlens` leaves the agent rig and the install fallbacks** (delisted from the public marketplace). The plugin is delisted from the public interagency-marketplace, so `agent-rig.json` (optional list and the `mcp` profile), the `commands/setup.md` fallback list and the `mcp` set in `scripts/install-codex-interverse.sh` no longer name it.
- **Goal-cadence Stop-hook tier and its provenance/verification audit** (the owner's 2026-09-28 ruling: the structural "every finished `/goal` must end with a Next-goal block" requirement wasted tokens — it fired on ordinary status turns where no `/goal` was met, forcing a wasted extra turn). Removed: the goal-cadence tier in `hooks/auto-stop-actions.sh` (the REASON string demanding a structural Next-goal block) and its provenance audit block; `hooks/lib-next-goal-provenance.sh` entirely; the `goal-completed` signal machinery in `hooks/lib-signals.sh` (tokenizer, bd-segment scan, epic-closed detection, `CLAVAIN_GOAL_COMPLETED_LINE`); the associated bats and structural tests. Every "MUST end with a Next-goal block" instruction across skills, canon docs, and the router is gone too. Kept, as a distinct and independently-traced feature: the entity-backed goal audit tier. `/clavain:next-goal` and `scripts/next-goal-candidates.sh` stay — the command remains available opt-in, just no longer forced by a hook.

### Changed
- Routing-table v2 rule 9 upgraded from "gauge review before freeze" to **"gauge DRY-RUN before freeze"**, and the role table's gauge row now names the linter as the mechanical half. Pilot 1 struck out both arms on gauge defects in round 1; those gauges were repaired; round 2 struck out both arms *again*, on a third gauge defect each. Six in total, five of one shape — the plan's emitted text is simultaneously the artifact and an input to a checker the same author wrote. Two frontier-tier authors, a frontier-tier reviewer, and the harness each shipped an instance, while ~60 edits applied byte-exact with zero drift across all four executions. Reading a gauge is not a control for this; executing it is.
- Routing docs: added capability-routing doctrine for frontier-tier sessions — codifies when the frontier model plans/reviews vs. executes, and how Sonnet/Opus split execution and validation.

## 0.6.255

### Changed
- `calibrate-gate-tiers` now uses SQLite-backed state at `.clavain/gate.db` instead of JSON-only storage. Same data source (`ic gate signals`); new per-theme keying, window partitioning at tier change, consecutive-stable precondition (3 windows), small-n safety. Backward-compat JSON regenerated automatically — no consumer changes required. v1 JSON archived as `.v1.json.bak` on first run.
- New `--auto` flag distinguishes SessionEnd-triggered drains from manual `/reflect` invocations (recorded in `drain_log.invoker`).

### Added
- SessionEnd hook `hooks/gate-calibration-session-end.sh` — calibration runs automatically without manual invocation.
