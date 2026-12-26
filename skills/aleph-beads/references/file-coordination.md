# Multi-Agent File Coordination & Conflict Recovery

When multiple agents edit the same repository concurrently, coordinate file ownership with **reserve → work → release** so concurrent edits never silently overwrite each other.

## Commands (`ic coordination`)

```bash
ic coordination check --scope=<repo> --pattern=<glob> --exclude-owner=<me>
ic coordination reserve --owner=<me> --scope=<repo> --pattern=<glob> --exclusive --ttl=900 --reason="<bead>: <task>"
ic coordination list --scope=<repo> --active --json   # with owner, reason and expires_at (Unix time)
ic coordination release --owner=<me> --scope=<repo>
```

Use the absolute path of the checkout as `<repo>`, so that everyone working there meets the same reservations. `reserve` and `check` fail with a non-zero exit code when someone else holds the files.

## Best Practices

- **Reserve narrowly:** Target the specific files you will edit, not broad globs like `src/**`.
- **Short TTLs:** Default 15 minutes; extend only when actively editing.
- **Release right after commit:** Do not rely on Stop hooks as primary release.
- **Include bead + reason:** Helps the others decide whether to wait or ask.

## 5-Step Conflict Recovery Ladder

Applies when `check` or `reserve` reports a conflict, or a pre-commit hook rejects a commit:

1. **Check status (`ic coordination list --scope=<repo> --active --json`):** Note `owner`, `reason` and `expires_at`.
2. **Work elsewhere:** Edit unreserved files first while the other agent finishes. Release anything you hold and no longer need.
3. **Ask the holder:** Message their thread or session, if you can reach it, with the files and a concrete reason.
4. **Wait for expiry:** If it expires in less than 5 minutes, wait rather than interrupting the holder. Stale reservations auto-clean.
5. **Escalate to the user:** If the holder is unresponsive and work is blocked, report agent name, file, and reason to the user. Never run `git commit --no-verify` without explicit user approval.
