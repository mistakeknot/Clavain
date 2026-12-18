---
name: clavain-doctor
description: Quick health check — verifies MCP servers, external tools, beads, and plugin configuration without making changes
argument-hint: "[optional: --scope=clavain|interpath|interwatch|interlock|notion|all, --check-only]"
disable-model-invocation: true
---

# Doctor

Thin wrapper over `scripts/clavain-doctor.sh` (check rationale: `docs/reference/clavain-doctor-checks.md`).

## Execution

1. **MCP probe (session-only):** if live MCP tools are active, verify `context7` (required) and `qmd` (optional).
2. **Run deterministic checks:**
   ```bash
   bash "${CLAVAIN_SOURCE_DIR:-${CLAUDE_PLUGIN_ROOT:-.}}/scripts/clavain-doctor.sh" $ARGUMENTS
   ```
   - Scopes (`clavain` default): `clavain`, `interlock`, `interwatch`, `interpath`, `notion`, `all`.
   - `--check-only` skips safe local auto-fixes (marketplace association and §3b zombie auto-close via `scripts/gates/bead-close.sh`); `--json` emits `schema_version: 1` JSON.
   - Delegates agency health to `scripts/remontoire-operator.sh doctor` and fail-closed runtime reconciliation to `scripts/runtime-evidence-audit.sh --json`. Never installs plugins, edits `settings.json`, runs `bd init` (`/clavain:setup`), or auto-closes orphan beads.
3. **Output:** Present the `Check | Status | Details` table (plus MCP probes if run) and one-line summary with fixes for any `WARN`/`FAIL`.
