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
   folder, or a link into a source checkout, alone. Give the new `skills`
   folder as the last argument:

   ```bash
   python3 - ~/.agents/skills/clavain <installPath>/skills <<'PY'
   import os, sys
   link, new = sys.argv[1:]
   old = os.readlink(link)  # stops here if it is an ordinary folder
   old = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(link)), old))
   if not os.path.isabs(new) or not os.path.isfile(new + "/using-clavain/SKILL.md"):
       sys.exit("not the full path of a Clavain skills folder: " + new)
   os.symlink(new, link + ".new")  # stops here if one was left behind
   print("was", old, flush=True)  # printed first, so that a cut-off run still shows it
   os.replace(link + ".new", link)
   print("now", os.readlink(link))
   PY
   ```

   It replaces the link in one step, or stops and leaves it alone. Note the old
   target it prints. To undo, run it again with that target. If it stops because
   `clavain.new` exists, an earlier try was cut off: check that `clavain.new` is
   a link, remove only that link, and run it again.

3. **Mac peer (advisory).** Offer mk a Mac pull script, a fast-forward pull of
   dotfiles plus the plugin refresh, for the Mac peer. It is an offer only; the
   Mac catches up on its own schedule if mk declines.
