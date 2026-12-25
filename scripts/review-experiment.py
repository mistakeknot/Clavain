#!/usr/bin/env python3
"""Register the launches of an experiment that asks reviewers to review practice changes.

hooks/review-launch-gate.py makes a real review start with a "Review:" line and
counts it. An experiment cannot add that line without telling its reviewers what
they are reading, and its launches are not review rounds. So a person registers
its launches here first, by request ID and exact task text:

  review-experiment.py register MANIFEST.json

  {"experiment": "<name>", "bead": "<id>",
   "launches": {"<clientRequestId>": "<task text file, inside the manifest's folder>"}}

Registering is the approval. It needs a terminal, where the person types the
number of launches, and it is refused inside an agent session. This stops the
ordinary command, not someone who sets out to fake a terminal or edit the state
files: every process of one account can do that.

The hook then admits those launches and no others, once each. Each is recorded
under launches/, outside the review receipts, and never counts as a review of
any bead. A registration cannot be changed. If a launch did not start, check
that first, then register a replacement with a new request ID and another
experiment name.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SHA = re.compile(r"[0-9a-f]{64}")
FIELDS = {"experiment", "bead", "launches"}
MAX_BYTES = 1024 * 1024
AGENT_VARIABLES = ("T3CODE_THREAD_ID", "BB_THREAD_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                   "CODEX_THREAD_ID", "CODEX_CI", "CODEX_SANDBOX", "ANTIGRAVITY_AGENT")


class ExperimentRefused(Exception):
    """Why this registration or launch cannot go ahead."""


def text_sha(text):
    """Hash of a task text; whitespace around the whole text does not count."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def is_review(text):
    """True when the first nonblank line starts with "Review:", in any letter case."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first.casefold().startswith("review:")


def matches(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def valid(row):
    """True for a complete registration: launches maps request IDs to task hashes."""
    return (isinstance(row, dict) and row.keys() == FIELDS | {"kind", "registered_at"}
            and row["kind"] == "review-experiment" and type(row["registered_at"]) is int
            and matches(row["experiment"], NAME) and matches(row["bead"], NAME)
            and isinstance(row["launches"], dict) and bool(row["launches"])
            and all(request and request == request.strip() and not re.fullmatch(r"@[0-9]+", request)
                    and matches(sha, SHA) for request, sha in row["launches"].items()))


def read_file(path):
    """Text of a regular file of at most MAX_BYTES; never follows a link or waits on a pipe."""
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"{path} is not a regular file")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{path} is too large")
    return data.decode("utf-8")


def real_folder(path):
    """True for a real folder, False when nothing is there; anything else is refused."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(mode):
        raise ExperimentRefused(f"{path} is not a real folder; repair or remove it.")
    return True


def make_folder(path):
    """Create a folder unless it is there; another launch may create it at the same moment."""
    if not real_folder(path):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        real_folder(path)


def registrations(folder):
    """Every registration, all readable, or ExperimentRefused."""
    rows = []
    for name in sorted(os.listdir(folder)) if real_folder(folder) else []:
        if not name.endswith(".json"):
            continue
        try:
            row = json.loads(read_file(folder / name))
            if not valid(row) or name != f"{row['experiment']}.json":
                raise ValueError
        except (OSError, ValueError, RecursionError):
            raise ExperimentRefused(f"unreadable experiment registration {folder / name}; repair or remove it.") from None
        rows.append(row)
    return rows


def encode(row):
    return json.dumps(row).encode("utf-8")


def write_new(path, data):
    """Write a complete file; FileExistsError if anything at all is at that path."""
    handle, partial = tempfile.mkstemp(dir=path.parent, prefix=".partial-")
    try:
        with open(handle, "wb") as stream:
            stream.write(data)
        os.link(partial, path)
    finally:
        os.unlink(partial)


def read_manifest(manifest):
    """The registration that this manifest and its task files describe."""
    given = json.loads(read_file(manifest))
    if not isinstance(given, dict) or given.keys() != FIELDS or not isinstance(given["launches"], dict):
        raise ExperimentRefused(f"the manifest needs exactly these fields: {', '.join(sorted(FIELDS))}.")
    home = manifest.parent.resolve()
    launches = {}
    for request, name in given["launches"].items():
        if not isinstance(name, str) or not (home / name).resolve().is_relative_to(home):
            raise ExperimentRefused(f"the task file for {request} is not inside the manifest's folder.")
        text = read_file(home / name)
        if not text.strip() or is_review(text):
            raise ExperimentRefused(f"the task for {request} is empty or is a real review (it starts with Review:).")
        launches[request] = text_sha(text)
    row = dict(given, kind="review-experiment", launches=launches, registered_at=int(time.time()))
    if not valid(row):
        raise ExperimentRefused("the experiment name, bead or a request ID is missing or wrong.")
    return row


def approve(row):
    """Have a person at a terminal approve exactly these launches, or raise ExperimentRefused."""
    if any(os.environ.get(name) for name in AGENT_VARIABLES):
        raise ExperimentRefused("an agent session cannot register an experiment; "
                                "ask the operator to run this command in their own terminal.")
    total = len(row["launches"])
    try:
        with open("/dev/tty", "rb+", buffering=0) as terminal:
            terminal.write(f"Experiment {row['experiment']} for {row['bead']} would launch {total} practice reviews.\n"
                           f"Type {total} to approve them: ".encode())
            answer = terminal.readline(80)
    except OSError:
        raise ExperimentRefused("registering needs a terminal where a person can approve it.") from None
    if answer.strip() != str(total).encode():
        raise ExperimentRefused("not approved; nothing was registered.")


def register(manifest, folder):
    row = read_manifest(manifest)
    data = encode(row)
    if len(data) > MAX_BYTES:  # read_file would refuse it, and with it every experiment
        raise ExperimentRefused("the registration would be too large; split the experiment.")
    approve(row)
    make_folder(folder)
    with open(os.open(folder / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        taken = {request for other in registrations(folder) for request in other["launches"]} & row["launches"].keys()
        if taken:
            raise ExperimentRefused(f"already registered: {', '.join(sorted(taken))}.")
        try:
            write_new(folder / f"{row['experiment']}.json", data)
        except FileExistsError:
            raise ExperimentRefused("an experiment with this name is already registered; use another name.") from None
    return row


def admit(task, request, folder, tool_call=None):
    """Use up a registered launch and return True; False when nothing registers this request ID.

    Each request ID works once. T3 treats a repeated ID as the same run only within
    one session, and the hook cannot see which session is asking. A second copy of
    the hook that sees the same tool_call is not a second launch.
    """
    if not isinstance(task, str) or not isinstance(request, str) or is_review(task):
        return False
    row = next((row for row in registrations(folder) if request in row["launches"]), None)
    if row is None:
        return False
    if text_sha(task) != row["launches"][request]:
        raise ExperimentRefused(f"the task text does not match what experiment {row['experiment']} registered for {request}.")
    records = folder / "launches"
    make_folder(records)
    record = records / f"{hashlib.sha256(request.encode('utf-8')).hexdigest()}.json"
    try:
        write_new(record,
                  encode(dict(kind="experiment-launch", experiment=row["experiment"], bead=row["bead"],
                              client_request_id=request, task_sha256=row["launches"][request],
                              experimental=True, gate_review_eligible=False, admitted_at=int(time.time()),
                              tool_call=tool_call)))
    except FileExistsError:
        if tool_call and recorded_call(record) == tool_call:
            return True
        raise ExperimentRefused(f"experiment {row['experiment']} already used {request}. Check whether that launch "
                                "started before asking for a replacement.") from None
    return True


def recorded_call(path):
    """The tool call that a launch record names, or None when it can't be read."""
    try:
        row = json.loads(read_file(path))
    except (OSError, ValueError, RecursionError):
        return None
    return row.get("tool_call") if isinstance(row, dict) else None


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
    except (ExperimentRefused, OSError, ValueError, RecursionError) as error:
        sys.exit(f"refused: {error}")
    print(f"registered {row['experiment']}: {len(row['launches'])} launches for {row['bead']}")


if __name__ == "__main__":
    main()
