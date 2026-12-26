# Release checklist

Steps that follow a Clavain release. Tagging and publishing stay with the
release owner; this list covers what happens after publish.

## After publish

1. **Instruction-contract check.** On each machine that runs Clavain, run the
   check against every host instruction file that carries the managed block:

   ```bash
   CLAVAIN_SELECTED_ROOT=<installPath> \
     scripts/check-instruction-contract.sh --host claude --file ~/.claude/CLAUDE.md
   ```

   It prints one JSON object and exits 0 when current, 1 when drifted (the
   `drift` list names `version`, `policy-hash`, `block-content`, `no-receipt` or
   `file-missing`), 2 on usage or runtime errors. The policy hash is compared,
   not only the version.

   If it reports drift, message the instruction-file steward with the new
   version so they open the resync PR.

2. **Skills link.** Codex and other hosts may read Clavain's skills through
   `~/.agents/skills/clavain`. `claude plugin update` doesn't touch that link.
   Only a link into a versioned plugin folder needs a change. Leave an ordinary
   folder, or a link into a source checkout, alone.

   ```bash
   link=~/.agents/skills/clavain
   readlink "$link"                       # note this old target for the undo
   ln -s <installPath>/skills "$link.new"
   python3 -c 'import os,sys; os.replace(*sys.argv[1:])' "$link.new" "$link"
   readlink "$link"
   ```

   The `python3` line replaces the link in one step, on Linux and macOS. To undo,
   repeat the last three commands with the old target. If the link was never
   moved, leave it alone.

3. **Mac peer (advisory).** Offer mk a Mac pull script, a fast-forward pull of
   dotfiles plus the plugin refresh, for the Mac peer. It is an offer only; the
   Mac catches up on its own schedule if mk declines.
