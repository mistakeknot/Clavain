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
  - Input order: readiness never depends on it, and a report with no integrity
    errors is the same for any order of the input records.

Pure Python stdlib + jsonschema (Draft202012Validator). Zero network calls.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import chain
import json
import math
from pathlib import Path
import sys
from typing import Any, Iterable, Sequence

import jsonschema

BASELINE_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "elench-baseline.schema.json"
)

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
# A finished review says one of these. Anything else, such as "pending", does not count.
COMPLETED_VERDICTS = BLOCKING_VERDICTS | {
    "pass",
    "pass_with_notes",
    "approve",
    "approved",
}
# LabName in config/elench-routing-contract.schema.json; a test compares them.
REVIEW_LABS = frozenset({"anthropic", "openai", "google", "moonshot"})
ESCAPE_SEVERITIES = frozenset({"P0", "P1", "P2", "P3"})
ESCAPE_KINDS = frozenset({"revert", "hotfix", "incident", "post_merge_bug"})
VALID_PRE_REVIEW_ARMS = frozenset({"off", "control", "treatment"})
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


def _norm_sha(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower()
    return cleaned if cleaned else None


def _role(rec: dict[str, Any]) -> str:
    return str(rec.get("role") or "").strip().lower()


def _dispatch_id(rec: dict[str, Any]) -> str:
    return str(rec.get("dispatch_id") or "").strip()


def _record_key(rec: dict[str, Any]) -> tuple[Any, str]:
    """Dispatch IDs are only unique within a repository."""
    repo = rec.get("repo_id")
    return (repo if type(repo) is int else None, _dispatch_id(rec))


def _norm_verdict(raw: Any) -> str | None:
    """Return a finished verdict in its stored form, or None if it is not one."""
    if not isinstance(raw, str):
        return None
    words = raw.strip().removesuffix(".").lower().replace("-", " ").replace("_", " ")
    verdict = "_".join(words.split())
    return verdict if verdict in COMPLETED_VERDICTS else None


def _norm_lab(raw: Any) -> str | None:
    lab = raw.strip().lower() if isinstance(raw, str) else ""
    return lab if lab in REVIEW_LABS else None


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

    def usable(rec: dict[str, Any]) -> bool:
        if not _dispatch_id(rec):
            return _gate_eligible(rec)
        return _record_key(rec) not in experiment_keys

    others = [rec for rec in dispatches if _role(rec) in NON_REVIEW_ROLES]
    reviews = [
        rec
        for rec in dispatches
        if _role(rec) in PRE_REVIEW_ROLES
        or (_role(rec) not in NON_REVIEW_ROLES and usable(rec))
    ]
    review_keys = {_record_key(rec) for rec in reviews if _dispatch_id(rec)}
    other_keys = {_record_key(rec) for rec in others if _dispatch_id(rec)}
    # A receipt that answers a review dispatch stays, so a contradiction still shows.
    kept_receipts = [
        rec
        for rec in receipts
        if usable(rec)
        and (
            _record_key(rec) in review_keys
            or not (_role(rec) in NON_REVIEW_ROLES or _record_key(rec) in other_keys)
        )
    ]
    return reviews, kept_receipts, others


def _extract_timestamp_key(
    receipt: dict[str, Any], dispatch: dict[str, Any]
) -> datetime | None:
    for src in (receipt, dispatch):
        for key in (
            "reviewed_utc",
            "completed_utc",
            "timestamp_utc",
            "dispatched_utc",
            "created_utc",
            "sealed_utc",
        ):
            val = src.get(key)
            if isinstance(val, str) and val.endswith("Z"):
                try:
                    return parse_utc(val)
                except ValueError:
                    continue
    return None


@dataclass(frozen=True)
class _NormalizedPR:
    number: int
    created_dt: datetime
    merged_dt: datetime
    head_sha: str
    merge_commit_sha: str | None
    commit_shas: tuple[str, ...]
    pre_review_trial_arm: str | None
    prospective_match_id: str | None


@dataclass(frozen=True)
class _MatchedTier1Attempt:
    dispatch_id: str
    repo_id: int
    head_sha: str
    pr_number: int
    verdict: str
    timestamp_dt: datetime | None
    round_index: int | None


def _pr_number(raw: dict[str, Any]) -> int | None:
    number = raw.get("number")
    if number is None:
        number = raw.get("pr_number")
    return None if number is None else int(number)


def _pr_is_local(raw: dict[str, Any], repo_id: int) -> bool:
    """False for a PR that says it is from another repository.

    PR lists are usually fetched for one repository and then carry no repo_id.
    """
    pr_repo_id = raw.get("repo_id")
    if pr_repo_id is None:
        return True
    if type(pr_repo_id) is not int:
        raise ValueError(f"PR #{_pr_number(raw)} has an invalid repo_id: {pr_repo_id!r}")
    return pr_repo_id == repo_id


def _pr_commits(raw: dict[str, Any]) -> tuple[str | None, str | None, tuple[str, ...]]:
    """Return (head, merge commit, every commit) that a PR record lists."""
    head_sha = _norm_sha(raw.get("headRefOid") or raw.get("head_sha"))
    merge_commit_raw = raw.get("mergeCommit")
    if isinstance(merge_commit_raw, dict):
        merge_commit_sha = _norm_sha(merge_commit_raw.get("oid"))
    else:
        merge_commit_sha = _norm_sha(
            merge_commit_raw
            or raw.get("merge_commit_sha")
            or raw.get("merged_head_sha")
        )

    # Either field may be empty or partial, so both count. The longer list goes first
    # because commit order can decide which review came first.
    commit_lists = [
        value
        for value in (raw.get("commit_shas"), raw.get("commits"))
        if isinstance(value, list)
    ]
    commits: list[str | None] = []
    for entry in chain.from_iterable(sorted(commit_lists, key=len, reverse=True)):
        if isinstance(entry, dict):
            entry = entry.get("oid") or entry.get("sha")
        sha = _norm_sha(entry)
        if sha is None:
            raise ValueError(f"PR #{_pr_number(raw)} lists a commit without an ID")
        commits.append(sha)
    commits += [head_sha, merge_commit_sha]
    return head_sha, merge_commit_sha, tuple(dict.fromkeys(c for c in commits if c))


def _normalize_pr(raw: dict[str, Any]) -> _NormalizedPR | None:
    merged_raw = raw.get("mergedAt") or raw.get("merged_at")
    if not merged_raw:
        return None
    created_raw = raw.get("createdAt") or raw.get("created_at")
    if not created_raw:
        raise ValueError(f"Merged PR missing createdAt/created_at: {raw!r}")

    pr_number = _pr_number(raw)
    if pr_number is None:
        raise ValueError(f"Merged PR missing number/pr_number: {raw!r}")

    head_sha, merge_commit_sha, commit_shas = _pr_commits(raw)
    if not head_sha:
        raise ValueError(f"Merged PR #{pr_number} missing headRefOid/head_sha")

    arm_raw = raw.get("pre_review_trial_arm")
    arm = str(arm_raw).strip().lower() if isinstance(arm_raw, str) and arm_raw.strip() else None
    match_raw = raw.get("prospective_match_id")
    match_id = (
        str(match_raw).strip()
        if isinstance(match_raw, str) and match_raw.strip()
        else None
    )

    return _NormalizedPR(
        number=pr_number,
        created_dt=parse_utc(created_raw),
        merged_dt=parse_utc(merged_raw),
        head_sha=head_sha,
        merge_commit_sha=merge_commit_sha,
        commit_shas=commit_shas,
        pre_review_trial_arm=arm,
        prospective_match_id=match_id,
    )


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

    Raises ValueError("pre_review_claimed_tier1") fail-closed if any pre_review
    dispatch or receipt claims counts_as_tier1_review == True.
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

    dispatch_list = list(dispatch_receipts)
    receipt_list = list(review_receipts)
    escape_list = list(escapes)
    token_list = list(token_records)

    # Hard fail-closed pre-review Tier 1 non-substitution check (mk-dtb2x.4).
    pre_review_keys: set[tuple[Any, str]] = set()
    for rec in dispatch_list:
        role = str(rec.get("role") or "").strip().lower()
        if role in PRE_REVIEW_ROLES:
            if rec.get("counts_as_tier1_review", False) not in (None, False):
                raise ValueError("pre_review_claimed_tier1")
            did = str(rec.get("dispatch_id") or "").strip()
            if did:
                pre_review_keys.add(_record_key(rec))
    for rec in receipt_list:
        role = str(rec.get("role") or "").strip().lower()
        receipt_repo, did = _record_key(rec)
        # Another repository may reuse the ID. A half that names no repository may
        # be from this one, so it still counts as the same run.
        answers_pre_review = any(
            did == pre_did and (receipt_repo is None or pre_repo in (None, receipt_repo))
            for pre_repo, pre_did in pre_review_keys
        )
        if role in PRE_REVIEW_ROLES or answers_pre_review:
            if rec.get("counts_as_tier1_review", False) not in (None, False):
                raise ValueError("pre_review_claimed_tier1")

    integrity_errors = 0
    blocking_reasons: list[str] = []

    # An ID may appear once among this repository's dispatches and once among its
    # receipts, whatever the role or PR. A repeat is an error, and nothing recorded
    # under that ID is used: no copy can be trusted over another.
    repeated_ids: set[str] = set()
    for records, duplicate_reason in (
        (dispatch_list, "duplicate_dispatch_id"),
        (receipt_list, "duplicate_review_receipt_dispatch_id"),
    ):
        id_counts = Counter(
            _dispatch_id(rec) for rec in records if rec.get("repo_id") == repo_id
        )
        for did, count in id_counts.items():
            if did and count > 1:
                repeated_ids.add(did)
                integrity_errors += count - 1
                _add_reason(blocking_reasons, duplicate_reason)

    def _usable_id(rec: dict[str, Any]) -> bool:
        return rec.get("repo_id") != repo_id or _dispatch_id(rec) not in repeated_ids

    dispatch_list, receipt_list, other_dispatches = _split_review_records(
        [rec for rec in dispatch_list if _usable_id(rec)],
        [rec for rec in receipt_list if _usable_id(rec)],
    )

    if cohort_mode != "prospective":
        _add_reason(blocking_reasons, "retrospective_observational_only")

    # 1. Filter merged PRs strictly to [window_start_utc, window_end_utc).
    cohort_prs: list[_NormalizedPR] = []
    pr_by_number: dict[int, _NormalizedPR] = {}
    cohort_shas: set[str] = set()
    # Commit -> number of every supplied PR that lists it, in the window or not.
    prs_by_sha: dict[str, set[int]] = {}
    supplied_numbers: set[int] = set()
    lead_times: list[float] = []

    for raw_pr in merged_prs:
        if not _pr_is_local(raw_pr, repo_id):
            continue
        any_number = _pr_number(raw_pr)
        if any_number is not None:
            if any_number in supplied_numbers:
                integrity_errors += 1
                _add_reason(blocking_reasons, "duplicate_merged_pr_number")
                continue
            supplied_numbers.add(any_number)
            for sha in _pr_commits(raw_pr)[2]:
                prs_by_sha.setdefault(sha, set()).add(any_number)
        pr = _normalize_pr(raw_pr)
        if pr is None:
            continue
        if not (window_start_dt <= pr.merged_dt < window_end_dt):
            continue
        lead_seconds = (pr.merged_dt - pr.created_dt).total_seconds()
        if lead_seconds < 0:
            integrity_errors += 1
            _add_reason(blocking_reasons, "negative_pr_lead_time")
            continue

        cohort_prs.append(pr)
        pr_by_number[pr.number] = pr
        lead_times.append(lead_seconds)

        cohort_shas.update(pr.commit_shas)

    def _pr_for_commit(sha: str | None) -> tuple[_NormalizedPR | None, bool]:
        """Return (the cohort PR a commit belongs to, whether it is ambiguous).

        Several supplied PRs can list one commit. Then the commit alone never says
        which PR a record is about, so the record must name its PR.
        """
        if sha is None or sha not in cohort_shas:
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

    def _bind_pr_ab_metadata(
        pr_num: int, arm_val: str | None, match_val: str | None
    ) -> None:
        nonlocal integrity_errors
        if arm_val is not None:
            if arm_val not in VALID_PRE_REVIEW_ARMS:
                integrity_errors += 1
                _add_reason(blocking_reasons, "invalid_pre_review_trial_arm")
            elif arm_val != "off":
                existing = pr_arm.get(pr_num)
                if existing is not None and existing != arm_val:
                    integrity_errors += 1
                    _add_reason(blocking_reasons, "conflicting_pre_review_arm_assignment")
                else:
                    pr_arm[pr_num] = arm_val
        if match_val is not None:
            existing_match = pr_match_id.get(pr_num)
            if existing_match is not None and existing_match != match_val:
                integrity_errors += 1
                _add_reason(blocking_reasons, "conflicting_prospective_match_id")
            else:
                pr_match_id[pr_num] = match_val

    def _trial_metadata(dispatch: dict[str, Any]) -> tuple[str | None, str | None]:
        arm_raw = dispatch.get("pre_review_trial_arm")
        arm = arm_raw.strip().lower() if isinstance(arm_raw, str) else None
        match_raw = dispatch.get("prospective_match_id")
        match_id = match_raw.strip() if isinstance(match_raw, str) else None
        return arm or None, match_id or None

    for pr in cohort_prs:
        _bind_pr_ab_metadata(pr.number, pr.pre_review_trial_arm, pr.prospective_match_id)

    # Author, shadow and specialist runs may carry a PR's trial arm. A PR number
    # settles which PR; without one, the commit must belong to a single PR. Losing an
    # arm that way is reported. A run that carries no arm has nothing to place.
    for dispatch in other_dispatches:
        if dispatch.get("repo_id") != repo_id:
            continue
        arm, match_id = _trial_metadata(dispatch)
        if arm in (None, "off") and match_id is None:
            continue
        named_number = dispatch.get("pr_number")
        other_sha = _norm_sha(dispatch.get("head_sha"))
        if named_number is None:
            other_pr, ambiguous = _pr_for_commit(other_sha)
            if ambiguous:
                integrity_errors += 1
                _add_reason(blocking_reasons, "ambiguous_shared_commit")
        else:
            digits = str(named_number).strip()
            other_pr = pr_by_number.get(int(digits)) if digits.isdecimal() else None
            if other_pr is not None and other_sha not in (None, *other_pr.commit_shas):
                other_pr = None
        if other_pr is not None:
            _bind_pr_ab_metadata(other_pr.number, arm, match_id)

    # 2. Join 1 (mk-dtb2x.2.1): dispatch_receipts <-> review_receipts scoped to cohort.
    # Both halves of a review share any PR number either one names. A record without
    # an ID has no other half, so its number is its own.
    named_prs_by_id: dict[str, set[str]] = {}
    for rec in (*dispatch_list, *receipt_list):
        if rec.get("repo_id") == repo_id and rec.get("pr_number") is not None:
            named = named_prs_by_id.setdefault(_dispatch_id(rec), set())
            named.add(str(rec["pr_number"]).strip())

    def _pr_for_review_record(rec: dict[str, Any]) -> _NormalizedPR | None:
        """Resolve a dispatch or receipt to its cohort PR; None if out of scope."""
        nonlocal integrity_errors
        sha = _norm_sha(rec.get("head_sha"))
        if rec.get("repo_id") != repo_id or sha is None or sha not in cohort_shas:
            return None
        did = _dispatch_id(rec)
        if did:
            named = named_prs_by_id.get(did, set())
        else:
            own = rec.get("pr_number")
            named = set() if own is None else {str(own).strip()}
        if len(named) > 1 or not all(n.isdecimal() for n in named):
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_review_pr_number")
            return None
        if named:
            number = int(next(iter(named)))
            if number in prs_by_sha[sha] or number not in supplied_numbers:
                return pr_by_number.get(number)  # None for a PR outside the window.
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_review_pr_number")
            return None
        pr, ambiguous = _pr_for_commit(sha)
        if ambiguous:
            integrity_errors += 1
            _add_reason(blocking_reasons, "ambiguous_shared_commit")
        return pr

    def _index_by_id(
        records: list[dict[str, Any]], missing_reason: str
    ) -> tuple[
        dict[str, list[dict[str, Any]]], list[tuple[dict[str, Any], _NormalizedPR]]
    ]:
        """Group records by dispatch ID and return those that belong to the cohort."""
        nonlocal integrity_errors
        by_id: dict[str, list[dict[str, Any]]] = {}
        in_cohort: list[tuple[dict[str, Any], _NormalizedPR]] = []
        for rec in records:
            did = _dispatch_id(rec)
            if did:
                by_id.setdefault(did, []).append(rec)
            pr = _pr_for_review_record(rec)
            if pr is None:
                continue
            if did:
                in_cohort.append((rec, pr))
            else:
                integrity_errors += 1
                _add_reason(blocking_reasons, missing_reason)
        return by_id, in_cohort

    all_dispatches_by_id, in_cohort_dispatches = _index_by_id(
        dispatch_list, "missing_dispatch_id"
    )
    all_receipts_by_id, in_cohort_receipts = _index_by_id(
        receipt_list, "missing_review_receipt_dispatch_id"
    )

    matched_dispatch_ids: set[str] = set()
    mismatch_recorded_dispatch_ids: set[str] = set()
    matched_attempts: list[_MatchedTier1Attempt] = []
    unmatched_dispatches = 0
    unmatched_receipts = 0

    for dispatch, pr in in_cohort_dispatches:
        did = str(dispatch.get("dispatch_id") or "").strip()
        role = str(dispatch.get("role") or "").strip().lower()
        d_sha = _norm_sha(dispatch.get("head_sha"))
        assert d_sha is not None

        _bind_pr_ab_metadata(pr.number, *_trial_metadata(dispatch))

        if role in PRE_REVIEW_ROLES:
            pr_pre_review_runs[pr.number] += 1
            continue
        if role not in TIER1_REVIEW_ROLES:
            integrity_errors += 1
            _add_reason(blocking_reasons, "unknown_dispatch_role")
            continue

        answers = all_receipts_by_id.get(did, [])
        local = [rec for rec in answers if rec.get("repo_id") == repo_id]
        if not answers:
            unmatched_dispatches += 1
            continue

        receipt = (local or answers)[0]
        if receipt.get("repo_id") != repo_id or _norm_sha(receipt.get("head_sha")) != d_sha:
            integrity_errors += 1
            mismatch_recorded_dispatch_ids.add(did)
            _add_reason(blocking_reasons, "dispatch_receipt_key_mismatch")
            unmatched_dispatches += 1
            continue

        # Only a counted Tier 1 receipt with a verdict is evidence of a review.
        r_role = str(receipt.get("role") or "").strip().lower()
        if (r_role and r_role not in TIER1_REVIEW_ROLES) or any(
            rec.get("counts_as_tier1_review") not in (None, True)
            for rec in (dispatch, receipt)
        ):
            integrity_errors += 1
            _add_reason(blocking_reasons, "ineligible_tier1_review_receipt")
            unmatched_dispatches += 1
            continue
        verdict = _norm_verdict(receipt.get("verdict"))
        if verdict is None:
            integrity_errors += 1
            _add_reason(blocking_reasons, "missing_review_verdict")
            unmatched_dispatches += 1
            continue

        # Cross-lab independence provenance check (Policy v1.5 Hard Invariant #2).
        # A review that cannot show two different known labs is not counted.
        producer_lab = _norm_lab(receipt.get("producer_lab"))
        reviewer_lab = _norm_lab(receipt.get("reviewer_lab"))
        if producer_lab is None or reviewer_lab is None or producer_lab == reviewer_lab:
            integrity_errors += 1
            _add_reason(
                blocking_reasons,
                "missing_review_receipt_lab_provenance"
                if producer_lab is None or reviewer_lab is None
                else "same_lab_tier1_review_receipt",
            )
            unmatched_dispatches += 1
            continue

        matched_dispatch_ids.add(did)
        round_raw = receipt.get("round_index")
        if round_raw is None:
            round_raw = dispatch.get("round_index")
        round_index = int(round_raw) if round_raw is not None else None

        matched_attempts.append(
            _MatchedTier1Attempt(
                dispatch_id=did,
                repo_id=repo_id,
                head_sha=d_sha,
                pr_number=pr.number,
                verdict=verdict,
                timestamp_dt=_extract_timestamp_key(receipt, dispatch),
                round_index=round_index,
            )
        )
        pr_tier1_attempts_count[pr.number] += 1

    for receipt, _pr in in_cohort_receipts:
        did = str(receipt.get("dispatch_id") or "").strip()
        if did in matched_dispatch_ids:
            continue
        role = str(receipt.get("role") or "").strip().lower()
        if role in PRE_REVIEW_ROLES or _record_key(receipt) in pre_review_keys:
            continue
        # Detect cross-key mismatch when the dispatch exists outside the cohort scope.
        if did not in mismatch_recorded_dispatch_ids and any(
            _role(other) in TIER1_REVIEW_ROLES
            and (
                other.get("repo_id") != repo_id
                or _norm_sha(other.get("head_sha")) != _norm_sha(receipt.get("head_sha"))
            )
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
    distinct_reviewed_heads = len({(a.repo_id, a.head_sha) for a in matched_attempts})
    repeat_review_attempts_on_same_head = (
        total_review_attempts - distinct_reviewed_heads
    )

    # Compute post_block_reviewed_commits per PR (distinct commits reviewed after
    # a prior blocking verdict on a different commit of the same PR).
    attempts_by_pr: dict[int, list[_MatchedTier1Attempt]] = {}
    for attempt in matched_attempts:
        attempts_by_pr.setdefault(attempt.pr_number, []).append(attempt)

    post_block_reviewed_commits = 0
    for pr_num, pr_attempts in attempts_by_pr.items():
        pr = pr_by_number[pr_num]
        commit_pos = {sha: i for i, sha in enumerate(pr.commit_shas)}
        timed = all(a.timestamp_dt is not None for a in pr_attempts)
        rounds = all(a.round_index is not None for a in pr_attempts)
        # Time first, then round, then commit order. Reviews that still tie are of the
        # same commit, where order changes nothing, so input order never matters.
        ordered = sorted(
            pr_attempts,
            key=lambda a: (
                a.timestamp_dt.timestamp() if timed and a.timestamp_dt else 0.0,
                a.round_index if rounds and a.round_index is not None else 0,
                commit_pos.get(a.head_sha, len(commit_pos)),
            ),
        )

        prior_blocked_shas: set[str] = set()
        post_block_commits_for_pr: set[str] = set()
        for attempt in ordered:
            if any(b_sha != attempt.head_sha for b_sha in prior_blocked_shas):
                post_block_commits_for_pr.add(attempt.head_sha)
            if attempt.verdict in BLOCKING_VERDICTS:
                prior_blocked_shas.add(attempt.head_sha)
        post_block_reviewed_commits += len(post_block_commits_for_pr)

    if (
        r7_scorecard is not None
        and r7_scorecard.get("distinct_reviewed_heads") is not None
    ):
        r7_undercount_delta = total_review_attempts - int(
            r7_scorecard["distinct_reviewed_heads"]
        )
    else:
        r7_undercount_delta = repeat_review_attempts_on_same_head

    # 3. Join 2 (mk-dtb2x.2.1): post-merge escaped defects.
    p0_p1_count = 0
    p2_p3_count = 0
    unmatched_or_premerge_escapes = 0

    for esc in escape_list:
        esc_repo_id = esc.get("repo_id")
        esc_sha = _norm_sha(esc.get("merged_head_sha"))
        severity = str(esc.get("severity") or "").strip().upper()
        escape_kind = str(esc.get("escape_kind") or "").strip().lower()
        discovered_raw = esc.get("discovered_utc")

        if severity not in ESCAPE_SEVERITIES or escape_kind not in ESCAPE_KINDS:
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "invalid_escape_record")
            continue

        if esc_repo_id != repo_id or not esc_sha or esc_sha not in cohort_shas:
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "unmatched_or_premerge_escape")
            continue

        try:
            discovered_dt = parse_utc(discovered_raw)  # type: ignore[arg-type]
        except (ValueError, TypeError):
            unmatched_or_premerge_escapes += 1
            integrity_errors += 1
            _add_reason(blocking_reasons, "invalid_escape_record")
            continue

        owners = prs_by_sha[esc_sha]
        if esc.get("pr_number") is not None:
            named_esc = str(esc["pr_number"]).strip()
            owners = {n for n in owners if str(n) == named_esc}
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

        if discovered_dt < pr.merged_dt:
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
        rec_repo_id = rec.get("repo_id")
        if rec_repo_id is not None and rec_repo_id != repo_id:
            continue

        target_pr: _NormalizedPR | None = None
        rec_pr_num = rec.get("pr_number")
        if rec_pr_num is None:
            rec_pr_num = rec.get("number")
        if rec_pr_num is not None:
            # A record that names a PR belongs to that PR or to none in this window.
            target_pr = pr_by_number.get(int(rec_pr_num))
        else:
            rec_sha = _norm_sha(
                rec.get("head_sha")
                or rec.get("headRefOid")
                or rec.get("merge_commit_sha")
            )
            target_pr, token_ambiguous = _pr_for_commit(rec_sha)
            if token_ambiguous:
                integrity_errors += 1
                _add_reason(blocking_reasons, "ambiguous_shared_commit")

        if target_pr is None:
            continue

        wt = rec.get("weighted_tokens")
        if wt is None:
            # Explicit unknown token record: never zero-fill, but preserve unverified Codex flag.
            if rec.get("codex_weighted_verified") is False:
                any_unverified_codex = True
            continue
        if isinstance(wt, bool) or not isinstance(wt, (int, float)) or wt < 0:
            integrity_errors += 1
            _add_reason(blocking_reasons, "invalid_weighted_tokens")
            continue

        weighted_token_counts.append(float(wt))
        attributed_pr_numbers.add(target_pr.number)

        provider_val = str(
            rec.get("provider") or rec.get("lab") or ""
        ).strip().lower()
        is_explicit_non_codex = provider_val in EXPLICIT_NON_CODEX_PROVIDERS
        cwv = rec.get("codex_weighted_verified")
        if cwv is True:
            verified_codex_records += 1
        elif cwv is False:
            any_unverified_codex = True
        elif not is_explicit_non_codex:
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
        and merged_pr_count > 0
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


def _load_json_list(path: Path | None, wrapper_key: str) -> list[dict[str, Any]]:
    if path is None:
        return []
    raw = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_nonfinite)
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get(wrapper_key), list):
        return raw[wrapper_key]
    raise ValueError(f"Expected JSON array in {path}")


def _load_json_obj(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    raw = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_nonfinite)
    if not isinstance(raw, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return raw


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
            cohort = _load_json_obj(args.cohort)
            assert cohort is not None
            summary = verify_t0_cohort(cohort)
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0

        if args.command == "collect":
            cohort = _load_json_obj(args.cohort)
            assert cohort is not None
            verify_t0_cohort(cohort)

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
                merged_prs=_load_json_list(args.merged_prs, "merged_prs"),
                dispatch_receipts=_load_json_list(
                    args.dispatch_receipts, "dispatch_receipts"
                ),
                review_receipts=_load_json_list(
                    args.review_receipts, "review_receipts"
                ),
                escapes=_load_json_list(args.escapes, "escapes"),
                token_records=_load_json_list(args.token_records, "token_records"),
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
