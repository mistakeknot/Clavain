# Multi-Agent File Coordination & Conflict Recovery

When multiple agents edit the same repository concurrently, coordinate file ownership with **reserve → work → release** so concurrent edits never silently overwrite each other.

## Two Supported Interfaces

### 1. Intercore CLI (`ic coordination`)
```bash
ic coordination check --scope=<repo> --pattern=<glob> --exclude-owner=<me>
ic coordination reserve --owner=<me> --scope=<repo> --pattern=<glob> --exclusive --ttl=900 --reason="<bead>: <task>"
ic coordination list --scope=<repo> --active
ic coordination release --owner=<me> --scope=<repo>
```

### 2. Interlock MCP Tools (when Interlock / Intermute is active)

Prerequisites: register with `/interlock:join` and verify Intermute health via `/interlock:status`.

| Tool | Purpose |
|---|---|
| `check_conflicts` | Inspect active reservations & collision cards keyed by bead ID |
| `reserve_files` | Reserve specific file patterns before editing (default TTL: 15 min) |
| `my_reservations` | List reservations you currently hold |
| `release_files` | Release specific patterns immediately after commit |
| `release_all` | Release all active reservations |
| `list_agents` | List registered agents in the project |
| `send_message` / `fetch_inbox` | Coordinate directly with peer agents |
| `request_release` / `negotiate_release` | Request release with reason, urgency, and optional `wait_seconds` |
| `respond_to_release` | Release immediately or defer with ETA |

## Best Practices

- **Reserve narrowly:** Target the specific files you will edit, not broad globs like `src/**`.
- **Short TTLs:** Default 15 minutes; extend only when actively editing.
- **Release right after commit:** Do not rely on Stop hooks as primary release.
- **Include bead + reason:** Helps peer agents decide whether to wait or negotiate.

## 5-Step Conflict Recovery Ladder

Applies when `reserve_files` returns `409`, a `PreToolUse:Edit` hook warns of a reservation, or a pre-commit hook rejects a commit:

1. **Check status (`check_conflicts`):** Record holder name/ID, reason, `active_bead_id`/`thread_id`, suggested action, and `expires_at`.
2. **Work elsewhere:** Edit unreserved files first while the other agent finishes. Check `my_reservations` for mutual-release opportunities.
3. **Negotiate release (`negotiate_release`):** Provide file pattern and concrete reason. Reserve `urgency='urgent'` for genuine critical blockers; optionally set `wait_seconds=120` for blocking negotiation.
4. **Wait for expiry:** If `expires_at` is `< 5 minutes` away, wait rather than interrupting the holder. Stale reservations auto-clean.
5. **Escalate to the user:** If the holder is unresponsive and work is blocked, report agent name, file, and reason to the user. Never run `git commit --no-verify` without explicit user approval.
