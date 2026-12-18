---
name: clavain-doctor
description: Quick health check — verifies MCP servers, external tools, beads, and plugin configuration without making changes
argument-hint: "[optional: --scope=clavain|interpath|interwatch|interlock|notion|all, --check-only]"
disable-model-invocation: true
---

# Doctor

Quick health check for Clavain. Runs checks in sequence and prints a compact status table.

## Scope

- Scopes (space-separated; `clavain` default): `clavain` (full checks), `interlock` (coordination), `interwatch` (doc drift), `interpath` (artifact workflows), `notion` (via `interkasten`), `all`. `--check-only` skips auto-fixes.
- **Read-only checks** for infrastructure, tools, companions, plugins, and config.
- **Safe local auto-fix** for zombie beads (§3b auto-closes zombies with `phase=done` and dot-children of closed parents via `bead-close.sh`) and orphaned bead advisory (never auto-closes).
- Does **not** install plugins, edit `settings.json`, or run `bd init` (use `/clavain:setup`).

## Check Index (Full Shell Procedures in `docs/reference/clavain-doctor-checks.md`)

Execute each check from `docs/reference/clavain-doctor-checks.md` in order (plus the three pinned inline checks below):

1. **MCP Servers:** `context7` (required — check enabled MCP list), `qmd` (optional — from `interflux`).
2. **External Tools & Soft Dependencies (`2`, `2b`):** `jq`, `bd`, `oracle`, `codex`, `claude`, `canongraph doctor`, `qmd`, `tmux`, `bats`, `gh`.
3. **Config, Agency Specs & Hooks (`2c`, `2d`, `2e`):** validate `config/routing.yaml`, `config/agency/*.yaml` + `config/fleet-registry.yaml`, and `bash -n hooks/*.sh`.
4. **Worktree-First Contract (`2e2`):** fail loud if running inside a root-repo worktree (`docs/guide-worktree-first-coordination.md` §5, §7).
5. **Routing Status & Shadow Report (`2e`, `2f`):** check `routing_resolve_model` activation and `routing-shadow.jsonl` telemetry.
6. **Plugin Cache, Marketplace & Nested Repos (`2g`, `2h`, `2i`):** verify `~/.claude/plugins/cache`, `installed_plugins.json` marketplace keys, and `scripts/nested-repo-freshness.sh --quiet`.
7. **Remontoire Agency (`2j`):** inline below.
8. **Beads Health (`3`, `3a`, `3b`, `3c`, `3d`, `3e`):** `timeout 5 bd stats`, shadow-tracker scan, zombie-bead auto-close, orphan-bead scan (`3c` inline below), runtime evidence reconciliation (`3d` inline below), calibration stage maturity (`docs/calibration-stages.yaml`).
9. **Companions, Agent Memory & Coordination (`3b`, `3f`, `3g`):** verify enabled companion plugins, `.clavain/` memory layout, and `interlock` coordination health.
10. **Conflicting Plugins & Peer Rigs (`4`, `4b`):** flag conflicting plugins in `installed_plugins.json`; report peer rigs (`superpowers`, GSD, `compound-engineering`) as informational.
11. **Skill Budget, Help Sync & Plugin Version (`5`, `5b`, `6`):** measure total skill description bytes against budget, verify `clavain-help.md` matches `commands/*.md`, and print `.claude-plugin/plugin.json` version.

## Pinned Inline Checks

### 2j. Remontoire Agency

Run the read-only Remontoire doctor through the same cross-host adapter used by `/clavain:remontoire`. Do not start or resume a cycle.

```bash
_remontoire_adapter=""
for _candidate in \
  "${CLAUDE_PLUGIN_ROOT:-}/scripts/remontoire-operator.sh" \
  "scripts/remontoire-operator.sh" \
  "$HOME/.codex/clavain/scripts/remontoire-operator.sh" \
  "$HOME/projects/Sylveste/os/Clavain/scripts/remontoire-operator.sh"; do
  [ -f "$_candidate" ] && { _remontoire_adapter="$_candidate"; break; }
done
if [ -z "$_remontoire_adapter" ]; then
  echo "remontoire: SKIP (Clavain operator adapter not installed)"
elif _remontoire_report=$(bash "$_remontoire_adapter" doctor 2>&1); then
  echo "remontoire: PASS"
else
  _remontoire_detail=$(printf '%s' "$_remontoire_report" | head -c 240)
  echo "remontoire: WARN (${_remontoire_detail}) — Fix: /clavain:remontoire doctor"
fi
```

### 3c. Orphan Bead Detection

Scan recent commits (`git log -n 50 --format="%h %s"`) for still-open bead IDs; never auto-close. Report PASS or WARN with review instructions using `"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh <id> \"Already shipped\""` (full script in `docs/reference/clavain-doctor-checks.md` §3c).

### 3d. Runtime Evidence Reconciliation

Run the complete read-only reconciliation for every bead marked with the installed-runtime close gate. Findings retain the audit command's exit status; doctor never converts a failed or incomplete audit into a pass.

```bash
_runtime_audit=""
for _candidate in \
  scripts/runtime-evidence-audit.sh \
  os/Clavain/scripts/runtime-evidence-audit.sh \
  "${CLAUDE_PLUGIN_ROOT:-}/scripts/runtime-evidence-audit.sh"; do
  if [ -f "$_candidate" ]; then _runtime_audit="$_candidate"; break; fi
done
if [ -z "$_runtime_audit" ]; then
  _runtime_audit=$(find ~/.claude/plugins/cache -path '*/clavain/*/scripts/runtime-evidence-audit.sh' 2>/dev/null | sort -V | tail -1)
fi

if [ -z "$_runtime_audit" ]; then
  echo "runtime evidence audit: WARN (runtime-evidence-audit.sh not found)"
else
  if _audit_json=$(bash "$_runtime_audit" --json 2>/dev/null); then
    _audit_rc=0
  else
    _audit_rc=$?
  fi
  if ! echo "$_audit_json" | jq -e '.schema_version == 1 and (.supported | type == "boolean") and (.findings | type == "array")' >/dev/null 2>&1; then
    echo "runtime evidence audit: FAIL (malformed audit output, rc=$_audit_rc)"
  elif [ "$_audit_rc" -gt 1 ]; then
    echo "runtime evidence audit: FAIL (audit could not complete, rc=$_audit_rc)"
  elif [ "$(echo "$_audit_json" | jq -r '.supported')" != "true" ]; then
    echo "runtime evidence audit: WARN ($(echo "$_audit_json" | jq -r '.reason // "unsupported"'))"
  else
    _audit_count=$(echo "$_audit_json" | jq '.findings | length')
    _audit_errors=$(echo "$_audit_json" | jq '[.findings[] | select(.severity == "error")] | length')
    if [ "$_audit_rc" -eq 0 ] && [ "$_audit_count" -eq 0 ]; then
      echo "runtime evidence audit: PASS"
    elif [ "$_audit_errors" -gt 0 ]; then
      echo "runtime evidence audit: FAIL ($_audit_count finding(s), rc=$_audit_rc)"
    else
      echo "runtime evidence audit: WARN ($_audit_count finding(s))"
    fi
    echo "$_audit_json" | jq -r '.findings[] | "  - [\(.severity)] \(.bead_id): \(.code) — \(.message)"'
  fi
fi
```

## Output

Print a compact `Check | Status | Details` table (`PASS` / `WARN` / `FAIL` / `SKIP`), followed by a one-line summary (`All checks passed` or count of warnings/failures with recommended fix commands).
