#!/usr/bin/env python3
"""Elench Prospective Baseline Collector & R7/Escape/Token/Pre-Review Join Engine.

Implements Milestone 2 Track A for Sylveste · Elench · Lead (Beads mk-dtb2x.2,
mk-dtb2x.2.1, mk-dtb2x.4):
  - Half-open [window_start_utc, window_end_utc) merged-PR cohort filtering &
    exact linear-interpolation lead-time percentiles (p50, p95, total).
  - Join 1 (mk-dtb2x.2.1): dispatch_id -> sealed cross-lab review receipts
    scoped strictly to (repo_id, head_sha) in the merged cohort, quantifying
    repeat reviews on the same head, post-block reviewed commits, and exact
    r7_undercount_delta.
  - Join 2 (mk-dtb2x.2.1): post-merge escaped defects (P0..P3) strictly where
    merged_head_sha is in cohort AND discovered_utc >= pr.merged_at.
  - Token & weighted cost accounting (mk-dtb2x.2.1 + mk-dtb2x.4): honest
    Codex weighting verification status and explicit unknown-token denominators
    (never zero-filled).
  - Prospective pre-review A/B summary (mk-dtb2x.4): matched-pair grouping by
    prospective_match_id with fail-closed rejection of any pre_review claiming
    counts_as_tier1_review == True.
  - Retrospective guard: cohort_mode != "prospective" forces
    baseline_ready_for_trial = False.
  - Review-evidence guard: merged PRs with no matched Tier 1 review attempt force
    baseline_ready_for_trial = False, so missing receipts never read as READY.
  - Input format: config/elench-baseline-input.schema.json. Every record is checked
    before any is used, and one that does not fit stops the run with a ValueError.
    So the code below reads fields directly and never guesses at a value.
    Review records carry no dates, so the caller must supply only reviews that
    finished before the window closed. A review of a commit that its PR no longer
    lists must name the PR: then it is reported. Without a number it looks like a
    review of some other PR and is left out, or, if another PR still lists that
    commit, as a review of that PR.
  - Input order: readiness never depends on it, and a report with no integrity
    errors is the same for any order of the input records. Review order comes only
    from round_index.

Pure Python stdlib + jsonschema (Draft202012Validator). Zero network calls.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from typing import Any, Iterable, Sequence

import jsonschema

BASELINE_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "elench-baseline.schema.json"
)
INPUT_SCHEMA_PATH = BASELINE_SCHEMA_PATH.with_name("elench-baseline-input.schema.json")

COHORT_MODES = frozenset({"prospective", "retrospective_observational_only"})
TIER1_REVIEW_ROLES = frozenset({
    "tier1_review",
    "tier1_reviewer",
    "review",
    "counted_review",
    "cross-lab-review",  # Written by scripts/lib-review-receipt.sh.
})
PRE_REVIEW_ROLES = frozenset({"pre_review", "uncounted_pre_review"})
NON_REVIEW_ROLES = frozenset({"specialist", "author", "shadow"})
BLOCKING_VERDICTS = frozenset({
    "block",
    "blocked",
    "fail",
    "failed",
    "changes_requested",
    "request_changes",
    "send_back_fix",
    "reject",
    "rejected",
})
EXPLICIT_NON_CODEX_PROVIDERS = frozenset({
    "claude",
    "anthropic",
    "google",
    "google_neon",
    "neon",
    "kimi",
    "moonshot",
})

_CACHED_SCHEMA: dict[str, Any] | None = None
_CACHED_VALIDATOR: jsonschema.Draft202012Validator | None = None


def load_baseline_schema(schema_path: Path | None = None) -> dict[str, Any]:
    """Load and return the Draft 2020-12 baseline JSON schema."""
    global _CACHED_SCHEMA
    if schema_path is None:
        if _CACHED_SCHEMA is None:
            _CACHED_SCHEMA = json.loads(
                BASELINE_SCHEMA_PATH.read_text(encoding="utf-8")
            )
        return _CACHED_SCHEMA
    return json.loads(Path(schema_path).read_text(encoding="utf-8"))


def get_baseline_validator(
    schema_path: Path | None = None,
) -> jsonschema.Draft202012Validator:
    """Return a Draft202012Validator compiled for baseline_schema.json."""
    global _CACHED_VALIDATOR
    if schema_path is None:
        if _CACHED_VALIDATOR is None:
            schema = load_baseline_schema()
            jsonschema.Draft202012Validator.check_schema(schema)
            _CACHED_VALIDATOR = jsonschema.Draft202012Validator(schema)
        return _CACHED_VALIDATOR
    schema = load_baseline_schema(schema_path)
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def validate_baseline_artifact(
    payload: dict[str, Any], *, schema_path: Path | None = None
) -> None:
    """Validate a BaselineCohortT0 or BaselineReport fail-closed."""
    validator = get_baseline_validator(schema_path)
    validator.validate(payload)


def parse_utc(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp ending in 'Z'."""
    if not isinstance(ts, str) or not ts.endswith("Z"):
        raise ValueError(f"Non-UTC timestamp: {ts!r}")
    return datetime.fromisoformat(ts[:-1] + "+00:00").astimezone(timezone.utc)


def linear_percentile(sorted_values: Sequence[float], p: float) -> float | None:
    """Exact linear-interpolation percentile matching elench_metrics.py."""
    if not sorted_values:
        return None
    if not (0.0 <= p <= 100.0):
        raise ValueError(f"Percentile out of range [0, 100]: {p}")
    if len(sorted_values) == 1:
        return round(float(sorted_values[0]), 6)
    pos = (len(sorted_values) - 1) * (p / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(float(sorted_values[lo]), 6)
    frac = pos - lo
    interp = sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac
    return round(float(interp), 6)


def _add_reason(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def _is_utc_time(value: Any) -> bool:
    if isinstance(value, str):
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    return True


def _input_validator() -> Any:
    """Return the input-format validator, stricter than plain JSON Schema on numbers.

    JSON Schema calls 1.0 an integer and lets NaN pass every range.
    """
    schema = json.loads(INPUT_SCHEMA_PATH.read_text(encoding="utf-8"))
    base = jsonschema.Draft202012Validator
    base.check_schema(schema)
    types = base.TYPE_CHECKER.redefine_many({
        "integer": lambda _checker, value: type(value) is int,
        "number": lambda _checker, value: type(value) is int
        or (type(value) is float and math.isfinite(value)),
    })
    formats = jsonschema.FormatChecker(formats=())
    formats.checks("utc-time", raises=ValueError)(_is_utc_time)
    strict = jsonschema.validators.extend(base, type_checker=types)
    return strict(schema, format_checker=formats)


def _describe(error: jsonschema.ValidationError, schema_path: Path) -> str:
    """Say where an input breaks its format, without quoting the input."""
    place = "".join(
        f"[{part}]" if isinstance(part, int) else f".{part}"
        for part in error.absolute_path
    ).lstrip(".")
    # These two messages hold only field names. Others would quote the record.
    detail = (
        error.message
        if error.validator in ("required", "additionalProperties")
        else f"breaks the {error.validator!r} rule"
    )
    return f"{place or 'top level'}: {detail} (see {schema_path.name})"


def _check_input(records: dict[str, Any]) -> None:
    """Raise ValueError, naming the place, unless every record fits the input format."""
    error = next(iter(_input_validator().iter_errors(records)), None)
    if error is not None:
        raise ValueError(_describe(error, INPUT_SCHEMA_PATH))
    for index, pr in enumerate(records["merged_prs"]):
        # A list cut short would hide commits this PR shares with another.
        if pr["headRefOid"] not in {commit["oid"] for commit in pr["commits"]}:
            raise ValueError(f"merged_prs[{index}].commits: headRefOid is not listed")


def _record_key(rec: dict[str, Any]) -> tuple[int, str]:
    """Dispatch IDs are only unique within a repository."""
    return rec["repo_id"], rec["dispatch_id"]


def _role_kind(rec: dict[str, Any]) -> str:
    """Tier 1 review, pre-review or other; names of one kind mean the same."""
    if rec["role"] in TIER1_REVIEW_ROLES:
        return "tier1"
    return "pre_review" if rec["role"] in PRE_REVIEW_ROLES else "other"


def _gate_eligible(rec: dict[str, Any]) -> bool:
    """False for experiment evidence, which is never an ordinary review.

    Same rule as _review_receipt_gate_eligible in scripts/lib-review-receipt.sh;
    a test runs both on the same records.
    """
    route = rec.get("resolved_route")
    if route is not None and not isinstance(route, dict):
        return False
    profiles = (
        rec.get("policy_profile"),
        route.get("policy_profile") if isinstance(route, dict) else None,
    )
    return not (
        rec.get("experimental") is True
        or rec.get("gate_review_eligible") is False
        or rec.get("experiment_arm") is not None
        or any(isinstance(p, str) and p.startswith("experiment-") for p in profiles)
    )


def _split_review_records(
    dispatches: list[dict[str, Any]], receipts: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (review dispatches, review receipts, other dispatches).

    Runs before any record is matched to a PR, so a record that is not a review can
    neither count as one nor block readiness. If either half of a review is
    experiment evidence, both halves are dropped. Pre-review runs stay either way:
    they are the trial being measured and are never counted as reviews.
    """
    experiment_keys = {
        _record_key(rec) for rec in (*dispatches, *receipts) if not _gate_eligible(rec)
    }

    others = [rec for rec in dispatches if rec["role"] in NON_REVIEW_ROLES]
    reviews = [
        rec
        for rec in dispatches
        if rec["role"] in PRE_REVIEW_ROLES
        or (rec["role"] in TIER1_REVIEW_ROLES and _record_key(rec) not in experiment_keys)
    ]
    kept_receipts = [
        rec
        for rec in receipts
        if rec["role"] not in NON_REVIEW_ROLES and _record_key(rec) not in experiment_keys
    ]
    return reviews, kept_receipts, others


@dataclass(frozen=True)
class _CohortPR:
    number: int
    merged_dt: datetime
    head_sha: str
    merge_commit_sha: str
    commit_shas: frozenset[str]


@dataclass(frozen=True)
class _MatchedTier1Attempt:
    head_sha: str
    pr_number: int
    verdict: str
    round_index: int


def _pr_commits(raw: dict[str, Any]) -> frozenset[str]:
    """Every commit that belongs to a PR, including the one its merge created."""
    commits = {commit["oid"] for commit in raw["commits"]}
    if raw["mergeCommit"] is not None:
        commits.add(raw["mergeCommit"]["oid"])
    return frozenset(commits)


def collect_baseline(
    *,
    repo_full_name: str,
    repo_id: int,
    window_start_utc: str,
    window_end_utc: str,
    merged_prs: Iterable[dict[str, Any]],
    dispatch_receipts: Iterable[dict[str, Any]] = (),
    review_receipts: Iterable[dict[str, Any]] = (),
    escapes: Iterable[dict[str, Any]] = (),
    token_records: Iterable[dict[str, Any]] = (),
    r7_scorecard: dict[str, Any] | None = None,
    cohort_mode: str = "prospective",
) -> dict[str, Any]:
    """Collect a schema-validated BaselineReport over [window_start_utc, window_end_utc).

    Raises ValueError if any record does not fit the input format, and
    ValueError("pre_review_claimed_tier1") if any pre_review dispatch or receipt
    claims counts_as_tier1_review == True.
    """
    if cohort_mode not in COHORT_MODES:
        raise ValueError(
            f"Unsupported cohort_mode {cohort_mode!r}; expected one of {sorted(COHORT_MODES)}"
        )
    window_start_dt = parse_utc(window_start_utc)
    window_end_dt = parse_utc(window_end_utc)
    if window_start_dt >= window_end_dt:
        raise ValueError(
            f"Invalid window [{window_start_utc}, {window_end_utc}): start must precede end"
        )
    if not isinstance(repo_id, int) or isinstance(repo_id, bool) or repo_id < 1:
        raise ValueError(f"Invalid repo_id: {repo_id!r}")

    pr_list = list(merged_prs)
    dispatch_list = list(dispatch_receipts)
    receipt_list = list(review_receipts)
    escape_list = list(escapes)
    token_list = list(token_records)
    records: dict[str, Any] = {
        "merged_prs": pr_list,
        "dispatch_receipts": dispatch_list,
        "review_receipts": receipt_list,
        "escapes": escape_list,
        "token_records": token_list,
    }
    if r7_scorecard is not None:
        records["r7_scorecard"] = r7_scorecard
    _check_input(records)

    # Hard fail-closed pre-review Tier 1 non-substitution check (mk-dtb2x.4).
    pre_review_keys = {
        _record_key(rec) for rec in dispatch_list if rec["role"] in PRE_REVIEW_ROLES
    }
    for rec in (*dispatch_list, *receipt_list):
        if rec["role"] in PRE_REVIEW_ROLES or _record_key(rec) in pre_review_keys:
            if rec.get("counts_as_tier1_review"):
                raise ValueError("pre_review_claimed_tier1")

    integrity_errors = 0
    blocking_reasons: list[str] = []

    # An ID may appear once among this repository's dispatches and once among its
    # receipts, whatever the role or PR. A repeat is an error, and nothing recorded
    # under that ID is used: no copy can be trusted over another.
    repeated_ids: set[str] = set()
    for half, duplicate_reason in (
        (dispatch_list, "duplicate_dispatch_id"),
        (receipt_list, "duplicate_review_receipt_dispatch_id"),
    ):
        id_counts = Counter(
            rec["dispatch_id"] for rec in half if rec["repo_id"] == repo_id
        )
        for did, count in id_counts.items():
            if count > 1:
                repeated_ids.add(did)
                integrity_errors += count - 1
                _add_reason(blocking_reasons, duplicate_reason)

    dispatch_list = [rec for rec in dispatch_list if rec["dispatch_id"] not in repeated_ids]
    receipt_list = [rec for rec in receipt_list if rec["dispatch_id"] not in repeated_ids]

    # The two halves of a run must agree on what kind of run it was and, unless the
    # Tier 1 join below compares them, on its commit and round. If they do not, that
    # is an error and neither half is used. This comes before experiment evidence and
    # non-reviews are left out, which would hide one half.
    halves_by_id: dict[str, list[dict[str, Any]]] = {}
    for rec in (*dispatch_list, *receipt_list):
        if rec["repo_id"] == repo_id:
            halves_by_id.setdefault(rec["dispatch_id"], []).append(rec)
    contradictory_ids: set[str] = set()
    for did, halves in halves_by_id.items():
        kinds = {_role_kind(rec) for rec in halves}
        if len(kinds) > 1:
            reason = "dispatch_receipt_role_mismatch"
        elif kinds != {"tier1"} and any(
            len({rec[field] for rec in halves if field in rec}) > 1
            for field in ("head_sha", "round_index")
        ):
            reason = "dispatch_receipt_key_mismatch"
        else:
            continue
        integrity_errors += 1
        contradictory_ids.add(did)
        _add_reason(blocking_reasons, reason)
    # Both halves share any PR number either one names.
    named_prs_by_id = {
        did: {rec["pr_number"] for rec in halves if "pr_number" in rec}
        for did, halves in halves_by_id.items()
    }

    dispatch_list, receipt_list, other_dispatches = _split_review_records(
        [rec for rec in dispatch_list if rec["dispatch_id"] not in contradictory_ids],
        [rec for rec in receipt_list if rec["dispatch_id"] not in contradictory_ids],
    )

    if cohort_mode != "prospective":
        _add_reason(blocking_reasons, "retrospective_observational_only")

    # 1. Filter merged PRs strictly to [window_start_utc, window_end_utc).
    cohort_prs: list[_CohortPR] = []
    pr_by_number: dict[int, _CohortPR] = {}
    cohort_shas: set[str] = set()
    # Commit -> number of every supplied PR that lists it, in the window or not.
    prs_by_sha: dict[str, set[int]] = {}
    supplied_numbers: set[int] = set()
    lead_times: list[float] = []

    for raw_pr in pr_list:
        number = raw_pr["number"]
        if number in supplied_numbers:
            integrity_errors += 1
            _add_reason(blocking_reasons, "duplicate_merged_pr_number")
            continue
        supplied_numbers.add(number)
        commit_shas = _pr_commits(raw_pr)
        for sha in commit_shas:
            prs_by_sha.setdefault(sha, set()).add(number)
        if raw_pr["mergedAt"] is None:
            continue
        merged_dt = parse_utc(raw_pr["mergedAt"])
        if not (window_start_dt <= merged_dt < window_end_dt):
            continue
        lead_seconds = (merged_dt - parse_utc(raw_pr["createdAt"])).total_seconds()
        if lead_seconds < 0:
            integrity_errors += 1
            _add_reason(blocking_reasons, "negative_pr_lead_time")
            continue

        pr = _CohortPR(
            number=number,
            merged_dt=merged_dt,
            head_sha=raw_pr["headRefOid"],
            merge_commit_sha=raw_pr["mergeCommit"]["oid"],
            commit_shas=commit_shas,
        )
        cohort_prs.append(pr)
        pr_by_number[number] = pr
        lead_times.append(lead_seconds)
        cohort_shas.update(commit_shas)

    def _pr_for_commit(sha: str) -> tuple[_CohortPR | None, bool]:
        """Return (the cohort PR a commit belongs to, whether it is ambiguous).

        Several supplied PRs can list one commit. Then the commit alone never says
        which PR a record is about, so the record must name its PR.
        """
        if sha not in cohort_shas:
            return None, False
        numbers = prs_by_sha[sha]
        if len(numbers) > 1:
            return None, True
        return pr_by_number.get(next(iter(numbers))), False

    merged_pr_count = len(cohort_prs)
    if merged_pr_count == 0:
        _add_reason(blocking_reasons, "empty_merged_pr_cohort")

    lead_times_sorted = sorted(lead_times)
    lead_time_summary = {
        "p50": linear_percentile(lead_times_sorted, 50.0),
        "p95": linear_percentile(lead_times_sorted, 95.0),
        "total": round(float(sum(lead_times_sorted)), 6),
    }

    # Per-PR A/B arm & match tracking (can come from PR metadata and/or dispatches).
    pr_arm: dict[int, str] = {}
    pr_match_id: dict[int, str] = {}
    pr_pre_review_runs: dict[int, int] = {pr.number: 0 for pr in cohort_prs}
    pr_tier1_attempts_count: dict[int, int] = {pr.number: 0 for pr in cohort_prs}
    pr_p0_p1_escapes: dict[int, int] = {pr.number: 0 for pr in cohort_prs}

    def _bind_trial_metadata(pr_num: int, rec: dict[str, Any]) -> None:
        nonlocal integrity_errors
        arm = rec.get("pre_review_trial_arm", "off")
        if arm != "off" and pr_arm.setdefault(pr_num, arm) != arm:
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_pre_review_arm_assignment")
        match_id = rec.get("prospective_match_id")
        if match_id is not None and pr_match_id.setdefault(pr_num, match_id) != match_id:
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_prospective_match_id")

    for raw_pr in pr_list:
        _bind_trial_metadata(raw_pr["number"], raw_pr)

    def _pr_for_run(rec: dict[str, Any]) -> _CohortPR | None:
        """Resolve a dispatch or receipt to its cohort PR; None if out of scope."""
        nonlocal integrity_errors
        if rec["repo_id"] != repo_id:
            return None
        sha = rec["head_sha"]
        named = named_prs_by_id[rec["dispatch_id"]]
        # Naming a cohort PR is enough. Otherwise a run on a commit that was later
        # force-pushed away, so that no PR lists it, would vanish without a word.
        if sha not in cohort_shas and named.isdisjoint(pr_by_number):
            return None
        if len(named) == 1:
            number = next(iter(named))
            if number in prs_by_sha.get(sha, ()) or number not in supplied_numbers:
                return pr_by_number.get(number)  # None for a PR outside the window.
        if named:
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_run_pr_number")
            return None
        pr, ambiguous = _pr_for_commit(sha)
        if ambiguous:
            integrity_errors += 1
            _add_reason(blocking_reasons, "ambiguous_shared_commit")
        return pr

    # Author, shadow and specialist runs matter only for the trial arm they may carry.
    # A run that carries none has nothing to place.
    for dispatch in other_dispatches:
        if (
            dispatch.get("pre_review_trial_arm", "off") == "off"
            and "prospective_match_id" not in dispatch
        ):
            continue
        other_pr = _pr_for_run(dispatch)
        if other_pr is not None:
            _bind_trial_metadata(other_pr.number, dispatch)

    # 2. Join 1 (mk-dtb2x.2.1): dispatch_receipts <-> review_receipts scoped to cohort.
    def _in_cohort(
        half: list[dict[str, Any]],
    ) -> list[tuple[dict[str, Any], _CohortPR]]:
        placed = ((rec, _pr_for_run(rec)) for rec in half)
        return [(rec, pr) for rec, pr in placed if pr is not None]

    def _by_id(half: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        by_id: dict[str, list[dict[str, Any]]] = {}
        for rec in half:
            by_id.setdefault(rec["dispatch_id"], []).append(rec)
        return by_id

    all_dispatches_by_id = _by_id(dispatch_list)
    all_receipts_by_id = _by_id(receipt_list)
    in_cohort_dispatches = _in_cohort(dispatch_list)
    in_cohort_receipts = _in_cohort(receipt_list)

    matched_dispatch_ids: set[str] = set()
    mismatch_recorded_dispatch_ids: set[str] = set()
    matched_attempts: list[_MatchedTier1Attempt] = []
    unmatched_dispatches = 0
    unmatched_receipts = 0

    for dispatch, pr in in_cohort_dispatches:
        did = dispatch["dispatch_id"]
        d_sha = dispatch["head_sha"]
        _bind_trial_metadata(pr.number, dispatch)

        if dispatch["role"] in PRE_REVIEW_ROLES:
            pr_pre_review_runs[pr.number] += 1
            continue

        answers = all_receipts_by_id.get(did, [])
        local = [rec for rec in answers if rec["repo_id"] == repo_id]
        if not answers:
            unmatched_dispatches += 1
            continue

        receipt = (local or answers)[0]
        if (receipt["repo_id"], receipt["head_sha"], receipt["round_index"]) != (
            repo_id,
            d_sha,
            dispatch["round_index"],
        ):
            integrity_errors += 1
            mismatch_recorded_dispatch_ids.add(did)
            _add_reason(blocking_reasons, "dispatch_receipt_key_mismatch")
            unmatched_dispatches += 1
            continue

        # Only a counted Tier 1 receipt is evidence of a review.
        if not all(
            rec.get("counts_as_tier1_review", True) for rec in (dispatch, receipt)
        ):
            integrity_errors += 1
            _add_reason(blocking_reasons, "ineligible_tier1_review_receipt")
            unmatched_dispatches += 1
            continue

        # Cross-lab independence provenance check (Policy v1.5 Hard Invariant #2).
        if receipt["producer_lab"] == receipt["reviewer_lab"]:
            integrity_errors += 1
            _add_reason(blocking_reasons, "same_lab_tier1_review_receipt")
            unmatched_dispatches += 1
            continue

        matched_dispatch_ids.add(did)
        matched_attempts.append(
            _MatchedTier1Attempt(
                head_sha=d_sha,
                pr_number=pr.number,
                verdict=receipt["verdict"],
                round_index=receipt["round_index"],
            )
        )
        pr_tier1_attempts_count[pr.number] += 1

    for receipt, _pr in in_cohort_receipts:
        did = receipt["dispatch_id"]
        if did in matched_dispatch_ids:
            continue
        if receipt["role"] in PRE_REVIEW_ROLES:
            continue
        # Detect cross-key mismatch when the dispatch exists outside the cohort scope.
        if did not in mismatch_recorded_dispatch_ids and any(
            other["role"] in TIER1_REVIEW_ROLES
            and (other["repo_id"], other["head_sha"]) != (repo_id, receipt["head_sha"])
            for other in all_dispatches_by_id.get(did, [])
        ):
            integrity_errors += 1
            mismatch_recorded_dispatch_ids.add(did)
            _add_reason(blocking_reasons, "dispatch_receipt_key_mismatch")
        unmatched_receipts += 1

    total_review_attempts = len(matched_attempts)
    reviewed_pr_count = len({a.pr_number for a in matched_attempts})
    if merged_pr_count > 0 and total_review_attempts == 0:
        _add_reason(blocking_reasons, "no_matched_review_attempts")
    distinct_reviewed_heads = len({a.head_sha for a in matched_attempts})
    repeat_review_attempts_on_same_head = (
        total_review_attempts - distinct_reviewed_heads
    )

    # Compute post_block_reviewed_commits per PR (distinct commits reviewed after
    # a prior blocking verdict on a different commit of the same PR).
    attempts_by_pr: dict[int, list[_MatchedTier1Attempt]] = {}
    for attempt in matched_attempts:
        attempts_by_pr.setdefault(attempt.pr_number, []).append(attempt)

    post_block_reviewed_commits = 0
    for pr_attempts in attempts_by_pr.values():
        # A round reviews one commit. Two commits in one round have no known order.
        if len({(a.round_index, a.head_sha) for a in pr_attempts}) > len(
            {a.round_index for a in pr_attempts}
        ):
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_review_round")
        # Reviews that tie on both are of one commit, where order changes nothing.
        ordered = sorted(pr_attempts, key=lambda a: (a.round_index, a.head_sha))

        prior_blocked_shas: set[str] = set()
        post_block_commits_for_pr: set[str] = set()
        for attempt in ordered:
            if any(b_sha != attempt.head_sha for b_sha in prior_blocked_shas):
                post_block_commits_for_pr.add(attempt.head_sha)
            if attempt.verdict in BLOCKING_VERDICTS:
                prior_blocked_shas.add(attempt.head_sha)
        post_block_reviewed_commits += len(post_block_commits_for_pr)

    if r7_scorecard is not None:
        r7_undercount_delta = (
            total_review_attempts - r7_scorecard["distinct_reviewed_heads"]
        )
    else:
        r7_undercount_delta = repeat_review_attempts_on_same_head

    # 3. Join 2 (mk-dtb2x.2.1): post-merge escaped defects.
    p0_p1_count = 0
    p2_p3_count = 0
    unmatched_or_premerge_escapes = 0

    for esc in escape_list:
        esc_sha = esc["merged_head_sha"]
        severity = esc["severity"]

        if esc["repo_id"] != repo_id or esc_sha not in cohort_shas:
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "unmatched_or_premerge_escape")
            continue

        owners = prs_by_sha[esc_sha]
        if "pr_number" in esc:
            owners = owners & {esc["pr_number"]}
        if len(owners) > 1:
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "ambiguous_shared_commit")
            continue

        # The commit must be the one that PR merged, not an earlier one it contains.
        pr = pr_by_number.get(next(iter(owners))) if owners else None
        if pr is None or esc_sha not in (pr.head_sha, pr.merge_commit_sha):
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "unmatched_or_premerge_escape")
            continue

        if parse_utc(esc["discovered_utc"]) < pr.merged_dt:
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "unmatched_or_premerge_escape")
            continue

        if severity in {"P0", "P1"}:
            p0_p1_count += 1
            pr_p0_p1_escapes[pr.number] += 1
        else:
            p2_p3_count += 1

    if merged_pr_count > 0:
        p0_p1_rate: float | None = round(p0_p1_count / merged_pr_count, 6)
        p2_p3_rate: float | None = round(p2_p3_count / merged_pr_count, 6)
    else:
        p0_p1_rate = None
        p2_p3_rate = None

    # 4. Token & weighted cost accounting (honest unknowns, never zero-filled).
    weighted_token_counts: list[float] = []
    attributed_pr_numbers: set[int] = set()
    verified_codex_records = 0
    any_unverified_codex = False

    for rec in token_list:
        if rec["repo_id"] != repo_id:
            continue

        if "pr_number" in rec:
            # A record that names a PR belongs to that PR or to none in this window.
            target_pr = pr_by_number.get(rec["pr_number"])
        else:
            target_pr, token_ambiguous = _pr_for_commit(rec["head_sha"])
            if token_ambiguous:
                integrity_errors += 1
                _add_reason(blocking_reasons, "ambiguous_shared_commit")

        if target_pr is None:
            continue

        wt = rec["weighted_tokens"]
        if wt is None:
            # Explicit unknown token record: never zero-fill, but preserve unverified Codex flag.
            if rec.get("codex_weighted_verified") is False:
                any_unverified_codex = True
            continue

        weighted_token_counts.append(float(wt))
        attributed_pr_numbers.add(target_pr.number)

        cwv = rec.get("codex_weighted_verified")
        if cwv is True:
            verified_codex_records += 1
        elif cwv is False or rec.get("provider") not in EXPLICIT_NON_CODEX_PROVIDERS:
            any_unverified_codex = True

    attributed_pr_count = len(attributed_pr_numbers)
    unknown_token_pr_count = merged_pr_count - attributed_pr_count
    coverage_ratio: float | None = (
        round(attributed_pr_count / merged_pr_count, 6)
        if merged_pr_count > 0
        else None
    )
    codex_weighting_status = (
        "verified"
        if (verified_codex_records > 0 and not any_unverified_codex)
        else "unverified"
    )

    # 5. Prospective Pre-Review A/B Summary (mk-dtb2x.4).
    arms_by_match_id: dict[str, set[str]] = {}
    arm_stats: dict[str, dict[str, int]] = {
        "control": {
            "prs": 0,
            "counted_review_attempts": 0,
            "p0_p1_escapes": 0,
            "pre_review_runs": 0,
        },
        "treatment": {
            "prs": 0,
            "counted_review_attempts": 0,
            "p0_p1_escapes": 0,
            "pre_review_runs": 0,
        },
    }

    for pr in cohort_prs:
        arm = pr_arm.get(pr.number)
        if arm not in ("control", "treatment"):
            continue
        arm_stats[arm]["prs"] += 1
        arm_stats[arm]["counted_review_attempts"] += pr_tier1_attempts_count[pr.number]
        arm_stats[arm]["p0_p1_escapes"] += pr_p0_p1_escapes[pr.number]
        arm_stats[arm]["pre_review_runs"] += pr_pre_review_runs[pr.number]
        mid = pr_match_id.get(pr.number)
        if mid:
            arms_by_match_id.setdefault(mid, set()).add(arm)

    matched_pairs = sum(
        1
        for arms_present in arms_by_match_id.values()
        if "control" in arms_present and "treatment" in arms_present
    )

    baseline_ready_for_trial = (
        cohort_mode == "prospective"
        and integrity_errors == 0
        and total_review_attempts > 0
    )

    report: dict[str, Any] = {
        "schema_version": "elench.baseline_report.v1",
        "cohort_mode": cohort_mode,
        "baseline_ready_for_trial": baseline_ready_for_trial,
        "window_start_utc": window_start_utc,
        "window_end_utc": window_end_utc,
        "repo_full_name": repo_full_name,
        "repo_id": repo_id,
        "merged_pr_count": merged_pr_count,
        "lead_time_seconds": lead_time_summary,
        "review_metrics": {
            "reviewed_pr_count": reviewed_pr_count,
            "distinct_reviewed_heads": distinct_reviewed_heads,
            "total_review_attempts": total_review_attempts,
            "repeat_review_attempts_on_same_head": repeat_review_attempts_on_same_head,
            "post_block_reviewed_commits": post_block_reviewed_commits,
            "r7_undercount_delta": r7_undercount_delta,
            "unmatched_dispatches": unmatched_dispatches,
            "unmatched_receipts": unmatched_receipts,
        },
        "escape_metrics": {
            "p0_p1_count": p0_p1_count,
            "p0_p1_rate": p0_p1_rate,
            "p2_p3_count": p2_p3_count,
            "p2_p3_rate": p2_p3_rate,
            "unmatched_or_premerge_escapes": unmatched_or_premerge_escapes,
        },
        "token_metrics": {
            "attributed_weighted_tokens": round(math.fsum(weighted_token_counts), 6),
            "codex_weighting_status": codex_weighting_status,
            "attributed_pr_count": attributed_pr_count,
            "unknown_token_pr_count": unknown_token_pr_count,
            "coverage_ratio": coverage_ratio,
        },
        "pre_review_ab_summary": {
            "matched_pairs": matched_pairs,
            "control_arm": arm_stats["control"],
            "treatment_arm": arm_stats["treatment"],
            "any_pre_review_counted_as_tier1": False,
        },
        "integrity_errors": integrity_errors,
        "blocking_reasons": blocking_reasons,
    }

    validate_baseline_artifact(report)
    return report


def verify_t0_cohort(cohort: dict[str, Any]) -> dict[str, Any]:
    """Validate a frozen T0 cohort manifest against schema & semantic invariants."""
    validate_baseline_artifact(cohort)
    if cohort.get("schema_version") != "elench.baseline_cohort_t0.v1":
        raise ValueError(
            f"Expected schema_version 'elench.baseline_cohort_t0.v1', got {cohort.get('schema_version')!r}"
        )

    t0_dt = parse_utc(cohort["t0_utc"])
    start_dt = parse_utc(cohort["window_start_utc"])
    end_dt = parse_utc(cohort["window_end_utc"])
    if start_dt != t0_dt:
        raise ValueError("window_start_utc must equal t0_utc")
    if start_dt >= end_dt:
        raise ValueError("window_start_utc must strictly precede window_end_utc")

    primary = cohort["primary_cohort"]
    if (
        primary["repo_full_name"] != cohort["repo_full_name"]
        or primary["repo_id"] != cohort["repo_id"]
        or primary["repo_graphql_id"] != cohort["repo_graphql_id"]
    ):
        raise ValueError("primary_cohort metadata does not match top-level repo identity")

    obs = cohort["pre_t0_observational_summary"]
    if obs["prospective_eligible"] is not False:
        raise ValueError("pre_t0_observational_summary.prospective_eligible must be false")
    newest_obs_dt = parse_utc(obs["newest_merged_at_utc"])
    oldest_obs_dt = parse_utc(obs["oldest_merged_at_utc"])
    if oldest_obs_dt > newest_obs_dt:
        raise ValueError("pre_t0_observational_summary oldest_merged_at_utc exceeds newest_merged_at_utc")
    if newest_obs_dt >= t0_dt:
        raise ValueError("pre_t0_observational_summary contains PR merged at or after t0_utc")

    return {
        "valid": True,
        "schema_version": cohort["schema_version"],
        "repo_full_name": cohort["repo_full_name"],
        "repo_id": cohort["repo_id"],
        "t0_utc": cohort["t0_utc"],
        "window_end_utc": cohort["window_end_utc"],
        "main_head_sha": cohort["main_head_sha"],
        "pre_t0_merged_pr_count": obs["merged_pr_count"],
        "pre_t0_prospective_eligible": obs["prospective_eligible"],
    }


def _fmt_opt_float(val: float | None, suffix: str = "") -> str:
    if val is None:
        return "n/a"
    return f"{val:.2f}{suffix}"


def _fmt_opt_ratio(val: float | None) -> str:
    if val is None:
        return "n/a"
    return f"{val:.4f} ({val * 100.0:.2f}%)"


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a clean, strictly values-blind Markdown summary of a BaselineReport."""
    validate_baseline_artifact(report)
    if report.get("schema_version") != "elench.baseline_report.v1":
        raise ValueError("format_markdown_report requires elench.baseline_report.v1")

    lt = report["lead_time_seconds"]
    rm = report["review_metrics"]
    em = report["escape_metrics"]
    tm = report["token_metrics"]
    ab = report["pre_review_ab_summary"]
    ctrl = ab["control_arm"]
    treat = ab["treatment_arm"]

    ready_badge = "READY" if report["baseline_ready_for_trial"] else "NOT READY (BLOCKED)"
    reasons_str = (
        ", ".join(f"`{r}`" for r in report["blocking_reasons"])
        if report["blocking_reasons"]
        else "None"
    )

    p50_str = (
        f"{lt['p50']:.1f}s ({lt['p50'] / 3600.0:.2f}h)" if lt["p50"] is not None else "n/a"
    )
    p95_str = (
        f"{lt['p95']:.1f}s ({lt['p95'] / 3600.0:.2f}h)" if lt["p95"] is not None else "n/a"
    )
    total_str = f"{lt['total']:.1f}s ({lt['total'] / 3600.0:.2f}h)"

    lines = [
        f"# Elench Baseline Report — `{report['repo_full_name']}`",
        "",
        f"- **Schema:** `{report['schema_version']}`",
        f"- **Repository:** `{report['repo_full_name']}` (`repo_id: {report['repo_id']}`)",
        f"- **Window (`[start, end)`):** `{report['window_start_utc']}` → `{report['window_end_utc']}`",
        f"- **Cohort Mode:** `{report['cohort_mode']}`",
        f"- **Trial Readiness:** **{ready_badge}** (`integrity_errors: {report['integrity_errors']}`)",
        f"- **Blocking Reasons:** {reasons_str}",
        "",
        "## 1. Cohort & Lead Time",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Merged PRs | `{report['merged_pr_count']}` |",
        f"| Lead Time p50 | `{p50_str}` |",
        f"| Lead Time p95 | `{p95_str}` |",
        f"| Lead Time Total | `{total_str}` |",
        "",
        "## 2. Review Attempts & R7 Undercount Join (`mk-dtb2x.2.1`)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Merged PRs With a Matched Tier 1 Review | "
        f"`{rm.get('reviewed_pr_count', 'n/a')} of {report['merged_pr_count']}` |",
        f"| Distinct Reviewed Heads | `{rm['distinct_reviewed_heads']}` |",
        f"| Total Tier 1 Review Attempts | `{rm['total_review_attempts']}` |",
        f"| Repeat Review Attempts on Same Head | `{rm['repeat_review_attempts_on_same_head']}` |",
        f"| Post-Block Reviewed Commits | `{rm['post_block_reviewed_commits']}` |",
        f"| R7 Undercount Delta | `{rm['r7_undercount_delta']}` |",
        f"| Unmatched Dispatches | `{rm['unmatched_dispatches']}` |",
        f"| Unmatched Receipts | `{rm['unmatched_receipts']}` |",
        "",
        "## 3. Post-Merge Escaped Defects (`mk-dtb2x.2.1`)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| P0/P1 Escapes | `{em['p0_p1_count']}` (rate: `{_fmt_opt_ratio(em['p0_p1_rate'])}`) |",
        f"| P2/P3 Escapes | `{em['p2_p3_count']}` (rate: `{_fmt_opt_ratio(em['p2_p3_rate'])}`) |",
        f"| Unmatched or Pre-Merge Escapes (Integrity Error) | `{em['unmatched_or_premerge_escapes']}` |",
        "",
        "## 4. Weighted Token Accounting (`mk-dtb2x.2.1` + `mk-dtb2x.4`)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Attributed Weighted Tokens | `{_fmt_opt_float(tm['attributed_weighted_tokens'])}` |",
        f"| Codex Weighting Status | `{tm['codex_weighting_status']}` |",
        f"| Attributed PR Count | `{tm['attributed_pr_count']}` |",
        f"| Unknown-Token PR Count (Never Zero-Filled) | `{tm['unknown_token_pr_count']}` |",
        f"| Attribution Coverage Ratio | `{_fmt_opt_ratio(tm['coverage_ratio'])}` |",
        "",
        "## 5. Prospective Pre-Review A/B Summary (`mk-dtb2x.4`)",
        "",
        f"- **Matched Pairs (`prospective_match_id`):** `{ab['matched_pairs']}`",
        f"- **Any Pre-Review Counted as Tier 1:** `{str(ab['any_pre_review_counted_as_tier1']).lower()}`",
        "",
        "| Arm | PRs | Counted Tier 1 Review Attempts | P0/P1 Escapes | Uncounted Pre-Review Runs |",
        "|---|---:|---:|---:|---:|",
        f"| `control` | `{ctrl['prs']}` | `{ctrl['counted_review_attempts']}` | `{ctrl['p0_p1_escapes']}` | `{ctrl['pre_review_runs']}` |",
        f"| `treatment` | `{treat['prs']}` | `{treat['counted_review_attempts']}` | `{treat['p0_p1_escapes']}` | `{treat['pre_review_runs']}` |",
        "",
    ]
    return "\n".join(lines)


def _reject_nonfinite(token: str) -> Any:
    raise ValueError(f"non_finite_number:{token}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_json_key")
    return obj


def _load_json(path: Path) -> Any:
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=_reject_nonfinite,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _load_json_list(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    raw = _load_json(path)
    if not isinstance(raw, list):
        raise ValueError(f"Expected JSON array in {path}")
    return raw


def _load_json_obj(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    raw = _load_json(path)
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return raw


def _load_cohort(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (a valid T0 cohort manifest, its summary)."""
    cohort = _load_json_obj(path)
    assert cohort is not None
    try:
        return cohort, verify_t0_cohort(cohort)
    except jsonschema.ValidationError as exc:
        # The schema also allows a report here. Say what is wrong with the manifest.
        cause = next((e for e in exc.context if e.relative_schema_path[0] == 0), exc)
        raise ValueError(f"{path}: {_describe(cause, BASELINE_SCHEMA_PATH)}") from exc
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="elench baseline",
        description="Elench prospective baseline cohort verifier & metrics collector.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser(
        "collect",
        help="Collect a schema-validated BaselineReport from frozen cohort & receipt exports.",
    )
    p_collect.add_argument("--cohort", required=True, type=Path, help="Path to t0 cohort JSON.")
    p_collect.add_argument(
        "--merged-prs", required=True, type=Path, help="Path to merged PRs JSON array."
    )
    p_collect.add_argument(
        "--dispatch-receipts", type=Path, default=None, help="Optional dispatch receipts JSON."
    )
    p_collect.add_argument(
        "--review-receipts", type=Path, default=None, help="Optional review receipts JSON."
    )
    p_collect.add_argument(
        "--escapes", type=Path, default=None, help="Optional post-merge escapes JSON."
    )
    p_collect.add_argument(
        "--token-records", type=Path, default=None, help="Optional token records JSON."
    )
    p_collect.add_argument(
        "--r7-scorecard", type=Path, default=None, help="Optional R7 scorecard JSON object."
    )
    p_collect.add_argument(
        "--cohort-mode",
        choices=sorted(COHORT_MODES),
        default="prospective",
        help="Cohort mode (prospective vs retrospective_observational_only).",
    )
    p_collect.add_argument(
        "--window-start",
        default=None,
        help="Optional UTC override for window_start_utc (defaults to cohort manifest).",
    )
    p_collect.add_argument(
        "--window-end",
        default=None,
        help="Optional UTC override for window_end_utc (defaults to cohort manifest).",
    )
    fmt_group = p_collect.add_mutually_exclusive_group()
    fmt_group.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    fmt_group.add_argument(
        "--markdown", action="store_true", dest="as_markdown", help="Emit Markdown output."
    )

    p_verify = sub.add_parser(
        "verify-t0",
        help="Validate a frozen T0 baseline cohort manifest against schema & invariants.",
    )
    p_verify.add_argument("--cohort", required=True, type=Path, help="Path to t0 cohort JSON.")

    return parser


def run_baseline_cli(argv: list[str]) -> int:
    """Entry point for `elench baseline` subcommands."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        if args.command == "verify-t0":
            _cohort, summary = _load_cohort(args.cohort)
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0

        if args.command == "collect":
            cohort, _summary = _load_cohort(args.cohort)

            window_start = args.window_start or cohort["window_start_utc"]
            window_end = args.window_end or cohort["window_end_utc"]
            if args.cohort_mode == "prospective" and parse_utc(window_start) < parse_utc(
                cohort["t0_utc"]
            ):
                raise ValueError("prospective_window_precedes_t0")

            report = collect_baseline(
                repo_full_name=cohort["repo_full_name"],
                repo_id=cohort["repo_id"],
                window_start_utc=window_start,
                window_end_utc=window_end,
                merged_prs=_load_json_list(args.merged_prs),
                dispatch_receipts=_load_json_list(args.dispatch_receipts),
                review_receipts=_load_json_list(args.review_receipts),
                escapes=_load_json_list(args.escapes),
                token_records=_load_json_list(args.token_records),
                r7_scorecard=_load_json_obj(args.r7_scorecard),
                cohort_mode=args.cohort_mode,
            )
            if args.as_markdown:
                print(format_markdown_report(report))
            else:
                print(json.dumps(report, indent=2, sort_keys=True))
            return 0

        print(f"Unknown command: {args.command}", file=sys.stderr)
        return 2
    except (ValueError, OSError, json.JSONDecodeError, jsonschema.ValidationError) as exc:
        print(f"elench baseline error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"elench baseline internal_error:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(run_baseline_cli(sys.argv[1:]))
