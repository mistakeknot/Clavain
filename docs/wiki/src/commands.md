# Commands

Clavain ships **62** files under `commands/`: slash commands (`.md`) plus the
`degraded-modes.yaml` table.

The main sequence is `/route` (smart dispatch), `/sprint` (phase sequencer),
`/brainstorm`, `/strategy`, `/write-plan`, `/work`, `/quality-gates`,
and `/verify` (landing is invoked directly via the `land` skill). Support commands include `/clavain-doctor`,
`/clavain-status`, `/handoff`, `/triage` and `/pr-triage`.

Use `/prototype` to answer one design question with disposable code, record
the answer and evidence, then remove or quarantine the experiment. Wayfind
prototype tickets use this build procedure and keep their owner-pick gate.
