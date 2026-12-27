# Multi-Agent File Coordination & Conflict Recovery

Give each agent its own worktree where you can; then nothing here is needed. When agents share one checkout, coordinate file ownership with **reserve → work → release** so concurrent edits never silently overwrite each other.

## Commands (`ic coordination`)

Run the first line again in every new shell. It sets both names and moves to the checkout's root, because `ic` uses the nearest store (`.clavain/intercore.db`) in or above the current folder:

```bash
repo=$(git rev-parse --show-toplevel); me="<your thread or session ID>"; cd "$repo"
ic coordination check   --scope="$repo" --pattern=src/main.py --exclude-owner="$me"
ic coordination reserve --owner="$me" --scope="$repo" --pattern=src/main.py --exclusive --ttl=900 --reason="<bead>: <task>"   # prints the ID
ic coordination list    --scope="$repo" --active --json   # with owner, reason and expires_at (Unix time)
ic coordination release <id>                              # one reservation
ic coordination release --owner="$me" --scope="$repo"     # all of yours in this checkout
```

**Write each path one way, or it protects nothing.** `ic` compares the text: `src/main.py`, `./src/main.py` and `/full/path/src/main.py` count as three different files, and three agents can hold all of them at once.
- **Pattern:** relative to the checkout's root, as `git ls-files -z` gives it (without `-z`, Git quotes names with accents). No leading `./`, no absolute path.
- **Scope:** exactly what `git rev-parse --show-toplevel` prints. `.`, a trailing slash or a path through a link counts as another checkout.
- **Owner:** one ID per agent, never shared.
- **Folders:** `src/*` covers only the files directly in `src/`. `**` is not recursive, so reserve each file or folder level that you will edit.
- **Time limit:** always give `--ttl`. Without it, a reservation never expires.

`reserve` and `check` fail with a non-zero exit code when someone else holds the files, and also when they reject the input, such as a very long pattern. Either way you hold nothing: don't edit. Nothing enforces a reservation: no hook checks it on edit or commit. It works only if every agent asks first.

## Best Practices

- **Reserve narrowly:** Target the specific files you will edit.
- **Short time limits:** `--ttl=900` (15 minutes) is a good start; extend only while you are editing.
- **Release right after commit:** Do not rely on Stop hooks as primary release.
- **Include bead + reason:** Helps the others decide whether to wait or ask.

## 5-Step Conflict Recovery Ladder

Applies when `check` or `reserve` reports a conflict:

1. **Check status (`ic coordination list --scope="$repo" --active --json`):** Note `owner`, `reason` and `expires_at`.
2. **Work elsewhere:** Edit unreserved files first while the other agent finishes. Release anything you hold and no longer need.
3. **Ask the holder:** Message their thread or session, if you can reach it, with the files and a concrete reason.
4. **Wait for expiry:** If it expires in less than 5 minutes, wait rather than interrupting the holder. Stale reservations auto-clean.
5. **Escalate to the user:** If the holder is unresponsive and work is blocked, report agent name, file, and reason to the user. Never run `git commit --no-verify` without explicit user approval.
