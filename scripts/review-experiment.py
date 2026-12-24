#!/usr/bin/env python3
"""Register the launches of an experiment that asks reviewers to review practice changes.

hooks/review-launch-gate.py makes a real review start with a "Review:" line and
counts it. An experiment cannot add that line without telling its reviewers what
they are reading, and its launches are not review rounds. So its launches are
registered here first, by request ID and exact task text:

  review-experiment.py register MANIFEST.json

  {"experiment": "<name>", "bead": "<id>", "approved": "<where mk approved it>",
   "launches": {"<clientRequestId>": "<task text file, relative to the manifest>"}}

The hook then admits those launches and no others. Each is recorded under
launches/, outside the review receipts, and never counts as a review of any bead.
`approved` is what the caller declares: it is recorded, not verified. A
registration cannot be changed; register further launches under another name.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FIELDS = {"experiment", "bead", "approved", "launches"}


class ExperimentRefused(Exception):
    """Why this registration or launch cannot go ahead."""


def text_sha(text):
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def first_line(text):
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid(row):
    """True for a complete registration: launches maps request IDs to task hashes."""
    return (isinstance(row, dict) and FIELDS <= row.keys()
            and matches(row["experiment"], NAME) and matches(row["bead"], NAME)
            and isinstance(row["approved"], str) and bool(row["approved"].strip())
            and isinstance(row["launches"], dict) and bool(row["launches"])
            and all(request.strip() and not re.fullmatch(r"@[0-9]+", request)
                    and matches(sha, re.compile(r"[0-9a-f]{64}"))
                    for request, sha in row["launches"].items()))


def registrations(folder):
    """Every registration, all readable, or ExperimentRefused."""
    rows = []
    for name in sorted(os.listdir(folder)) if folder.is_dir() else []:
        if not name.endswith(".json"):
            continue
        try:
            row = json.loads((folder / name).read_bytes())
            if not valid(row) or row.get("kind") != "review-experiment" or name != f"{row['experiment']}.json":
                raise ValueError
        except (OSError, ValueError, RecursionError):
            raise ExperimentRefused(f"unreadable experiment registration {folder / name}; repair or remove it.") from None
        rows.append(row)
    return rows


def write_new(path, row):
    """Write a complete file that did not exist, or raise FileExistsError."""
    partial = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
            json.dump(row, stream)
        os.link(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def register(manifest, folder):
    given = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(given, dict) or given.keys() != FIELDS or not isinstance(given["launches"], dict):
        raise ExperimentRefused(f"the manifest needs exactly these fields: {', '.join(sorted(FIELDS))}.")
    launches = {}
    for request, name in given["launches"].items():
        text = (manifest.parent / name).read_text(encoding="utf-8")
        if not text.strip() or first_line(text).startswith("Review:"):
            raise ExperimentRefused(f"the task for {request} is empty or is a real review (it starts with Review:).")
        launches[request] = text_sha(text)
    row = dict(given, kind="review-experiment", launches=launches, registered_at=int(time.time()))
    if not valid(row):
        raise ExperimentRefused("the experiment name, bead, approved text or a request ID is missing or wrong.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(os.open(folder / ".lock", os.O_RDWR | os.O_CREAT, 0o600), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        taken = {request for other in registrations(folder) for request in other["launches"]} & launches.keys()
        if taken:
            raise ExperimentRefused(f"already registered: {', '.join(sorted(taken))}.")
        write_new(folder / f"{row['experiment']}.json", row)
    return row


def admit(task, request, folder):
    """Record a registered launch and return True; False when nothing registers this request ID."""
    if not isinstance(task, str) or not isinstance(request, str) or first_line(task).startswith("Review:"):
        return False
    row = next((row for row in registrations(folder) if request in row["launches"]), None)
    if row is None:
        return False
    if text_sha(task) != row["launches"][request]:
        raise ExperimentRefused(f"the task text does not match what experiment {row['experiment']} registered for {request}.")
    records = folder / "launches"
    records.mkdir(mode=0o700, exist_ok=True)
    try:
        write_new(records / f"{text_sha(request)}.json",
                  dict(kind="experiment-launch", experiment=row["experiment"], bead=row["bead"],
                       client_request_id=request, task_sha256=row["launches"][request],
                       experimental=True, gate_review_eligible=False, admitted_at=int(time.time())))
    except FileExistsError:
        pass  # T3 returns the first run for a repeated request ID, so nothing new starts
    return True


def default_folder():
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "clavain"
    return Path(os.environ.get("CLAVAIN_REVIEW_EXPERIMENT_DIR") or state / "review-experiments")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["register"])
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        row = register(args.manifest, default_folder())
    except FileExistsError:
        sys.exit("refused: an experiment with this name is already registered; use another name.")
    except (ExperimentRefused, OSError, ValueError, TypeError, RecursionError) as error:
        sys.exit(f"refused: {error}")
    print(f"registered {row['experiment']}: {len(row['launches'])} launches for {row['bead']}")


if __name__ == "__main__":
    main()
