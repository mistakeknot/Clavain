---
name: clavain-doctor
description: Quick health check — verifies MCP servers, tools, beads, and plugins (safe auto-fixes; --check-only for read-only)
argument-hint: "[optional: --scope=clavain|interpath|interwatch|interlock|notion|all, --check-only]"
disable-model-invocation: true
---

# Doctor

Thin wrapper over `scripts/clavain-doctor.sh` (rationale: `docs/reference/clavain-doctor-checks.md`).

## Execution

1. **MCP probe (session-only):** if live MCP tools are active, verify `context7` (required) and `qmd` (optional).
2. **Run deterministic checks:**
   ```bash
   _r="${CLAUDE_PLUGIN_ROOT}"
   _doc="${CLAVAIN_SOURCE_DIR:-$_r}/scripts/clavain-doctor.sh"
   [ -f "$_doc" ] || _doc="$(find "$HOME/.claude/plugins/cache" -path '*/clavain/*/scripts/clavain-doctor.sh' 2>/dev/null | sort -V | tail -1)"
   [ -f "$_doc" ] || { echo "clavain-doctor: scripts/clavain-doctor.sh not found" >&2; exit 1; }
   bash "$_doc" $ARGUMENTS
   ```
   - Scopes (`clavain` default): `clavain`, `interlock`, `interwatch`, `interpath`, `notion`, `all`.
   - `--check-only` skips auto-fixes (marketplace association, §3b zombie auto-close via `scripts/gates/bead-close.sh`); `--json` emits `schema_version: 1` JSON.
   - Delegates agency health to `scripts/remontoire-operator.sh doctor` and fail-closed reconciliation to `scripts/runtime-evidence-audit.sh --json`. Never installs plugins, edits `settings.json`, runs `bd init`, or auto-closes orphans.
3. **Output:** Present the `Check | Status | Details` table and summary with fixes for any `WARN`/`FAIL`.
