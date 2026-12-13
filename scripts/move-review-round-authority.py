#!/usr/bin/env python3
"""Operator upgrade. Stop review dispatches and decision writers before moving authority."""
import argparse
from collections import Counter
import ctypes
import hmac
import json
import os
from pathlib import Path
import stat
import sys

from review_round_decision import (DecisionRefused, KEY_NAME, authority_path, check_directory,
                                   mac, secure_read, validate)


def rename_exclusive(source, target):
    # POSIX rename can replace even an existing empty directory. Ask the
    # kernel to enforce no replacement at the instant of each rename.
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(target)
    if sys.platform == "darwin":
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise DecisionRefused("exclusive rename unavailable on this host")
    if result:
        raise OSError(ctypes.get_errno(), "exclusive rename failed")


def present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def read_file(path, *, key=False):
    # A writable alias left in the old state tree would defeat the move.
    if path.lstat().st_nlink != 1:
        raise DecisionRefused("linked authority file")
    return secure_read(path, key=key)


class MoveRefused(ValueError):
    """Counts with fixed labels suitable for the operator's report."""

    def __init__(self, problems):
        super().__init__(", ".join(f"{kind}: {count}" for kind, count in sorted(problems.items())))


def problem_kind(exc):
    if isinstance(exc, DecisionRefused):
        return str(exc)  # Only fixed messages from our validation checks.
    if isinstance(exc, OSError):
        return f"filesystem error {exc.errno}"
    if isinstance(exc, ValueError):
        return "invalid decision data"
    return "invalid authority data or path"


def inventory(tree, key_path):
    key = read_file(key_path, key=True) if present(key_path) else None
    if key == b"":
        raise DecisionRefused("empty decision key")
    entries = {}
    if not present(tree):
        return entries
    problems = Counter()

    def inspect(path):
        relative = path.relative_to(tree)
        # A case-insensitive volume can serve the same decision under either spelling.
        suffix = path.suffix.lower()
        if stat.S_ISDIR(path.lstat().st_mode):
            if suffix in (".consumed", ".json") or path.name.lower() == ".writer.lock":
                raise DecisionRefused("expected a regular authority file")
            entries[relative] = "other"
            inspect_directory(path)
            return
        if path.parent == tree and path.name.lower() == "archive":
            raise DecisionRefused("expected an archive directory")
        raw = read_file(path)
        if suffix == ".json":
            data = json.loads(raw)
            validate(data)
            if (key is None or not hmac.compare_digest(data["mac"], mac(data, key))
                    or (path.parent == tree and path.name != data["bead"] + ".json")):
                raise DecisionRefused("invalid signed decision")
        elif suffix == ".consumed" and raw:
            raise DecisionRefused("invalid consumption marker")

        if relative.parts[0].lower() == "archive":
            entries[relative] = "archived"
        elif suffix == ".json":
            entries[relative] = "decision"
        elif suffix == ".consumed":
            entries[relative] = "marker"
        else:
            entries[relative] = "other"

    def inspect_directory(directory):
        check_directory(directory)
        for path in directory.iterdir():
            try:
                inspect(path)
            except (OSError, ValueError, RuntimeError) as exc:
                problems[problem_kind(exc)] += 1

    inspect_directory(tree)
    if problems:
        raise MoveRefused(problems)
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviews-dir", required=True, type=Path, help="old review receipt directory")
    parser.add_argument("--dry-run", action="store_true", help="show the renames and entry counts")
    args = parser.parse_args()
    folder = authority_path()
    reviews = args.reviews_dir.absolute()
    old_key = folder.parent / "clavain" / KEY_NAME
    old_tree = reviews / "round-limits/decisions"
    key, tree = folder / KEY_NAME, folder / "decisions"
    # Move the tree as a unit, then install the key. A retry can finish if
    # the first rename succeeded but the second did not.
    pairs = [(old_tree, tree), (old_key, key)]
    try:
        for directory in (folder.parent.parent, folder.parent, old_key.parent,
                          reviews, old_tree.parent, folder):
            if directory.resolve() != directory:
                raise DecisionRefused("linked directory in migration path")
            if present(directory):
                check_directory(directory)
        moves = [(src, dst) for src, dst in pairs if present(src)]
        collisions = sum(present(dst) for _, dst in moves)
        if collisions:
            raise MoveRefused({"destination already exists": collisions})
        entries = inventory(old_tree if present(old_tree) else tree, old_key if present(old_key) else key)
        if not moves:
            print("Nothing to do.")
            return 0
        if not args.dry_run:
            folder.mkdir(mode=0o700, exist_ok=True)
            check_directory(folder)
            for src, dst in moves:
                rename_exclusive(src, dst)
            after = inventory(tree, key)
            changed = sum(entries.get(p) != after.get(p) for p in entries.keys() | after.keys())
            if changed:
                raise MoveRefused({"authority inventory changed": changed})

        for src, dst in moves:
            print(f"{ascii(str(src))} -> {ascii(str(dst))}")
        counts = Counter(entries.values())
        print(f"Decision files: {counts['decision']}, consumed markers: {counts['marker']}, "
              f"archived files: {counts['archived']}, other entries: {counts['other']}.")
        if not args.dry_run:
            print(f"Verified signed decisions and {counts['marker']} consumed markers.")
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        # pathlib before Python 3.13 reports symlink loops as RuntimeError.
        # Only our own fixed messages and OS error numbers are safe to show.
        reason = str(exc) if isinstance(exc, MoveRefused) else f"{problem_kind(exc)}: 1"
        print(f"Move refused: {reason}. Current locations:", file=sys.stderr)
        for src, dst in pairs:
            for path in (src, dst):
                try:
                    if present(path):
                        print(ascii(str(path)), file=sys.stderr)
                except OSError:
                    print(f"Cannot inspect {ascii(str(path))}", file=sys.stderr)
        return 26


if __name__ == "__main__":
    sys.exit(main())
