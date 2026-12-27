# Multi-Agent File Coordination & Conflict Recovery

Give each agent its own worktree where you can; then nothing here is needed. When agents share one checkout, coordinate file ownership with **reserve → work → release** so concurrent edits never silently overwrite each other.

## Commands (`ic coordination`)

Fill in the first two lines, and run the first four again for each file and in every new shell. They follow a link to its real file, work out which repository that belongs to (a nested repository is its own), and move to its root, because `ic` uses the nearest store (`.clavain/intercore.db`) in or above the current folder:

```bash
file=""   # full path of the file you will edit
me=""     # your own thread or session ID; a subagent adds its own name
if [ -L "$file" ]; then file=$(readlink -f "$file"); fi; dir=$(dirname "$file"); repo=$(git -C "$dir" rev-parse --show-toplevel)
pattern=${file:+$(git -C "$dir" rev-parse --show-prefix)$(basename "$file")}; cd "$repo"
ic coordination check   --scope="$repo" --pattern="$pattern" --exclude-owner="$me"
ic coordination reserve --owner="$me" --scope="$repo" --pattern="$pattern" --exclusive --ttl=900 --reason="<bead>: <task>"   # prints the ID
ic coordination list    --scope="$repo" --active --json   # with owner, reason and expires_at (Unix time)
ic coordination release <id>                              # one reservation
ic coordination release --owner="$me" --scope="$repo"     # all of yours in this repository
```

**Don't write scope or pattern by hand.** `ic` compares the text: `src/main.py`, `./src/main.py` and `/full/path/src/main.py` count as three different files, and three agents can hold all of them at once. The same goes for a repository named in two ways, or a nested repository's file reserved from the outer one.
- **Owner:** one ID per agent, never shared.
- **Folders:** end `file` in `/src/*`; the folder's name alone covers nothing in it. `src/*` covers only the files directly in `src/`. `**` is not recursive, so reserve each file or folder level that you will edit.
- **Time limit:** always give `--ttl`. Without it, a reservation never expires.

`reserve` and `check` fail with a non-zero exit code when someone else holds the files, and also when they reject the input, such as a very long pattern. Either way you hold nothing: don't edit. For a new file in a new folder, create the folder first. Nothing enforces a reservation: no hook checks it on edit or commit. It works only if every agent asks first.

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
