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

Pure Python stdlib + jsonschema (Draft202012Validator). Zero network calls.
"""

from __future__ import annotations

import argparse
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


def _gate_eligible(rec: dict[str, Any]) -> bool:
    """False for experiment evidence, which is never an ordinary review.

    Same rule as _review_receipt_gate_eligible in scripts/lib-review-receipt.sh;
    a test runs both on the same records.
    """
    route = rec.get("resolved_route")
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
    experiment_ids = {
        _dispatch_id(rec) for rec in (*dispatches, *receipts) if not _gate_eligible(rec)
    } - {""}

    def usable(rec: dict[str, Any]) -> bool:
        return _gate_eligible(rec) and _dispatch_id(rec) not in experiment_ids

    others = [rec for rec in dispatches if _role(rec) in NON_REVIEW_ROLES]
    reviews = [
        rec
        for rec in dispatches
        if _role(rec) in PRE_REVIEW_ROLES
        or (_role(rec) not in NON_REVIEW_ROLES and usable(rec))
    ]
    review_ids = {_dispatch_id(rec) for rec in reviews} - {""}
    other_ids = {_dispatch_id(rec) for rec in others} - {""}
    # A receipt that answers a review dispatch stays, so a contradiction still shows.
    kept_receipts = [
        rec
        for rec in receipts
        if usable(rec)
        and (
            _dispatch_id(rec) in review_ids
            or not (_role(rec) in NON_REVIEW_ROLES or _dispatch_id(rec) in other_ids)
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
    input_order: int


def _normalize_pr(raw: dict[str, Any]) -> _NormalizedPR | None:
    merged_raw = raw.get("mergedAt") or raw.get("merged_at")
    if not merged_raw:
        return None
    created_raw = raw.get("createdAt") or raw.get("created_at")
    if not created_raw:
        raise ValueError(f"Merged PR missing createdAt/created_at: {raw!r}")

    pr_num_raw = raw.get("number")
    if pr_num_raw is None:
        pr_num_raw = raw.get("pr_number")
    if pr_num_raw is None:
        raise ValueError(f"Merged PR missing number/pr_number: {raw!r}")
    pr_number = int(pr_num_raw)

    head_sha = _norm_sha(raw.get("headRefOid") or raw.get("head_sha"))
    if not head_sha:
        raise ValueError(f"Merged PR #{pr_number} missing headRefOid/head_sha")

    merge_commit_raw = raw.get("mergeCommit")
    if isinstance(merge_commit_raw, dict):
        merge_commit_sha = _norm_sha(merge_commit_raw.get("oid"))
    else:
        merge_commit_sha = _norm_sha(
            merge_commit_raw
            or raw.get("merge_commit_sha")
            or raw.get("merged_head_sha")
        )

    commits_ordered: list[str] = []
    raw_commits = raw.get("commit_shas")
    if raw_commits is None:
        raw_commits = raw.get("commits")
    if isinstance(raw_commits, list):
        for entry in raw_commits:
            if isinstance(entry, dict):
                sha = _norm_sha(entry.get("oid") or entry.get("sha"))
            else:
                sha = _norm_sha(entry)
            if sha and sha not in commits_ordered:
                commits_ordered.append(sha)
    if head_sha not in commits_ordered:
        commits_ordered.append(head_sha)
    if merge_commit_sha and merge_commit_sha not in commits_ordered:
        commits_ordered.append(merge_commit_sha)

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
        commit_shas=tuple(commits_ordered),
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
    pre_review_dispatch_ids: set[str] = set()
    for rec in dispatch_list:
        role = str(rec.get("role") or "").strip().lower()
        if role in PRE_REVIEW_ROLES:
            if rec.get("counts_as_tier1_review", False) not in (None, False):
                raise ValueError("pre_review_claimed_tier1")
            did = str(rec.get("dispatch_id") or "").strip()
            if did:
                pre_review_dispatch_ids.add(did)
    for rec in receipt_list:
        role = str(rec.get("role") or "").strip().lower()
        did = str(rec.get("dispatch_id") or "").strip()
        if role in PRE_REVIEW_ROLES or did in pre_review_dispatch_ids:
            if rec.get("counts_as_tier1_review", False) not in (None, False):
                raise ValueError("pre_review_claimed_tier1")

    dispatch_list, receipt_list, other_dispatches = _split_review_records(
        dispatch_list, receipt_list
    )

    integrity_errors = 0
    blocking_reasons: list[str] = []

    if cohort_mode != "prospective":
        _add_reason(blocking_reasons, "retrospective_observational_only")

    # 1. Filter merged PRs strictly to [window_start_utc, window_end_utc).
    cohort_prs: list[_NormalizedPR] = []
    pr_by_number: dict[int, _NormalizedPR] = {}
    cohort_sha_to_prs: dict[str, list[_NormalizedPR]] = {}
    merged_sha_to_pr: dict[str, _NormalizedPR] = {}
    lead_times: list[float] = []

    for raw_pr in merged_prs:
        pr = _normalize_pr(raw_pr)
        if pr is None:
            continue
        if not (window_start_dt <= pr.merged_dt < window_end_dt):
            continue
        if pr.number in pr_by_number:
            integrity_errors += 1
            _add_reason(blocking_reasons, "duplicate_merged_pr_number")
            continue
        lead_seconds = (pr.merged_dt - pr.created_dt).total_seconds()
        if lead_seconds < 0:
            integrity_errors += 1
            _add_reason(blocking_reasons, "negative_pr_lead_time")
            continue

        cohort_prs.append(pr)
        pr_by_number[pr.number] = pr
        lead_times.append(lead_seconds)

        for sha in dict.fromkeys(pr.commit_shas):
            cohort_sha_to_prs.setdefault(sha, []).append(pr)
        merged_sha_to_pr[pr.head_sha] = pr
        if pr.merge_commit_sha:
            merged_sha_to_pr[pr.merge_commit_sha] = pr

    def _pr_for_commit(sha: str | None) -> _NormalizedPR | None:
        """Return the one PR a commit belongs to, whatever order PRs arrived in.

        Stacked PRs share commits, so the PR headed at the commit wins. None means
        no PR, or no single PR, can be named.
        """
        candidates = cohort_sha_to_prs.get(sha or "", [])
        if len(candidates) > 1:
            candidates = [pr for pr in candidates if pr.head_sha == sha]
        return candidates[0] if len(candidates) == 1 else None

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

    def _bind_dispatch_ab_metadata(dispatch: dict[str, Any], pr: _NormalizedPR) -> None:
        arm_raw = dispatch.get("pre_review_trial_arm")
        arm = arm_raw.strip().lower() if isinstance(arm_raw, str) else None
        match_raw = dispatch.get("prospective_match_id")
        match_id = match_raw.strip() if isinstance(match_raw, str) else None
        _bind_pr_ab_metadata(pr.number, arm or None, match_id or None)

    for pr in cohort_prs:
        _bind_pr_ab_metadata(pr.number, pr.pre_review_trial_arm, pr.prospective_match_id)

    # Author, shadow and specialist runs may carry a PR's trial arm. Read it only
    # where the commit names one PR; otherwise the record says nothing.
    for dispatch in other_dispatches:
        if dispatch.get("repo_id") == repo_id:
            other_pr = _pr_for_commit(_norm_sha(dispatch.get("head_sha")))
            if other_pr is not None:
                _bind_dispatch_ab_metadata(dispatch, other_pr)

    # 2. Join 1 (mk-dtb2x.2.1): dispatch_receipts <-> review_receipts scoped to cohort.
    # Both halves of a review share any PR number either one names.
    named_prs_by_id: dict[str, set[Any]] = {}
    for rec in (*dispatch_list, *receipt_list):
        if rec.get("repo_id") == repo_id and rec.get("pr_number") is not None:
            did = str(rec.get("dispatch_id") or "").strip()
            named_prs_by_id.setdefault(did, set()).add(str(rec["pr_number"]).strip())

    def _pr_for_review_record(rec: dict[str, Any]) -> _NormalizedPR | None:
        """Resolve a dispatch or receipt to its cohort PR; None if out of scope."""
        nonlocal integrity_errors
        sha = _norm_sha(rec.get("head_sha"))
        if rec.get("repo_id") != repo_id or sha not in cohort_sha_to_prs:
            return None
        named = named_prs_by_id.get(str(rec.get("dispatch_id") or "").strip(), set())
        if len(named) > 1 or not all(n.isdecimal() for n in named):
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_review_pr_number")
            return None
        if named:
            number = int(next(iter(named)))
            if number not in pr_by_number:
                return None  # A PR outside the window that shares this commit.
            if pr_by_number[number] in cohort_sha_to_prs[sha]:
                return pr_by_number[number]
            integrity_errors += 1
            _add_reason(blocking_reasons, "conflicting_review_pr_number")
            return None
        pr = _pr_for_commit(sha)
        if pr is None:
            integrity_errors += 1
            _add_reason(blocking_reasons, "ambiguous_shared_commit")
        return pr

    other_dispatch_ids = {
        _dispatch_id(rec) for rec in other_dispatches if rec.get("repo_id") == repo_id
    } - {""}
    all_dispatches_by_id: dict[str, dict[str, Any]] = {}
    in_cohort_dispatches: list[tuple[int, dict[str, Any], _NormalizedPR]] = []
    for idx, rec in enumerate(dispatch_list):
        did = str(rec.get("dispatch_id") or "").strip()
        rec_pr = _pr_for_review_record(rec)
        in_cohort = rec_pr is not None

        if did in all_dispatches_by_id or did in other_dispatch_ids:
            if in_cohort:
                integrity_errors += 1
                _add_reason(blocking_reasons, "duplicate_dispatch_id")
            continue
        if did:
            all_dispatches_by_id[did] = rec
        elif in_cohort:
            integrity_errors += 1
            _add_reason(blocking_reasons, "missing_dispatch_id")
            continue

        if rec_pr is not None:
            in_cohort_dispatches.append((idx, rec, rec_pr))

    all_receipts_by_id: dict[str, tuple[int, dict[str, Any]]] = {}
    in_cohort_receipts: list[tuple[int, dict[str, Any], _NormalizedPR]] = []
    for idx, rec in enumerate(receipt_list):
        did = str(rec.get("dispatch_id") or "").strip()
        rec_pr = _pr_for_review_record(rec)
        in_cohort = rec_pr is not None

        if did in all_receipts_by_id:
            if in_cohort:
                integrity_errors += 1
                _add_reason(blocking_reasons, "duplicate_review_receipt_dispatch_id")
            continue
        if did:
            all_receipts_by_id[did] = (idx, rec)
        elif in_cohort:
            integrity_errors += 1
            _add_reason(blocking_reasons, "missing_review_receipt_dispatch_id")
            continue

        if rec_pr is not None:
            in_cohort_receipts.append((idx, rec, rec_pr))

    matched_dispatch_ids: set[str] = set()
    mismatch_recorded_dispatch_ids: set[str] = set()
    matched_attempts: list[_MatchedTier1Attempt] = []
    unmatched_dispatches = 0
    unmatched_receipts = 0

    for _d_idx, dispatch, pr in in_cohort_dispatches:
        did = str(dispatch.get("dispatch_id") or "").strip()
        role = str(dispatch.get("role") or "").strip().lower()
        d_sha = _norm_sha(dispatch.get("head_sha"))
        assert d_sha is not None

        _bind_dispatch_ab_metadata(dispatch, pr)

        if role in PRE_REVIEW_ROLES:
            pr_pre_review_runs[pr.number] += 1
            continue
        if role not in TIER1_REVIEW_ROLES:
            integrity_errors += 1
            _add_reason(blocking_reasons, "unknown_dispatch_role")
            continue

        receipt_entry = all_receipts_by_id.get(did)
        if receipt_entry is None:
            unmatched_dispatches += 1
            continue

        r_idx, receipt = receipt_entry
        r_repo_id = receipt.get("repo_id")
        r_sha = _norm_sha(receipt.get("head_sha"))
        if r_repo_id != repo_id or r_sha != d_sha:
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
        verdict_raw = receipt.get("verdict")
        verdict = verdict_raw.strip().lower() if isinstance(verdict_raw, str) else ""
        if verdict in ("", "unknown"):
            integrity_errors += 1
            _add_reason(blocking_reasons, "missing_review_verdict")
            unmatched_dispatches += 1
            continue

        # Cross-lab independence provenance check (Policy v1.5 Hard Invariant #2).
        producer_lab = str(receipt.get("producer_lab") or "").strip().lower()
        reviewer_lab = str(receipt.get("reviewer_lab") or "").strip().lower()
        if not producer_lab or not reviewer_lab:
            integrity_errors += 1
            _add_reason(blocking_reasons, "missing_review_receipt_lab_provenance")
        elif producer_lab == reviewer_lab:
            integrity_errors += 1
            _add_reason(blocking_reasons, "same_lab_tier1_review_receipt")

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
                input_order=r_idx,
            )
        )
        pr_tier1_attempts_count[pr.number] += 1

    for _r_idx, receipt, _pr in in_cohort_receipts:
        did = str(receipt.get("dispatch_id") or "").strip()
        if did in matched_dispatch_ids:
            continue
        role = str(receipt.get("role") or "").strip().lower()
        if role in PRE_REVIEW_ROLES or did in pre_review_dispatch_ids:
            continue
        # Detect cross-key mismatch when the dispatch exists outside the cohort scope.
        other_dispatch = all_dispatches_by_id.get(did)
        if other_dispatch is not None and did not in mismatch_recorded_dispatch_ids:
            other_role = str(other_dispatch.get("role") or "").strip().lower()
            if other_role in TIER1_REVIEW_ROLES:
                o_sha = _norm_sha(other_dispatch.get("head_sha"))
                r_sha = _norm_sha(receipt.get("head_sha"))
                if other_dispatch.get("repo_id") != repo_id or o_sha != r_sha:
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
        if all(a.timestamp_dt is not None for a in pr_attempts):
            ordered = sorted(
                pr_attempts, key=lambda a: (a.timestamp_dt, a.input_order)  # type: ignore[arg-type]
            )
        elif all(a.round_index is not None for a in pr_attempts):
            ordered = sorted(
                pr_attempts, key=lambda a: (a.round_index, a.input_order)  # type: ignore[arg-type]
            )
        else:
            ordered = sorted(
                pr_attempts,
                key=lambda a: (commit_pos.get(a.head_sha, len(commit_pos)), a.input_order),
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

        if esc_repo_id != repo_id or not esc_sha or esc_sha not in merged_sha_to_pr:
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

        pr = merged_sha_to_pr[esc_sha]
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
    attributed_weighted_tokens = 0.0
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
            target_pr = _pr_for_commit(rec_sha)
            if target_pr is None and rec_sha in cohort_sha_to_prs:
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

        attributed_weighted_tokens += float(wt)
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
            "attributed_weighted_tokens": round(attributed_weighted_tokens, 6),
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
