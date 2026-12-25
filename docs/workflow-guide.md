# Workflow guide

## Workflow

Start with a plan, then build from it:

1. `/clavain:write-plan add user export feature` writes a plan with acceptance criteria and gets it reviewed. Read the plan and ask for changes before you go on.
2. `/clavain:work docs/plans/<your-plan>.md` asks for your approval, implements the plan, and runs your tests and linter. It then commits and pushes, so start on a branch if you don't want the change on your main branch.

You focus on the usual suspects: product strategy, user pain points, and finding new [leverage points](https://donellameadows.org/archives/leverage-points-places-to-intervene-in-a-system/).

For **new projects** (or existing projects you want to bring into the ecosystem), start with `/project-onboard`: it introspects the repo, asks a few questions, then sets up beads tracking, CLAUDE.md/AGENTS.md, docs structure, observability, and seeds initial content via interpath. After that, use the two steps above.

### Before and after the two steps

Each of these works on its own:

- `/brainstorm` works out requirements and approaches when the idea still needs shaping. It hands over to `/write-plan`.
- `/strategy` structures a PRD and tracking beads for larger work.
- `/resolve` handles review findings.
- `/interpeer` gets a second opinion from another model.

Both steps write files that you can inspect, and stop at approval checkpoints and failures. Optional interserve mode sends implementation to Codex instead of running it locally. The command files are the exact definition: [write-plan](../commands/write-plan.md) and [work](../commands/work.md).

### Auto-proceed authorization

By default every irreversible op — `bd close`, `git push`, `bash .beads/push.sh`, `ic publish --patch` — prompts for confirmation. Inside a vetted `/clavain:work` or `/clavain:sprint` flow that's redundant friction; the discipline already ran tests, review, and quality gates. The auto-proceed authz layer lets those vetted ops proceed without a prompt, logs every decision to a per-project audit table, and keeps `confirm` as the floor for everything else.

**Install (one-time):**

```bash
mkdir -p ~/.clavain
cp /path/to/Clavain/config/policy.yaml.example ~/.clavain/policy.yaml
```

**Run `/clavain:work` as usual.** When `CLAVAIN_BEAD_ID` is set, it persists vetting signals (`vetted_at`, `vetted_sha`, `tests_passed`, `sprint_or_work_flow`) as bead labels after your tests and linter pass. At ship time the gate wrappers read those signals and proceed automatically when the policy's `requires` block is satisfied.

**Inspect decisions:**

```bash
clavain-cli policy list                # effective merged policy + sha256 hash
clavain-cli policy audit --since=1d    # recent auto/confirmed/blocked decisions
clavain-cli policy explain bead-close --bead=iv-xyz
clavain-cli policy lint                # spec invariants + gate-coverage check
clavain-cli policy doctor --require-signer --project-root="$PWD"
```

Spec: `canon/policy-merge.md` (merge order, allow_override, mode floors) and `canon/authz-cross-project-consistency.md` (cross-repo op semantics). Wrappers live in `scripts/gates/`; the `.clavain/gates/` registry declares which ops have wrappers so `policy lint` can flag any gate without a matching rule.

#### Signing audit records (v1.5)

Every gate wrapper records and signs one exact authorization row with Ed25519 before running the irreversible operation, so audit failure cannot produce an unaudited side effect. `policy audit --verify` checks every signed row plus the schema-36 legacy anchor against the project pubkey and exits non-zero on any mismatch.

**One-time bootstrap on the canonical signer:**

```bash
bash /path/to/Clavain/scripts/authz-init.sh
```

That script preflights an established ledger before migration, installs `~/.clavain/policy.yaml` from the example if absent, and generates `.clavain/keys/authz-project.{key,pub}` (mode 0400 / 0444) only when neither half exists. Only a DB created by that invocation gets its fresh migration markers bulk-signed; a signed empty legacy manifest is created only after preflight proves the legacy set is empty. It never repairs or auto-anchors established unsigned history: bootstrap stops and prints the read-only inspection command so an operator can review the exact count and digest first. A public-only checkout is treated as a verifier and is never overwritten with a new identity.

For Sylveste, run the signing bootstrap only on the canonical signing host. The canonical signing host is the sole canonical signer and owns the writable authorization ledger. Mac is verifier-only and receives the committed public key, signed legacy manifest, and signed DB snapshot; verify that snapshot with `clavain-cli policy doctor --project-root="$PWD"` and `clavain-cli policy audit --verify --project-root="$PWD"`.

For a reviewed nonempty migration, inspect first, compare the proposal independently on signer and verifier snapshots, then create the artifact once on the canonical signing host with the exact values:

```bash
clavain-cli policy anchor-legacy --inspect --project-root="$PWD"
clavain-cli policy anchor-legacy --expect-count=<n> --expect-digest=<sha256> --project-root="$PWD"
```

**Day-to-day:**

```bash
clavain-cli policy audit --verify            # walk + verify every row; exit 1 on any failure
clavain-cli policy verify --json             # same, emits per-row JSON report
clavain-cli policy doctor --require-signer   # DB/schema/keypair preflight
clavain-cli policy quarantine --before-key=<fp> --reason="..."  # record key-compromise event
```

The private key is never committed. In the Sylveste topology it remains on the canonical signing host and must not be copied to Mac until real ledger replication with a single canonical write path or a remote signer exists. The pubkey (`.clavain/keys/authz-project.pub`) and signed manifest (`.clavain/keys/authz-legacy-manifest.json`) are committed so every verifier agrees on the identity and exact legacy set. The gate wrappers pin one `CLAVAIN_AUTHZ_PROJECT_ROOT` for check, token, record, and sign operations. Any signer-required operation initiated on Mac must be handed off to the canonical signing host and executed against its canonical checkout and ledger; do not satisfy the gate with a local fallback DB or a second private-key copy.

`policy rotate-key` refuses retained signed history because normal verification currently loads only the active public key and rows do not store a signer key ID. Rotation remains available only before the first signature; retained histories require a multi-key verification migration or an explicit re-signing procedure.

Trust claim is **tamper-evident-post-write**, not tamper-proof: an attacker who can invoke the gate CLI with the key readable can forge signatures. Detection works against direct-SQL mutations, backup tampering, and history-rewrite attempts by anyone who cannot invoke the CLI. Full model: `canon/authz-signing-trust-model.md`. Payload spec: `canon/authz-signing-payload.md`.

### Cross-Agent review with `/interpeer`

Different models and agents genuinely see different things, and the disagreements between them are often more valuable than what either finds alone. Cross-agent review with `/interpeer` is especially valuable after a first review.

The `/interpeer` stack escalates in depth:

| Mode | What it does | Speed |
|------|-------------|-------|
| `/interpeer` | Quick Claude↔Codex second opinion | Seconds |
| `/interpeer deep` | Oracle analysis with prompt optimization and human review | Minutes |
| `/interpeer council` | Full LLM Council: multi-model consensus | Slow |
| `/interpeer mine` | Post-processor: turns disagreements into tests and specs | N/A |

`/interpeer` defaults to quick mode: it auto-detects whether you're running in Claude Code or Codex CLI and calls the other one. For deeper analysis, `deep` mode builds optimized prompts for Oracle and shows you the enhanced prompt before sending. `council` mode runs a full multi-model review when the stakes are high: critical architecture or security decisions where you want genuine consensus, not just one model's opinion.

`mine` mode is particularly useful for complex, ambiguous contexts. It takes the *disagreements* between models and converts them into concrete artifacts: tests that would prove one side right, spec clarifications that would resolve ambiguity, and stakeholder questions that surface hidden assumptions.

### Token efficiency with `/interserve`

Because Codex CLI has far higher usage limits than Claude Code, `/interserve` lets Claude orchestrate while Codex does the heavy lifting. Claude reads, plans, and writes detailed prompts: then dispatches to Codex agents for implementation. Claude crafts a megaprompt, dispatches it, reads the verdict from Codex, and decides if it's acceptable. Claude plays the tech lead, Codex plays the engineering team.

For multi-task work, `/interserve` parallelizes naturally. Five independent changes get five Codex agents dispatched simultaneously. Claude collects the results and commits.

### Structured debate

`/debate` runs a structured 2-round argument between Claude and Codex before implementing a complex task. Each writes an independent position, then responds to the other's. If they fundamentally disagree on architecture or security, Oracle gets called in as a tiebreaker. The output is a synthesis with clear options for you to choose from.

Worth running before any architectural decision with genuine uncertainty. The debate itself costs less than building the wrong thing.
