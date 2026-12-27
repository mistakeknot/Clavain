#!/usr/bin/env python3
"""Count failed review receipts across heads; refuse before another seat starts."""
import argparse
import json
import fcntl
import os
import re
import stat
from pathlib import Path
import sys

import review_policy

from review_round_decision import REVIEW_ROLES, DecisionRefused, claim


HEAD = re.compile(r"[0-9a-f]{40}")
PR_FILE = re.compile(r"([1-9][0-9]*)-([0-9a-f]{40})(?:\.([2-9]|[1-9][0-9]+))?\.json")
# A round was used up only when the reviewer reached one of these.
VERDICTS = ("PASS", "PASS_WITH_NOTES", "PASS WITH NOTES", "FAIL", "BLOCK")
# Reviews a delegate_task launch may start. Protected work has no launch limit;
# the failed-round cap in check() covers every class.
LAUNCH_LIMITS = {"prototype": 1, "live": 2}
CHOICES = "Choose one: ship as is, park the work, or one more round (mk picks)."


class LaunchRefused(ValueError):
    """A delegate_task review that must not start; the text is shown to the caller."""


def fail_word(raw):
    """FAIL class from lib-verdict.sh; parity tested against its public reader."""
    return isinstance(raw, str) and re.match(r"^(FAIL|BLOCK)($|[\s:;.,(].*)", raw.strip(), re.I) is not None


def bound_head(row):
    return isinstance(row.get("head_sha"), str) and HEAD.fullmatch(row["head_sha"]) is not None


def eligible(row):
    route = row.get("resolved_route")
    profiles = [row.get("policy_profile"), route.get("policy_profile") if isinstance(route, dict) else None]
    return not (row.get("experimental") is True or row.get("gate_review_eligible") is False
                or row.get("experiment_arm") is not None
                or any(isinstance(p, str) and p.startswith("experiment-") for p in profiles))


def downgraded(row, source):
    name = PR_FILE.fullmatch(Path(source).name)
    findings = row.get("findings")
    return (name is not None and type(row.get("pr")) is int
            and int(name.group(1)) == row["pr"] and name.group(2) == row.get("head_sha")
            and row.get("verdict") == "PASS WITH NOTES" and row.get("block_downgraded") is True
            and fail_word(row.get("verdict_raw")) and row.get("findings_source") == "body"
            and type(row.get("findings_total")) is int and row["findings_total"] > 0
            and isinstance(findings, list) and len(findings) == row["findings_total"]
            and row.get("findings_truncated", False) is False
            and all(isinstance(f, dict) and f.get("severity") in ("P2", "P3")
                    and isinstance(f.get("class"), str) and bool(f["class"])
                    and isinstance(f.get("summary"), str) and bool(f["summary"])
                    and "file" in f and (f["file"] is None or isinstance(f["file"], str))
                    and "line" in f and (f["line"] is None or type(f["line"]) is int and f["line"] > 0)
                    for f in findings))


def routine_allowance(policy, rounds, current=None):
    """Total code-review rounds allowed for this bead under the trial, or None for the full cap.

    The full 3-fix-round + 1-confirm cap (counted on failed rounds) applies unless
    the review-by-risk trial is active, there is at least one cross-lab round on
    record, and every one of those rounds has a complete path list that classifies
    as routine. Then the allowance is 1 round in total (pass or fail), or 2 once a
    round found a high-severity issue. A round whose findings are not on record
    counts as high; a round with no paths, truncated paths or any ambiguity keeps
    the full cap.
    """
    if not review_policy.trial_active(policy):
        return None
    code = [seen for seen in rounds.values() if seen["code"]]
    if not code or any(seen["failed"] and not seen["code"] for seen in rounds.values()):
        return None  # a failed plan-review or validation round keeps the full cap
    paths = []
    if current is not None:
        if current.get("protected_modes") is not False or not current.get("paths"):
            return None
        paths.extend(current["paths"])
    for seen in code:
        if not seen["paths"] or seen["truncated"]:
            return None
        paths.extend(seen["paths"])
    if review_policy.decide(paths, policy)["action"] != "one-round":
        return None
    high = any(seen["high"] or not seen["findings"] for seen in code if seen["failed"])
    return 2 if high else 1


def read_history(bead, ledger, reviews, policy=None):
    """Failed rounds and every review round on record for a bead.

    Returns (failures, rounds, malformed, cancellation_off).
    """
    failures = set()
    malformed = 0
    rounds = {}
    evidence = {}
    veto = set()
    cancellation_off = False

    def pair(row):
        key = (row.get("dispatch_id"), row.get("attempt_id"))
        return key if all(isinstance(value, str) and value for value in key) else None

    def consider(row, source):
        if row.get("schema_version") != 1:
            return
        for field in ("bead_id", "role", "kind", "dispatch_id", "attempt_id", "verdict_class", "verdict"):
            if row.get(field) is not None and not isinstance(row[field], str):
                raise ValueError("invalid receipt field")
        role = row.get("role")
        if not isinstance(role, str) or row.get("bead_id") != bead or role not in REVIEW_ROLES:
            return
        if not eligible(row):
            return
        kind = row.get("kind")
        if kind == "dispatch-run-receipt":
            failed = row.get("verdict_class") == "FAIL"
        elif kind == "cross-lab-review-receipt":
            failed = row.get("verdict") in ("BLOCK", "FAIL")
        else:
            return
        if failed:
            # The PR receipt and run receipt describe the same attempt. Copies
            # also count once; older receipts without IDs use their source path.
            key = (row.get("dispatch_id"), row.get("attempt_id"))
            failures.add(key if all(key) else (source,))
        key = pair(row) or (source,)
        seen = rounds.setdefault(key, dict(paths=set(), recorded=set(), high=False, findings=False,
                                           truncated=False, failed=False, code=False, verdict=False,
                                           plan=False, keep=False))
        seen["failed"] |= failed
        seen["verdict"] |= row.get("verdict_class" if kind == "dispatch-run-receipt" else "verdict") in VERDICTS
        seen["code"] |= role == "cross-lab-review"
        seen["plan"] |= role == "plan-review"
        # Run receipts lack path/finding payloads; require a complete PR receipt
        # for the same attempt before using reduced review.
        if kind == "cross-lab-review-receipt":
            paths = row.get("changed_paths")
            # Positive evidence only; most receipts on record carry no mode flag.
            seen["keep"] |= (row.get("changed_paths_protected_modes") is True
                             or bool(row.get("changed_paths_truncated")))
            if isinstance(paths, list):
                # Kept even when the list is incomplete: one protected path is enough.
                seen["recorded"].update(p for p in paths if isinstance(p, str))
            if (not isinstance(paths, list) or not paths
                    or not all(isinstance(p, str) and p for p in paths)
                    or row.get("changed_paths_truncated")
                    or row.get("changed_paths_protected_modes") is not False):
                seen["truncated"] = True
            else:
                seen["paths"].update(paths)
            found = row.get("findings")
            total = row.get("findings_total")
            if (not isinstance(found, list) or (failed and not found)
                    or row.get("findings_source") in ("unknown", "conflict")
                    or (total is not None and (type(total) is not int or total != len(found)))
                    or row.get("findings_truncated")):
                seen["high"] = True
            else:
                seen["findings"] = True
                seen["high"] |= any(review_policy.is_high(
                    item.get("severity") if isinstance(item, dict) else None, policy or {}) for item in found)

    def consume(raw, source):
        nonlocal malformed, cancellation_off
        row = None
        try:
            row = json.loads(raw)
            if not isinstance(row, dict):
                raise ValueError("invalid receipt object")
            key = pair(row)
            if key:
                evidence.setdefault(key, []).append((row, source))
            consider(row, source)
        except (ValueError, RecursionError):
            malformed += 1
            if isinstance(row, dict) and pair(row) and isinstance(row.get("bead_id"), str):
                veto.add(pair(row))
            else:
                cancellation_off = True

    # A dangling link where history should be is unreadable history (exit
    # 26), never an empty one: exists() alone would silently drop it.
    if ledger.exists() or ledger.is_symlink():
        # Cooperate with _append_dispatch_run_receipt's exclusive flock. Hold
        # a shared lock for the whole read so a live append cannot be torn.
        fd = os.open(f"{ledger}.lock", os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            with ledger.open("rb") as stream:
                for n, line in enumerate(stream):
                    if line.strip():
                        consume(line, f"{ledger}:{n + 1}")
    if reviews.exists() or reviews.is_symlink():
        with os.scandir(reviews) as entries:
            directories = sorted(Path(entry.path) for entry in entries)
        for directory in directories:
            if directory.is_symlink():
                malformed += 1
                cancellation_off = True
                # A readable linked repository may contain the only record
                # of failed reviews. Keep baseline counting through it while
                # cancellation is off; an unreadable target is history error.
                if not directory.is_dir():
                    raise OSError("unreadable linked review directory")
            if not directory.is_dir():
                continue
            # Path.glob may swallow PermissionError and silently hide all
            # failures in a folder. Enumeration errors are history errors.
            with os.scandir(directory) as entries:
                paths = sorted(Path(entry.path) for entry in entries if entry.name.endswith(".json"))
            for path in paths:
                # Never follow a contradictory receipt through a link, or
                # silently omit a directory/FIFO where a receipt should be.
                if not stat.S_ISREG(path.lstat().st_mode):
                    malformed += 1
                    cancellation_off = True
                    continue
                consume(path.read_bytes(), str(path))
    if not cancellation_off:
        for key, records in evidence.items():
            if key not in failures or key in veto:
                continue
            rows = [row for row, _ in records]
            first = rows[0]
            if not all(type(row.get("schema_version")) is int and row["schema_version"] == 1
                       and row.get("bead_id") == bead and row.get("role") in REVIEW_ROLES
                       and row.get("role") == first.get("role") and bound_head(row)
                       and row["head_sha"] == first.get("head_sha") and eligible(row)
                       for row in rows):
                continue
            runs = [row for row in rows if row.get("kind") == "dispatch-run-receipt"]
            prs = [(row, source) for row, source in records if row.get("kind") == "cross-lab-review-receipt"]
            if (runs and prs and len(runs) + len(prs) == len(rows)
                    and all(row.get("verdict_class") == "FAIL" for row in runs)
                    and all(downgraded(row, source) for row, source in prs)):
                failures.remove(key)
    return failures, rounds, malformed, cancellation_off


def check(bead, ledger, reviews, head=None, check_only=False, role=None, current=None):
    try:
        policy = review_policy.load_policy()
    except Exception:
        policy = None
    if not review_policy.valid_policy(policy):
        print("dispatch: review policy config error; trial inactive, baseline applies", file=sys.stderr)
    failures, rounds, malformed, cancellation_off = read_history(bead, ledger, reviews, policy)
    if malformed:
        suffix = "s" if malformed != 1 else ""
        scope = "all attempts" if cancellation_off else "affected attempts"
        print(f"dispatch: skipped {malformed} malformed review history record{suffix}; cancellation is off for {scope}; counted only well-formed receipts", file=sys.stderr)
    allowance = routine_allowance(policy, rounds, current) if role == "cross-lab-review" and not malformed and not cancellation_off else None
    # The trial can only tighten admission; baseline cancellation and authority stay intact.
    trial_refused = allowance is not None and sum(seen["code"] for seen in rounds.values()) >= allowance
    if not trial_refused and len(failures) < 3:
        return 0
    try:
        if trial_refused:
            raise DecisionRefused("review-by-risk routine round limit reached")
        decision_id = claim(bead, head, len(failures), check_only=check_only, role=role)
    except DecisionRefused as error:
        print(f"dispatch: review round decision refused: {error}", file=sys.stderr)
    else:
        if check_only:
            return 0
        print(f"dispatch: accepting one extra review round for {bead} head {head} decision {decision_id}", file=sys.stderr)
        return 0
    directory = reviews / "round-limits"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    summary = directory / f"{bead}.md"
    body = (f"# Review round limit: {bead}\n\n"
            + ("Review-by-risk routine round limit reached. Escalate to the review authority; "
               "after a recorded decision, CLAVAIN_REVIEW_POLICY=off restores the baseline for one dispatch. "
               "The baseline failure cap and signed decision requirements still apply.\n\n" if trial_refused else "") +
            f"{len(failures)} failed review rounds recorded across all heads and review roles.\n"
            "PASS and neutral rounds do not reset this cumulative count.\n"
            "Another review round is refused. Choose one option and record the decision on the bead.\n\n"
            "1. Park the bead.\n"
            "2. Redesign on a frontier seat.\n"
            "3. Accept a stated limit (record the limit and its consequences).\n")
    try:
        # Exclusive create leaves exactly one summary even on concurrent refusal.
        fd = os.open(summary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if summary.is_symlink() or not summary.is_file():
            raise ValueError("invalid summary destination")
    else:
        with os.fdopen(fd, "w") as stream:
            stream.write(body)
    print(f"dispatch: refusing review for {bead}: {len(failures)} failed review rounds; summary: {summary}", file=sys.stderr)
    return 25


def launch_records(folder, bead):
    """This bead's launch records with their sequence numbers; all must be readable."""
    name = re.compile(re.escape(bead) + r"@([1-9][0-9]*)\.json")
    found = []
    with os.scandir(folder) as entries:
        matches = [(int(m.group(1)), Path(e.path)) for e in entries if (m := name.fullmatch(e.name))]
    for number, path in sorted(matches):
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError
            row = json.loads(path.read_bytes())
            if not (isinstance(row, dict) and row.get("kind") == "delegate-launch" and row.get("bead") == bead
                    and row.get("stage") in ("code", "plan")
                    and all(row.get(f) is None or isinstance(row[f], str)
                            for f in ("client_request_id", "approved", "replaces", "tool_call", "by", "named"))):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            raise LaunchRefused(f"unreadable launch record {path}; repair or remove it.") from None
        found.append((number, row))
    return found


def launch_ref(number, row):
    """How replaces= names a record: its request ID, or @<n> when it had none."""
    return row.get("client_request_id") or f"@{number}"


def recorded_keep(rounds):
    """True when the history on record shows a change that keeps full review."""
    paths = [path for seen in rounds.values() for path in sorted(seen["recorded"])]
    return (any(seen["keep"] for seen in rounds.values())
            or bool(paths) and review_policy.classify_paths(paths)[0] == "keep")


def admit_launch(bead, ledger, reviews, *, stage, review_class, declared_round,
                 client_request_id=None, replaces=None, approved=None, tool_call=None,
                 by=None, named=None):
    """Record one delegate_task review launch, or raise LaunchRefused.

    Class, round, approved and replaces are what the caller declares. They are
    recorded, not verified. tool_call comes from the host: two copies of the hook
    that see one launch pass the same value, and only the first records it.
    """
    if client_request_id and re.fullmatch(r"@[0-9]+", client_request_id):
        raise LaunchRefused(f"clientRequestId {client_request_id} is reserved: @<n> names a review "
                            "launched without one. Use another request ID.")
    # Read before locking: a large ledger takes seconds, and queued launches
    # must not run into the hook's timeout.
    failures, rounds, _, _ = read_history(bead, ledger, reviews)
    folder = reviews / "delegate-launches"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # count and record as one step
        numbered = launch_records(folder, bead)
        own = [row for _, row in numbered]
        refs = [(launch_ref(n, row), row) for n, row in numbered if row["stage"] == stage]
        same = [row for _, row in refs]
        unnamed = [ref for ref, row in refs if not row.get("client_request_id")]
        hint = f" Reviews launched without a request ID: replaces={', '.join(unnamed)}." if unnamed else ""
        # T3 returns the first run for a repeated request ID, so no new seat starts.
        if client_request_id and any(row.get("client_request_id") == client_request_id for row in same):
            return
        declared = {"class": review_class, "client_request_id": client_request_id, "replaces": replaces,
                    "declared_round": declared_round, "tool_call": tool_call}
        if tool_call and any(all(row.get(key) == value for key, value in declared.items()) for row in same):
            return
        if len(failures) >= 3:
            raise LaunchRefused(
                f"{len(failures)} failed review rounds are on record for {bead}. {CHOICES} "
                "One more round here needs the signed round decision, through scripts/dispatch.sh.")
        replaced = {row["replaces"] for row in same if row.get("replaces")}
        spent = None
        if replaces:
            target = [row for ref, row in refs if ref == replaces]
            if not target or target[0].get("replaces") or replaces in replaced:
                raise LaunchRefused(
                    f"replaces={replaces} must name a recorded {stage} review of {bead} that is not "
                    f"itself a replacement and has not been replaced. {CHOICES}{hint}")
        else:
            done = sum(ref not in replaced for ref, _ in refs)
            done += sum(seen[stage] and seen["verdict"] for seen in rounds.values())  # dispatched reviews
            protected = review_class == "protected" or recorded_keep(rounds)
            number = max(declared_round, done + 1)
            limit = None if protected else LAUNCH_LIMITS[review_class]
            if limit is not None and number > limit:
                over = f"this is {stage} review round {number} of {bead}; the {review_class} limit is {limit}."
                if not approved:
                    raise LaunchRefused(f'{over} {CHOICES} After mk picks another round, add approved="<where>".{hint}')
                if any(row.get("approved") == approved for row in own):
                    raise LaunchRefused(f"{over} That approved= choice was already used. {CHOICES}")
                spent = approved
        number = max((n for n, _ in numbered), default=0) + 1
        record = dict(kind="delegate-launch", bead=bead, stage=stage, **{"class": review_class},
                      client_request_id=client_request_id, approved=spent, replaces=replaces,
                      declared_round=declared_round, tool_call=tool_call, by=by, named=named)
        # Never leave a partial .json: check() would read it as damaged history.
        path = folder / f"{bead}@{number}.json"
        partial = folder / f"{bead}@{number}.json.tmp"
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
            json.dump(record, stream)
        os.replace(partial, path)


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("bead")
        parser.add_argument("ledger", type=Path)
        parser.add_argument("reviews", type=Path)
        parser.add_argument("--head")
        parser.add_argument("--role", choices=sorted(REVIEW_ROLES))
        parser.add_argument("--check-only", action="store_true", help="outer dispatch preflight; resolved child must claim")
        parser.add_argument("--current-paths", type=Path, help="raw Git path evidence for this PR review")
        args = parser.parse_args()
        current = json.loads(args.current_paths.read_text()) if args.current_paths else None
        sys.exit(check(args.bead, args.ledger, args.reviews, args.head, args.check_only, args.role, current))
    except (OSError, ValueError, TypeError, RecursionError):
        # No input bytes or exception text: receipts may contain private data.
        print("dispatch: cannot verify review round history or write summary (exit 26)", file=sys.stderr)
        sys.exit(26)
