#!/usr/bin/env -S python3 -IB
"""Read-only review, coordination and escape metrics for a rolling UTC window.

Use trusted gate roots and complete, independently collected streams. Seals
detect damage, not forgery. Events and escapes are JSON objects, arrays or
JSONL. Supply [] for an observed empty census. Each accepted event attests
independent acceptance of the specified revision. With no merge ledger, rates
measure affected accepted outcomes per severity band. Tier 1 acceptance needs
a matching passing receipt. Tier 2 needs a passing latest verification. Use the
gate's numeric repo IDs, lowercase work keys, full commit SHAs, UTC times and
family names (or automated for the Tier 2 reviewer). Include tree_sha in
events when available. Denials and tier bindings outlive the window. Event
safety refusals block acceptance, but review counts and rates use only sealed
gate evidence because events can repeat the same review across stages.

For prospective comparisons, assign the same opaque prospective_match_id to
one baseline and one comparable candidate before observing their outcomes.
The collector owns matching by task class and risk. Untagged historical rows
support an observational baseline only. Eligibility measures evidence only.
A separate human-ratified policy PR is always required.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from itertools import combinations
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from types import SimpleNamespace
from typing import NamedTuple

# Isolated mode excludes the script directory. Use the installed gate's
# read-only validators, never its admission, merge or transition commands.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import clavain_review_gate as gate
finally:
    sys.path.pop(0)


TIERS = ("TIER_1", "TIER_2")
STAGES = ("queue", "preflight", "build", "verify", "rework", "human_wait")
PASS = ("PASS", "PASS WITH NOTES")
BAD_DATA = (ValueError, KeyError, TypeError, OverflowError, RecursionError)
REPO = re.compile("[1-9][0-9]*")
STREAM_LIMIT = 16 * 1024 * 1024
GATE_LIMIT = 1024 * 1024


class Event(NamedTuple):
    key: tuple
    stamp: datetime
    stage: str
    seconds: float
    human: bool
    outcome: str
    match: str | None
    producer: str
    reviewer: str
    verdict: str
    tree: str | None


def check(condition):
    if not condition:
        raise ValueError("invalid evidence")


def ratio(n, d):
    return n / d if d and n is not None else None


def bounded_read(path, limit):
    """Check the opened file and bound the read even if it grows after fstat."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_size <= limit)
        with os.fdopen(fd, "rb", closefd=False) as file:
            data = file.read(limit + 1)
        check(len(data) == info.st_size)
        return data
    finally:
        os.close(fd)


class GatePath(type(Path())):
    """Keep gate.load_admission's validators, bounding its read_json on derived paths."""

    def read_bytes(self):
        return bounded_read(self, GATE_LIMIT)


def read_admission(commit, aid, now):
    args = SimpleNamespace(repo_id=commit.parent.name, tree_sha=None, work_key=None)
    a = gate.load_admission(args, GatePath(commit), aid)
    issued, expires = gate.utc(a["issued_utc"]), gate.utc(a["expires_utc"])
    check(issued <= now and issued < expires <= issued + timedelta(minutes=120))
    check(gate.SHA.fullmatch(a["base_sha"]) and a["tier"] in TIERS)
    check(all(gate.DIGEST.fullmatch(a[k]) for k in ("policy_sha256", "tier_sha256", "quota_sha256")))
    status = a["status"]
    check(("consumed_utc" in a) == (status in ("consumed", "completed")))
    check(("receipt_sha256" in a) == (status == "completed"))
    if status == "consumed":
        check(gate.utc(a["consumed_utc"]) <= now)
    return a


def validate_receipt(a, r, now):
    """A denial marker can precede the consumed -> completed transition."""
    check(a["status"] in ("consumed", "completed"))
    gate.verify(r, "receipt_sha256")
    if a["status"] == "completed":
        check(r["receipt_sha256"] == a["receipt_sha256"])
    check(all(r[k] == a[k] for k in gate.RECEIPT_FIELDS))
    gate.verify_observed(a, r["observed_family"], r["observed_model"])
    check(r["verdict"] in gate.VERDICTS)
    recorded = gate.utc(r["recorded_utc"])
    expires = gate.utc(a["expires_utc"])
    check(gate.utc(a["consumed_utc"]) <= recorded <= now)
    check(r.get("expired_before_receipt", False) is (recorded >= expires))
    check(recorded < expires or r["verdict"] in gate.NEGATIVE)
    # Discard all free text and model-specific fields at the trust boundary.
    review = {k: r[k] for k in ("repo_id", "work_key", "head_sha", "tree_sha", "producer_family",
                                "reviewer_family", "verdict")}
    review["tier"] = a["tier"]
    review["recorded_utc"] = recorded
    return review


def read_pair(commit, a, now):
    path = GatePath(commit) / "receipts" / (a["admission_id"] + ".json")
    status = a["status"]
    if status != "completed":
        check(not gate.present(path))
        if status == "issued" and gate.utc(a["expires_utc"]) <= now:
            status = "expired"
        return a["state_sha256"], gate.utc(a["issued_utc"]), status, None
    review = validate_receipt(a, gate.read_json(path), now)
    return a["state_sha256"], review["recorded_utc"], status, review


class GateEvidence:
    """Repository-scoped Gate and event bindings, independent of cohort dates."""

    def __init__(self):
        self.trees = defaultdict(set)
        self.work = defaultdict(set)
        self.tree_heads = defaultdict(set)
        self.work_heads = defaultdict(set)
        self.head_tiers = defaultdict(set)
        self.tree_tiers = defaultdict(set)
        self.denied_heads = set()
        self.denied_trees = set()
        self.refused_heads = set()
        self.refused_trees = set()
        self.refused_work = set()

    def bind(self, repo, work, head, tier, tree):
        commit = (repo, head)
        self.head_tiers[commit].add(tier)
        if tree is not None:
            self.trees[commit].add((repo, tree))
            self.tree_heads[repo, tree].add(commit)
            self.tree_tiers[repo, tree].add(tier)
        if work is not None:
            self.work[commit].add((repo, work))
            self.work_heads[repo, work].add(commit)

    def deny(self, review):
        # Receipts and markers have already matched their bound admission.
        commit = (review["repo_id"], review["head_sha"])
        if review["verdict"] == "SAFETY_REFUSAL":
            self.refused_heads.add(commit)
        else:
            self.denied_heads.add(commit)

    def bind_events(self, events):
        for event in events:
            self.bind(*event.key, event.tree)
            # Ordinary stage failures can be superseded by fresh verification.
            if event.verdict == "SAFETY_REFUSAL":
                self.refused_heads.add((event.key[0], event.key[2]))

    def tier_conflicts(self):
        """Return conflicting commits, including historical and Gate-only ones."""
        return {head for head, tiers in self.head_tiers.items()
                if len(tiers) > 1 or len(self.trees[head]) > 1
                or any(len(self.tree_tiers[t]) > 1 for t in self.trees[head])}

    def close(self):
        """Reach a fixed point, traversing each alias once per denial rule."""
        def spread(heads, *links):
            pending = list(heads)
            while pending:
                head = pending.pop()
                for forward, reverse, reached in links:
                    for alias in forward.get(head, ()):
                        if alias in reached:
                            continue
                        reached.add(alias)
                        for other in reverse[alias]:
                            if other not in heads:
                                heads.add(other)
                                pending.append(other)

        spread(self.refused_heads, (self.trees, self.tree_heads, self.refused_trees),
               (self.work, self.work_heads, self.refused_work))
        # FAIL and UNKNOWN block the same content, but allow a new tree for the work.
        self.denied_heads.update(self.refused_heads)
        spread(self.denied_heads, (self.trees, self.tree_heads, self.denied_trees))

    def denied(self, key):
        return (key[0], key[2]) in self.denied_heads


def directories(parent, pattern):
    check(gate.directory_exists(parent))
    for path in sorted(parent.iterdir()):
        check(pattern.fullmatch(path.name) and gate.directory_exists(path))
        yield path


def marker_paths(root):
    """Yield the receipt field bound by each marker location, including pending writes."""
    for group, field, pattern in (("commits", "head_sha", gate.SHA),
                                  ("trees", "tree_sha", gate.SHA),
                                  ("work_keys", "work_key", gate.WORK_KEY)):
        if not gate.directory_exists(root / group):
            continue
        for repo in directories(root / group, REPO):
            for leaf in repo.iterdir():
                check(gate.directory_exists(leaf))
                if group == "commits" and leaf.name == ".pending-refusals":
                    for path in leaf.iterdir():
                        check(path.suffix == ".json" and gate.DIGEST.fullmatch(path.stem))
                        yield path, repo.name, "admission_id", path.stem
                    continue
                check(pattern.fullmatch(leaf.name))
                for name in ("safety_refusal.json", "negative.json"):
                    if name == "negative.json" and group != "trees":
                        continue
                    if gate.present(leaf / name):
                        yield leaf / name, repo.name, field, leaf.name


def read_state(roots, start, now):
    records = {}
    evidence = GateEvidence()
    residuals = {}
    errors = 0
    available = False
    for root in sorted(set(map(Path, roots))):
        admissions = {}
        try:
            check(gate.directory_exists(root))
            for repo in directories(root / "commits", REPO):
                for commit in sorted(repo.iterdir()):
                    if commit.name == ".pending-refusals":
                        continue
                    check(gate.SHA.fullmatch(commit.name) and gate.directory_exists(commit))
                    names = set()
                    for folder in (commit / "admissions", commit / "receipts"):
                        check(gate.directory_exists(folder))
                        names.update(p.name for p in folder.iterdir() if p.name.endswith(".json"))
                    for name in sorted(names):
                        try:
                            aid = name[:-5]
                            check(gate.DIGEST.fullmatch(aid))
                            a = read_admission(commit, aid, now)
                            admissions[aid] = a
                            evidence.bind(a["repo_id"], a["work_key"], a["head_sha"],
                                          a["tier"], a["tree_sha"])
                            item = read_pair(commit, a, now)
                            if item[3] and item[3]["verdict"] in gate.NEGATIVE:
                                evidence.deny(item[3])
                            if records.setdefault(aid, item) != item:
                                records[aid] = None  # conflicting snapshots
                                errors += 1
                        except (OSError, *BAD_DATA):
                            errors += 1
            available = True
            for path, repo, field, value in marker_paths(root):
                try:
                    r = gate.read_json(GatePath(path))
                    aid = r["admission_id"]
                    a = admissions[aid]
                    review = validate_receipt(a, r, now)
                    check(r["repo_id"] == repo and r[field] == value)
                    allowed = ("FAIL", "UNKNOWN") if path.name == "negative.json" else ("SAFETY_REFUSAL",)
                    check(r["verdict"] in allowed)
                    evidence.deny(review)
                    if a["status"] != "completed" or not records.get(aid):
                        # A sealed negative is binding even without final publication.
                        # Count one interruption per admission, never one per copy.
                        if aid not in residuals:
                            errors += 1
                            residuals[aid] = review
                except (OSError, *BAD_DATA):
                    errors += 1
        except (OSError, *BAD_DATA):
            errors += 1

    statuses, reviews = Counter(), []
    for aid, item in records.items():
        if item is None:
            continue
        _, stamp, status, review = item
        if stamp >= start:
            statuses[status] += 1
            if review and aid not in residuals:
                reviews.append(review)
    reviews.extend(r for r in residuals.values() if r["recorded_utc"] >= start)
    state = ("partial" if errors else "observed") if available else (
        "unavailable" if roots else "missing")
    return state, errors, statuses, reviews, evidence


def review_metrics(statuses, reviews):
    counts = Counter(r["verdict"] for r in reviews)
    rounds = Counter()
    accepted = set()
    for r in reviews:
        if r["work_key"] is not None:
            key = (r["repo_id"], r["work_key"])
            rounds[key] += 1
            if r["verdict"] in PASS:
                accepted.add(key)
    return dict(verdict_counts={v: counts[v] for v in gate.VERDICTS},
                expired_prelaunch_zero_call=statuses["expired"],
                active_dangling_admissions=statuses["issued"] + statuses["consumed"],
                total_reviews=len(reviews), accepted_reviewed_outcomes=len(accepted),
                failed_or_unresolved_reviewed_outcomes=len(rounds) - len(accepted),
                rounds_per_accepted_outcome=ratio(sum(rounds[k] for k in accepted), len(accepted)))


def review_matrix(reviews):
    # Inclusion-exclusion counts a pair sharing both head and work only once.
    # Group by verdict and route first so repeated reviews don't cost O(n²).
    groups = defaultdict(Counter)
    totals = defaultdict(Counter)
    comparisons, disagreements = Counter(), Counter()
    for r in reviews:
        pair = (r["producer_family"], r["reviewer_family"])
        repo, head, work = r["repo_id"], r["head_sha"], r["work_key"]
        verdict = r["verdict"]
        totals[pair][verdict] += 1
        groups["head", repo, head][pair, verdict] += 1
        if work is not None:
            groups["work", repo, work][pair, verdict] += 1
            groups["both", repo, head, work][pair, verdict] += 1
    for key, group in groups.items():
        for ((a, va), na), ((b, vb), nb) in combinations(group.items(), 2):
            if a[1] == b[1]:
                continue
            weight = na * nb * (-1 if key[0] == "both" else 1)
            for pair in (a, b):
                comparisons[pair] += weight
                if va != vb:
                    disagreements[pair] += weight
    result = []
    for pair, counts in sorted(totals.items()):
        n = sum(counts.values())
        result.append(dict(producer_family=pair[0], reviewer_family=pair[1], total_reviews=n,
                           fail_catch_rate=counts["FAIL"] / n, unknown_rate=counts["UNKNOWN"] / n,
                           safety_refusal_rate=counts["SAFETY_REFUSAL"] / n,
                           comparisons=comparisons[pair], disagreements=disagreements[pair],
                           disagreement_rate=ratio(disagreements[pair], comparisons[pair])))
    return result


def decode(text):
    return json.loads(text, object_pairs_hook=gate.unique, parse_constant=reject_constant)


def reject_constant(_):
    raise ValueError("nonfinite number")


def rows(path):
    text = bounded_read(path, STREAM_LIMIT).decode("utf-8").strip()
    check(text)
    try:
        value = decode(text)
    except json.JSONDecodeError:
        for line in text.splitlines():
            if line.strip():
                yield decode(line)
    else:
        yield from value if isinstance(value, list) else [value]


def stream(path, kind, start, now):
    """Reject a damaged stream as a whole. A partial census biases rates."""
    if path is None:
        return None, "missing"
    events = kind == "events"
    result = set()
    tiers = {}
    try:
        for row in rows(Path(path)):
            check(isinstance(row, dict))
            repo, work, tier = row["repo_id"], row["work_key"], row["tier"]
            if type(repo) is int:
                repo = str(repo)
            head = row["head_sha" if events else "merged_head_sha"]
            check(REPO.fullmatch(repo) and gate.WORK_KEY.fullmatch(work))
            check(gate.SHA.fullmatch(head) and tier in TIERS)
            key = (repo, work, head, tier)
            stamp = gate.utc(row["observed_utc" if events else "discovered_utc"])
            check(stamp <= now)
            if events:
                # A single stream cannot relabel a commit across aliases or windows.
                check(tiers.setdefault((repo, head), tier) == tier)
                stage, seconds = row["stage"], row["duration_seconds"]
                intervention, outcome = row["human_intervention"], row["outcome"]
                match = row.get("prospective_match_id")
                check(match is None or gate.WORK_KEY.fullmatch(match))
                check(stage in STAGES and type(seconds) in (int, float))
                check(math.isfinite(seconds) and 0 <= seconds <= timedelta.max.total_seconds())
                check(type(intervention) is bool and outcome in ("accepted", "failed", "unresolved"))
                check(row["producer_family"] in gate.MODELS)
                check(row["reviewer_family"] in gate.MODELS or
                      (tier == "TIER_2" and row["reviewer_family"] == "automated"))
                check(row["verdict"] in gate.VERDICTS)
                tree = row.get("tree_sha")
                check(tree is None or gate.SHA.fullmatch(tree))
                fact = Event(key, stamp, stage, float(seconds) or 0.0, intervention, outcome, match,
                             row["producer_family"], row["reviewer_family"], row["verdict"], tree)
            else:
                check(row["severity"] in ("P0", "P1", "P2", "P3"))
                check(row["escape_kind"] in ("revert", "hotfix", "incident", "post_merge_bug"))
                fact = (key, row["severity"] in ("P0", "P1"), stamp)
            if start is None or stamp >= start:
                result.add(fact)
        return result, "observed"
    except OSError:
        return None, "unavailable"
    except BAD_DATA:
        return None, "invalid"


def stage_stats(samples):
    if not samples:
        return dict(total_seconds=None, p50_seconds=None, p95_seconds=None)
    values = sorted(samples)

    def percentile(p):
        # Linear interpolation at (n-1)*p, including singleton observations.
        i, fraction = divmod((len(values) - 1) * p, 100)
        return values[i] + (values[i + 1] - values[i]) * fraction / 100 if fraction else values[i]

    return dict(total_seconds=math.fsum(values), p50_seconds=percentile(50),
                p95_seconds=percentile(95))


class DuplicateMatch(ValueError):
    pass


def match_arms(matches):
    arms = defaultdict(dict)
    for key, match in matches.items():
        if match is not None:
            if key[3] in arms[match]:
                raise DuplicateMatch
            arms[match][key[3]] = key
    return arms


def coordination(events):
    stages = defaultdict(list)
    interventions = 0
    latest, matches = {}, {}
    commit_latest, observations = {}, {}
    for event in events or ():
        key, stamp, outcome = event.key, event.stamp, event.outcome
        head = (key[0], key[2])
        claim = (outcome, event.verdict)
        check(observations.setdefault((head, stamp), claim) == claim)
        if head not in commit_latest or stamp > commit_latest[head][0]:
            commit_latest[head] = (stamp, outcome)
        stages[event.stage].append(event.seconds)
        interventions += event.human
        if outcome == "accepted":
            check(event.verdict in PASS and event.producer != event.reviewer)
        if event.match is not None:
            check(matches.setdefault(key, event.match) == event.match)
        if key not in latest or stamp > latest[key][0]:
            latest[key] = (stamp, outcome)
    # Repeated stages for one key are one sample. A second key is ambiguous
    # even if it subsequently failed or dropped out of the accepted cohort.
    match_arms(matches)
    accepted = {}
    seen_work, seen_heads = set(), set()
    for key, (_, outcome) in latest.items():
        if outcome == "accepted":
            # Neither a renamed work item nor a second revision is a new sample.
            head = (key[0], key[2])
            check(commit_latest[head][1] == "accepted")
            check(key[:2] not in seen_work and head not in seen_heads)
            seen_work.add(key[:2])
            seen_heads.add(head)
            accepted[key] = matches.get(key)
    n = len(accepted) if events is not None else None
    return accepted, dict(
        stage_cycle_times={"T_" + stage: stage_stats(stages[stage]) for stage in STAGES},
        accepted_outcomes=n,
        failed_or_unresolved_outcomes=len(latest) - n if n is not None else None,
        human_interventions_total=interventions if n is not None else None,
        human_interventions_per_accepted_outcome=ratio(interventions, n))


def verified_acceptances(accepted, events, reviews, evidence):
    """Anchor Tier 1 to sealed evidence and Tier 2 to the latest verification."""
    passed = {}
    for r in reviews:
        key = (r["repo_id"], r["work_key"], r["head_sha"], r["tier"])
        if r["verdict"] in PASS:
            claim = (r["producer_family"], r["reviewer_family"], r["verdict"])
            recorded = r["recorded_utc"]
            passed[key, claim] = min(passed.get((key, claim), recorded), recorded)
    verified, invalid, latest = {}, set(), {}
    last_negative = {}
    for event in events or ():
        key = event.key
        head = (key[0], key[2])
        if event.outcome != "accepted" or event.verdict in gate.NEGATIVE:
            last_negative[head] = max(last_negative.get(head, event.stamp), event.stamp)
        if key not in accepted:
            continue
        if key[3] == "TIER_2":
            if event.stage == "verify" and (key not in latest or event.stamp > latest[key].stamp):
                latest[key] = event
        elif event.outcome == "accepted":
            claim = (event.producer, event.reviewer, event.verdict)
            recorded = passed.get((key, claim))
            if recorded is None:
                invalid.add(key)
            else:
                stamp = max(recorded, event.stamp)
                verified[key] = min(verified.get(key, stamp), stamp)
    for key, event in latest.items():
        # coordination already requires independent PASS on every accepted stage.
        head = (key[0], key[2])
        if event.outcome == "accepted" and (head not in last_negative or event.stamp > last_negative[head]):
            verified[key] = event.stamp
    return {key: stamp for key, stamp in verified.items()
            if key not in invalid and not evidence.denied(key)}


def escape_metrics(accepted, escapes, observed):
    counts = Counter(key[3] for key in accepted)
    affected = Counter((key[3], severe) for key, severe in escapes or ())
    result = {}
    for tier in TIERS:
        n = counts[tier] if observed else None
        row = dict(accepted_samples=n)
        for severity, severe in (("p0_p1", True), ("p2_p3", False)):
            value = affected[tier, severe] if escapes is not None else None
            row[severity + "_count"] = value
            row[severity + "_rate"] = ratio(value, n)
        result[tier] = row
    return result


def comparison(accepted, escapes, minimum, reasons):
    """Compare exactly matched prospective pairs and the full observed cohort."""
    arms = match_arms(accepted)
    paired = {key for arm in arms.values() if len(arm) == len(TIERS) for key in arm.values()}
    if len(paired) < 2 * minimum:
        reasons.append("insufficient_matched_prospective_pairs")
    if escapes is not None:
        severe = {key for key, high in escapes if high}
        minor = {key for key, high in escapes if not high}
        for cohort, prefix in ((set(accepted), ""), (paired, "matched_")):
            n = Counter(k[3] for k in cohort)
            for band, affected in (("p0_p1", severe), ("p2_p3", minor), ("total", severe | minor)):
                bad = Counter(k[3] for k in cohort & affected)
                if bad["TIER_2"] * n["TIER_1"] > bad["TIER_1"] * n["TIER_2"]:
                    reasons.append(prefix + band + "_regression")
    return len(paired) // 2


def report(state_dirs=(), events_json=None, escapes_json=None, window_days=14,
           min_prospective_samples=20, *, now=None):
    check(type(window_days) is int and 1 <= window_days <= 365)
    check(type(min_prospective_samples) is int and min_prospective_samples > 0)
    if now is None:
        now = datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    now = now.astimezone(timezone.utc)
    start = now - timedelta(days=window_days)
    state_status, errors, statuses, reviews, evidence = read_state(state_dirs, start, now)
    available = state_status in ("observed", "partial")
    all_events, event_status = stream(events_json, "events", None, now)
    evidence.bind_events(all_events or ())
    conflicts = evidence.tier_conflicts()
    evidence.close()
    events = None if all_events is None else {e for e in all_events if e.stamp >= start}
    discoveries, escape_status = stream(escapes_json, "escapes", start, now)
    duplicate = False
    try:
        accepted, overhead = coordination(events)
    except ValueError as exc:
        duplicate = isinstance(exc, DuplicateMatch)
        events, event_status = None, "invalid"
        accepted, overhead = coordination(None)

    sources = dict(state=state_status, events=event_status, escapes=escape_status)
    errors += sum(s == "invalid" for s in sources.values())
    reasons = [name + "_" + status for name, status in sources.items() if status != "observed"]
    if duplicate:
        reasons.append("duplicate_prospective_match_id")
    if not reviews:
        reasons.append("no_verified_reviews")
    if conflicts:
        errors += len(conflicts)
        reasons.append("gate_tier_or_tree_conflict")
    verified = verified_acceptances(accepted, events, reviews, evidence)
    if conflicts:
        verified = {key: stamp for key, stamp in verified.items() if (key[0], key[2]) not in conflicts}
    unverified = len(verified) != len(accepted)
    if unverified:
        reasons.append("unverified_acceptances")
    if discoveries is not None and events is not None:
        unmatched = {key for key, _, stamp in discoveries
                     if key not in accepted or (key in verified and stamp < verified[key])}
        if unmatched:
            errors += len(unmatched)
            reasons.append("unmatched_escapes")
    if errors:
        reasons.append("integrity_errors")
    comparable = state_status == "observed" and events is not None and not errors and not unverified
    escapes = None
    if comparable and discoveries is not None:
        escapes = {(key, severe) for key, severe, _ in discoveries}
    rates = escape_metrics(accepted, escapes, events is not None)
    for tier in TIERS:
        if (rates[tier]["accepted_samples"] or 0) < min_prospective_samples:
            reasons.append("insufficient_" + tier.lower() + "_samples")
    baseline = not reasons
    pairs = None
    if comparable:
        pairs = comparison(accepted, escapes, min_prospective_samples, reasons)
    return dict(
        window_days=window_days, min_prospective_samples=min_prospective_samples,
        streams=sources, integrity_errors=errors if any((state_dirs, events_json, escapes_json)) else None,
        review_health=review_metrics(statuses, reviews) if available else None,
        review_matrix=review_matrix(reviews) if available else None,
        **overhead, defect_escape_rate_by_tier=rates,
        matched_prospective_pairs=pairs,
        signal_maturity="S0" if not baseline else "S1" if reasons else "S2",
        tier_2_code_expansion_gate=dict(eligible=not reasons, reasons=reasons,
                                        separate_ratified_policy_pr_required=True))


def markdown(data):
    """Render only the already aggregated report. No raw inputs or identifiers."""
    def show(value):
        if value is None:
            return "unknown"
        if isinstance(value, float):
            return f"{value:.6g}"
        return str(value)

    def table(rows, columns):
        yield "| " + " | ".join(columns) + " |"
        yield "| " + " | ".join(["---"] * len(columns)) + " |"
        for row in rows:
            yield "| " + " | ".join(show(row[k]) for k in columns) + " |"
        yield ""

    decision = data["tier_2_code_expansion_gate"]
    lines = ["# Fleet telemetry", "", f"Signal maturity **{data['signal_maturity']}**",
             "", "## Tier 2 code expansion", "",
             "Evidence eligible **" + ("yes" if decision["eligible"] else "no") + "**",
             "A separate ratified policy PR is always required.", ""]
    lines.extend("- " + reason for reason in decision["reasons"])
    lines.extend(["", "## Coordination", ""])
    for key in ("window_days", "min_prospective_samples", "matched_prospective_pairs",
                "integrity_errors", "accepted_outcomes", "failed_or_unresolved_outcomes",
                "human_interventions_total", "human_interventions_per_accepted_outcome"):
        lines.append(f"- {key} = {show(data[key])}")
    for name, status in data["streams"].items():
        lines.append(f"- {name} = {status}")
    for section, label in (("stage_cycle_times", "stage"), ("defect_escape_rate_by_tier", "tier")):
        lines.extend(["", "## " + section.replace("_", " ").capitalize(), ""])
        rows = [{label: key, **stats} for key, stats in data[section].items()]
        lines.extend(table(rows, rows[0].keys()))
    lines.extend(["## Review health", ""])
    health = data["review_health"]
    if health is None:
        lines.append("unknown")
    else:
        for key, value in health.items():
            if key != "verdict_counts":
                lines.append(f"- {key} = {show(value)}")
        for label, n in health["verdict_counts"].items():
            lines.append(f"- {label} = {n}")
    lines.extend(["", "## Review matrix", ""])
    matrix = data["review_matrix"]
    if matrix:
        lines.extend(table(matrix, matrix[0].keys()))
    else:
        lines.append("unknown" if matrix is None else "No reviews observed.")
    return "\n".join(lines)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. See --help.\n")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    cmd = parser.add_subparsers(required=True).add_parser("report", allow_abbrev=False,
                                                          description=__doc__)
    cmd.add_argument("--state-dir", dest="state_dirs", type=Path, action="append", default=[])
    cmd.add_argument("--events-json", type=Path)
    cmd.add_argument("--escapes-json", type=Path)
    cmd.add_argument("--window-days", type=int, default=14)
    cmd.add_argument("--min-prospective-samples", type=int, default=20)
    fmt = cmd.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="JSON (default)")
    fmt.add_argument("--markdown", action="store_true")
    args = vars(parser.parse_args(argv))
    as_markdown = args.pop("markdown")
    args.pop("json")
    if not 1 <= args["window_days"] <= 365 or args["min_prospective_samples"] < 1:
        parser.error("bounds")
    data = report(**args)
    print(markdown(data) if as_markdown else json.dumps(data, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
