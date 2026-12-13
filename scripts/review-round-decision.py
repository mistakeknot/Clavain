#!/usr/bin/env python3
"""Authority writer for a single review-round decision; never creates keys."""
import argparse
import fcntl
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import stat
import tempfile
import uuid
from urllib.parse import quote

from review_round_decision import (REVIEW_ROLES, authority_path, check_directory, consumed_marker,
                                   key_bytes, mac, secure_read, validate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviews-dir", type=Path, required=True,
                        help="receipt directory, accepted for compatibility; decisions use the account authority folder")
    parser.add_argument("--bead", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--accepted-failures", type=int, required=True)
    parser.add_argument("--ruling", required=True)
    parser.add_argument("--role", choices=sorted(REVIEW_ROLES), help="limit this decision to one review role")
    args = parser.parse_args()
    data = dict(schema_version=1, decision_id=str(uuid.uuid4()), bead=args.bead,
                head=args.head, accepted_failures=args.accepted_failures, authority="vizier",
                ruling=args.ruling, decided_at=datetime.now(timezone.utc).isoformat(), mac="0" * 64)
    if args.role is not None:
        data["role"] = args.role
    validate(data)
    key = key_bytes()
    data["mac"] = mac(data, key)
    directory = authority_path() / "decisions"
    directory.mkdir(mode=0o700, exist_ok=True)
    check_directory(directory)
    # Cooperating writers serialize the existence check and rename. The
    # destination appears only after the complete temporary file is flushed.
    lock_fd = os.open(directory / ".writer.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        destination = directory / f"{args.bead}.json"
        archived = None
        if os.path.lexists(destination):
            old = json.loads(secure_read(destination))
            validate(old)
            if old["bead"] != args.bead or not hmac.compare_digest(old["mac"], mac(old, key)):
                raise ValueError("invalid prior decision")
            if secure_read(consumed_marker(directory, old["decision_id"])) != b"":
                raise ValueError("invalid consumption marker")
            archive = directory / "archive"
            archive.mkdir(mode=0o700, exist_ok=True)
            info = archive.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("unsafe archive directory")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            stem = f"{args.bead}.{quote(old['ruling'], safe='')}"
            suffix = f".{stamp}.json"
            limit = os.pathconf(archive, "PC_NAME_MAX")
            if len(stem) + len(suffix) > limit:
                digest = hashlib.sha256(stem.encode()).hexdigest()
                stem = stem[:limit - len(suffix) - len(digest) - 1] + "." + digest
            archived = archive / (stem + suffix)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=directory, prefix=".decision-",
                                             suffix=".tmp", delete=False) as stream:
                temporary = stream.name
                json.dump(data, stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            if archived is not None:
                # Preserve the exact inode without overwriting an archive or
                # removing the active name before its replacement is ready.
                os.link(destination, archived, follow_symlinks=False)
            os.replace(temporary, destination)
        finally:
            if temporary is not None and os.path.lexists(temporary):
                os.unlink(temporary)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError):
        print("cannot write review round decision; check arguments, destination and authority key", file=sys.stderr)
        sys.exit(26)
