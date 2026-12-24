#!/usr/bin/env python3
"""Deterministic offline tests for Elench Milestone 2 Track A Baseline Collector.

Verifies:
  - elench-baseline-input.schema.json: one exact input format, everything else is refused
  - baseline_schema.json (Draft 2020-12, additionalProperties: false, structural guards)
  - t0-clavain-cohort.json frozen T0 metadata & exact pre-T0 observational fixture stats
  - Half-open [window_start_utc, window_end_utc) filtering & linear percentile interpolation
  - Retrospective observational guard (baseline_ready_for_trial == False)
  - Join 1 (mk-dtb2x.2.1): repeat-review undercount fix, post-block commits, r7_undercount_delta
  - Join 2 (mk-dtb2x.2.1): post-merge escaped defects & pre-merge/unmatched rejection
  - Token & weighted cost accounting: honest unverified Codex status & unknown denominators
  - Pre-review A/B matched pairs (mk-dtb2x.4) & fail-closed pre_review_claimed_tier1 guard
  - Real public clavain_public_merged_prs_sample.json replay
  - run_baseline_cli (verify-t0, collect --json, collect --markdown, fail-closed errors)

Zero network calls, zero live host mutations, zero Codex spend.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import random
import subprocess
import sys
from typing import Any
import uuid

import jsonschema
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from elench import baseline  # noqa: E402
from elench.baseline import (  # noqa: E402
    BASELINE_SCHEMA_PATH,
    INPUT_SCHEMA_PATH,
    collect_baseline,
    format_markdown_report,
    linear_percentile,
    load_baseline_schema,
    parse_utc,
    run_baseline_cli,
    validate_baseline_artifact,
    verify_t0_cohort,
)

FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "elench"
T0_COHORT_PATH = FIXTURES_DIR / "t0-clavain-cohort.json"
CLAVAIN_FIXTURE_PATH = FIXTURES_DIR / "clavain_public_merged_prs_sample.json"

RECEIPT_LIB = REPO_ROOT / "scripts" / "lib-review-receipt.sh"

REPO_NAME = "mistakeknot/Clavain"
REPO_ID = 1151593132
INPUT_SCHEMA = json.loads(INPUT_SCHEMA_PATH.read_text(encoding="utf-8"))
WIN_START = "2026-12-18T22:17:00Z"
WIN_END = "2026-12-25T22:17:00Z"


def _sha(seed: str) -> str:
    return (seed * 40)[:40]


def _id(name: str) -> str:
    """A dispatch ID in the form uuidgen writes, the same for the same name."""
    return str(uuid.uuid5(uuid.NAMESPACE_OID, name))


def _make_pr(
    number: int,
    created_at: str,
    merged_at: str | None,
    head_sha: str,
    merge_sha: str | None = None,
    *,
    commit_shas: list[str] | None = None,
    title: str = "synthetic PR title that must never leak",
    pre_review_trial_arm: str | None = None,
    prospective_match_id: str | None = None,
) -> dict[str, Any]:
    pr: dict[str, Any] = {
        "baseRefName": "main",
        "number": number,
        "createdAt": created_at,
        "mergedAt": merged_at,
        "headRefOid": head_sha,
        "mergeCommit": {"oid": merge_sha or head_sha} if merged_at else None,
        "commits": [{"oid": sha} for sha in commit_shas or [head_sha]],
        "title": title,
    }
    if pre_review_trial_arm is not None:
        pr["pre_review_trial_arm"] = pre_review_trial_arm
    if prospective_match_id is not None:
        pr["prospective_match_id"] = prospective_match_id
    return pr


def _make_review(
    name: str, head_sha: str, round_index: int = 1
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One matched cross-lab Tier 1 dispatch and its receipt."""
    key = {
        "dispatch_id": _id(name),
        "repo_id": REPO_ID,
        "head_sha": head_sha,
        "role": "tier1_reviewer",
        "round_index": round_index,
    }
    return (
        key,
        {**key, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
    )


def test_baseline_schema_is_valid_draft_2020_12_and_strict() -> None:
    schema = load_baseline_schema(BASELINE_SCHEMA_PATH)
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"

    # Every object $def must enforce additionalProperties: false.
    for def_name, def_schema in schema["$defs"].items():
        if def_schema.get("type") == "object":
            assert def_schema.get("additionalProperties") is False, (
                f"$defs.{def_name} missing additionalProperties: false"
            )

    # Valid prospective report baseline.
    pr1 = _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T01:00:00Z", _sha("a"))
    dispatch, receipt = _make_review("d-401", _sha("a"))
    valid_report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=[pr1],
        dispatch_receipts=[dispatch],
        review_receipts=[receipt],
    )
    validate_baseline_artifact(valid_report)
    assert valid_report["baseline_ready_for_trial"] is True

    # Unknown property rejected.
    extra_key = copy.deepcopy(valid_report)
    extra_key["unexpected_field"] = 123
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(extra_key)

    # Structural guard: retrospective mode CANNOT claim baseline_ready_for_trial: true.
    bad_retro = copy.deepcopy(valid_report)
    bad_retro["cohort_mode"] = "retrospective_observational_only"
    bad_retro["baseline_ready_for_trial"] = True
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(bad_retro)

    # Structural guard: integrity_errors > 0 CANNOT claim baseline_ready_for_trial: true.
    bad_err = copy.deepcopy(valid_report)
    bad_err["integrity_errors"] = 1
    bad_err["baseline_ready_for_trial"] = True
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(bad_err)

    # Structural guard: merged_pr_count == 0 CANNOT claim baseline_ready_for_trial: true.
    bad_empty = copy.deepcopy(valid_report)
    bad_empty["merged_pr_count"] = 0
    bad_empty["baseline_ready_for_trial"] = True
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(bad_empty)

    # Structural guard: any_pre_review_counted_as_tier1 MUST be const false.
    bad_pre = copy.deepcopy(valid_report)
    bad_pre["pre_review_ab_summary"]["any_pre_review_counted_as_tier1"] = True
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(bad_pre)


def test_t0_clavain_cohort_manifest_and_observational_stats_match_fixture() -> None:
    cohort = json.loads(T0_COHORT_PATH.read_text(encoding="utf-8"))
    summary = verify_t0_cohort(cohort)
    assert summary["valid"] is True

    assert cohort["schema_version"] == "elench.baseline_cohort_t0.v1"
    assert cohort["repo_full_name"] == "mistakeknot/Clavain"
    assert cohort["repo_id"] == 1151593132
    assert cohort["repo_graphql_id"] == "R_kgDORKPqrA"
    assert cohort["t0_utc"] == "2026-12-18T22:17:00Z"
    assert cohort["window_start_utc"] == "2026-12-18T22:17:00Z"
    assert cohort["window_end_utc"] == "2026-12-25T22:17:00Z"
    assert cohort["main_head_sha"] == "f1f9a6c9c892d17c401cbf0976b479c6c8503b74"
    assert cohort["comparator_repos_12"]["preserved_separately"] is True
    assert cohort["comparator_repos_12"]["expected_repo_count"] == 12
    assert cohort["pre_t0_observational_summary"]["prospective_eligible"] is False

    # Schema must reject flipping prospective_eligible to true.
    tampered = copy.deepcopy(cohort)
    tampered["pre_t0_observational_summary"]["prospective_eligible"] = True
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(tampered)

    # Recompute exact observational statistics from the real public fixture.
    fixture_prs = json.loads(CLAVAIN_FIXTURE_PATH.read_text(encoding="utf-8"))
    lead_times = sorted(
        (parse_utc(p["mergedAt"]) - parse_utc(p["createdAt"])).total_seconds()
        for p in fixture_prs
    )
    by_merged = sorted(fixture_prs, key=lambda p: parse_utc(p["mergedAt"]))

    obs = cohort["pre_t0_observational_summary"]
    assert obs["merged_pr_count"] == len(fixture_prs) == 25
    assert obs["oldest_pr_number"] == by_merged[0]["number"] == 257
    assert obs["oldest_merged_at_utc"] == by_merged[0]["mergedAt"]
    assert obs["newest_pr_number"] == by_merged[-1]["number"] == 306
    assert obs["newest_merged_at_utc"] == by_merged[-1]["mergedAt"]
    assert obs["newest_merge_commit_sha"] == by_merged[-1]["mergeCommit"]["oid"]
    assert obs["lead_time_seconds"]["p50"] == linear_percentile(lead_times, 50.0) == 25138.0
    assert obs["lead_time_seconds"]["p95"] == linear_percentile(lead_times, 95.0) == 447340.6
    assert obs["lead_time_seconds"]["total"] == round(sum(lead_times), 6) == 1992739.0


def test_window_half_open_filtering_and_empty_cohort_blocks_trial() -> None:
    prs = [
        # Strictly before window_start -> excluded
        _make_pr(399, "2026-12-18T21:00:00Z", "2026-12-18T22:16:59Z", _sha("9")),
        # Exactly at window_start -> INCLUDED (half-open [start, end))
        _make_pr(400, "2026-12-18T22:07:00Z", WIN_START, _sha("1")),
        # Strictly inside -> INCLUDED (lead time = 1800s)
        _make_pr(401, "2026-12-20T00:00:00Z", "2026-12-20T00:30:00Z", _sha("2")),
        # Strictly inside -> INCLUDED (lead time = 3600s)
        _make_pr(402, "2026-12-21T00:00:00Z", "2026-12-21T01:00:00Z", _sha("3")),
        # Exactly at window_end -> EXCLUDED
        _make_pr(403, "2026-12-25T20:00:00Z", WIN_END, _sha("4")),
    ]
    dispatch, receipt = _make_review("d-401", _sha("2"))
    report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=[dispatch],
        review_receipts=[receipt],
    )
    assert report["merged_pr_count"] == 3
    # Lead times: [600.0, 1800.0, 3600.0] -> p50=1800.0, p95=1800 + 0.9*(3600-1800)=3420.0
    assert report["lead_time_seconds"]["p50"] == 1800.0
    assert report["lead_time_seconds"]["p95"] == 3420.0
    assert report["lead_time_seconds"]["total"] == 6000.0
    assert report["baseline_ready_for_trial"] is True

    # Empty window cohort blocks trial readiness cleanly.
    empty_report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=[prs[0], prs[-1]],
    )
    assert empty_report["merged_pr_count"] == 0
    assert empty_report["lead_time_seconds"] == {"p50": None, "p95": None, "total": 0.0}
    assert empty_report["escape_metrics"]["p0_p1_rate"] is None
    assert empty_report["escape_metrics"]["p2_p3_rate"] is None
    assert empty_report["token_metrics"]["coverage_ratio"] is None
    assert empty_report["baseline_ready_for_trial"] is False
    assert "empty_merged_pr_cohort" in empty_report["blocking_reasons"]


def test_merged_prs_without_matched_reviews_are_never_ready() -> None:
    reviewed, unreviewed = _sha("a"), _sha("b")
    prs = [
        _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", reviewed),
        _make_pr(402, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", unreviewed),
    ]
    dispatch, receipt = _make_review("d-401", reviewed)

    def collect(**kwargs: Any) -> dict[str, Any]:
        return collect_baseline(
            repo_full_name=REPO_NAME,
            repo_id=REPO_ID,
            window_start_utc=WIN_START,
            window_end_utc=WIN_END,
            merged_prs=prs,
            **kwargs,
        )

    # No records at all, or only one half of the join: no review evidence.
    for kwargs in (
        {},
        {"dispatch_receipts": [dispatch]},
        {"review_receipts": [receipt]},
    ):
        report = collect(**kwargs)
        assert report["baseline_ready_for_trial"] is False
        assert report["blocking_reasons"] == ["no_matched_review_attempts"]
        assert report["integrity_errors"] == 0
        assert report["review_metrics"]["reviewed_pr_count"] == 0
        assert "NOT READY (BLOCKED)" in format_markdown_report(report)

        # The schema refuses a hand-edited READY as well.
        tampered = copy.deepcopy(report)
        tampered["baseline_ready_for_trial"] = True
        with pytest.raises(jsonschema.ValidationError):
            validate_baseline_artifact(tampered)

    # One matched review is enough to be ready, and the report shows the coverage.
    partial = collect(dispatch_receipts=[dispatch], review_receipts=[receipt])
    assert partial["baseline_ready_for_trial"] is True
    assert partial["blocking_reasons"] == []
    assert partial["review_metrics"]["reviewed_pr_count"] == 1
    assert "`1 of 2`" in format_markdown_report(partial)

    # A READY report cannot claim zero reviewed PRs; older reports lack the field.
    older = copy.deepcopy(partial)
    del older["review_metrics"]["reviewed_pr_count"]
    validate_baseline_artifact(older)
    # Without that field, zero review attempts must still refuse READY by itself.
    older["review_metrics"]["total_review_attempts"] = 0
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(older)
    partial["review_metrics"]["reviewed_pr_count"] = 0
    with pytest.raises(jsonschema.ValidationError):
        validate_baseline_artifact(partial)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"counts_as_tier1_review": False}, "ineligible_tier1_review_receipt"),
        ({"reviewer_lab": "anthropic"}, "same_lab_tier1_review_receipt"),
    ],
)
def test_receipt_that_is_not_a_finished_tier1_review_is_not_evidence(
    change: dict[str, Any], reason: str
) -> None:
    head = _sha("a")
    dispatch, receipt = _make_review("d-401", head)
    report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=[_make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", head)],
        dispatch_receipts=[dispatch],
        review_receipts=[{**receipt, **change}],
    )
    assert report["baseline_ready_for_trial"] is False
    assert reason in report["blocking_reasons"]
    assert report["review_metrics"]["total_review_attempts"] == 0
    assert report["review_metrics"]["reviewed_pr_count"] == 0
    assert report["review_metrics"]["unmatched_dispatches"] == 1


def test_a_review_of_a_shared_commit_must_name_its_pr() -> None:
    a, b, shared = _sha("a"), _sha("b"), _sha("c")
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    prs = [
        _make_pr(401, *times, a, commit_shas=[shared, a]),
        _make_pr(402, *times, b, commit_shas=[shared, a, b]),
    ]

    def collect(*reviews: tuple[dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
        reports = [
            collect_baseline(
                repo_full_name=REPO_NAME,
                repo_id=REPO_ID,
                window_start_utc=WIN_START,
                window_end_utc=WIN_END,
                merged_prs=order,
                dispatch_receipts=[d for d, _ in reviews],
                review_receipts=[r for _, r in reviews],
            )
            for order in (prs, prs[::-1])
        ]
        assert reports[0]["review_metrics"] == reports[1]["review_metrics"]
        assert reports[0]["blocking_reasons"] == reports[1]["blocking_reasons"]
        return reports[0]

    def named(
        pair: tuple[dict[str, Any], dict[str, Any]], d_pr: Any = None, r_pr: Any = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        dispatch, receipt = (
            {**half, "pr_number": number} if number is not None else half
            for half, number in zip(pair, (d_pr, r_pr))
        )
        return dispatch, receipt

    # A PR number on either half of the review decides.
    report = collect(named(_make_review("d-a", a), 401), _make_review("d-b", b, 2))
    assert report["baseline_ready_for_trial"] is True
    assert report["review_metrics"]["reviewed_pr_count"] == 2
    for numbers in ((402, 402), (402, None), (None, 402)):
        report = collect(named(_make_review("d-a", a), *numbers), _make_review("d-b", b, 2))
        assert report["baseline_ready_for_trial"] is True
        assert report["review_metrics"]["reviewed_pr_count"] == 1

    # Nothing says which PR was reviewed, or the records contradict each other.
    # Being headed at the commit settles nothing: PR 402 contains PR 401's head.
    for pair, reason in (
        (_make_review("d-s", shared), "ambiguous_shared_commit"),
        (_make_review("d-a", a), "ambiguous_shared_commit"),
        (named(_make_review("d-a", a), 401, 402), "conflicting_run_pr_number"),
        (named(_make_review("d-b", b), 401, 401), "conflicting_run_pr_number"),
    ):
        report = collect(pair)
        assert report["baseline_ready_for_trial"] is False
        assert reason in report["blocking_reasons"]
        assert report["review_metrics"]["total_review_attempts"] == 0


def _collect(prs: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    return collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        **kwargs,
    )


def _reviewed_pr() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    return [_make_pr(401, *times, _sha("a"))], *_make_review("d-401", _sha("a"))


def _two_prs_sharing_a_commit() -> list[dict[str, Any]]:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    return [
        _make_pr(401, *times, _sha("a"), commit_shas=[_sha("c"), _sha("a")]),
        _make_pr(402, *times, _sha("b"), commit_shas=[_sha("c"), _sha("b")]),
    ]


def test_role_name_from_the_receipt_writer_counts_as_a_review() -> None:
    """Only the role name is the writer's; the records here are synthetic."""
    assert 'role: "cross-lab-review"' in RECEIPT_LIB.read_text(encoding="utf-8")
    prs, dispatch, receipt = _reviewed_pr()
    role = {"role": "cross-lab-review"}
    for halves in ((dispatch, receipt | role), (dispatch | role, receipt | role)):
        report = _collect(prs, dispatch_receipts=[halves[0]], review_receipts=[halves[1]])
        assert report["baseline_ready_for_trial"] is True
        assert report["review_metrics"]["total_review_attempts"] == 1


EXPERIMENT_MARKS: list[dict[str, Any]] = [
    {"experimental": True},
    {"gate_review_eligible": False},
    {"experiment_arm": "x"},
    {"policy_profile": "experiment-x"},
    {"resolved_route": {"policy_profile": "experiment-x"}},
]


@pytest.mark.parametrize("mark", EXPERIMENT_MARKS, ids=lambda m: next(iter(m)))
def test_experiment_evidence_is_dropped_whichever_half_carries_the_mark(
    mark: dict[str, Any],
) -> None:
    prs, dispatch, receipt = _reviewed_pr()
    real = _make_review("d-real", _sha("a"))
    for d_mark, r_mark in ((mark, {}), ({}, mark), (mark, mark)):
        dispatches, receipts = [dispatch | d_mark], [receipt | r_mark]
        report = _collect(prs, dispatch_receipts=dispatches, review_receipts=receipts)
        assert report["baseline_ready_for_trial"] is False
        assert report["blocking_reasons"] == ["no_matched_review_attempts"]
        assert report["review_metrics"]["unmatched_dispatches"] == 0
        assert report["review_metrics"]["unmatched_receipts"] == 0

        # It does not get in the way of a real review of the same commit either.
        report = _collect(
            prs,
            dispatch_receipts=[*dispatches, real[0]],
            review_receipts=[*receipts, real[1]],
        )
        assert report["baseline_ready_for_trial"] is True
        assert report["review_metrics"]["total_review_attempts"] == 1


def test_experiment_rule_matches_the_receipt_library(tmp_path: Path) -> None:
    from elench.baseline import _gate_eligible

    ordinary: list[dict[str, Any]] = [
        {},
        {"experimental": False, "gate_review_eligible": True, "experiment_arm": None},
        {"experimental": None, "gate_review_eligible": None},
        {"experimental": "true", "gate_review_eligible": "false"},
        {"policy_profile": "ordinary", "resolved_route": {"policy_profile": 3}},
        {"resolved_route": None},
    ]
    broken_routes = [{"resolved_route": route} for route in ([], 1, False, "broken")]
    records = [*EXPERIMENT_MARKS, {"experiment_arm": ""}, *broken_routes, *ordinary]
    paths = []
    for index, record in enumerate(records):
        paths.append(tmp_path / f"{index}.json")
        paths[-1].write_text(json.dumps(record), encoding="utf-8")
    script = (
        'source "$1"; shift; for f in "$@"; do '
        'if _review_receipt_gate_eligible "$f"; then echo yes; else echo no; fi; done'
    )
    answers = subprocess.run(
        ["bash", "-c", script, "bash", str(RECEIPT_LIB), *map(str, paths)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert answers == ["yes" if _gate_eligible(record) else "no" for record in records]
    assert answers.count("yes") == len(ordinary)


@pytest.mark.parametrize("role", ["author", "shadow", "specialist"])
def test_non_review_runs_do_not_block_unless_they_reuse_a_review_id(role: str) -> None:
    prs = _two_prs_sharing_a_commit()
    dispatch, receipt = _make_review("d-a", _sha("a"))
    other = {"repo_id": REPO_ID, "head_sha": _sha("c"), "role": role}
    report = _collect(
        prs,
        dispatch_receipts=[
            other | {"dispatch_id": _id("o-1"), "pr_number": 401},
            other | {"dispatch_id": _id("o-2"), "pr_number": 999},
            other | {"dispatch_id": _id("o-3")},
            dispatch,
        ],
        review_receipts=[other | {"dispatch_id": _id("o-1"), "pr_number": 402}, receipt],
    )
    assert report["blocking_reasons"] == []
    assert report["baseline_ready_for_trial"] is True
    assert report["review_metrics"]["total_review_attempts"] == 1
    assert report["review_metrics"]["unmatched_receipts"] == 0

    # Unless it uses the ID of a review: then nobody can say which run it was.
    clash = other | {"dispatch_id": _id("d-a"), "head_sha": _sha("a")}
    for order in ([clash, dispatch], [dispatch, clash]):
        report = _collect(prs, dispatch_receipts=order, review_receipts=[receipt])
        assert report["baseline_ready_for_trial"] is False
        assert "duplicate_dispatch_id" in report["blocking_reasons"]


def test_trial_arm_survives_on_author_and_experiment_pre_review_runs() -> None:
    prs, dispatch, receipt = _reviewed_pr()
    key = {"repo_id": REPO_ID, "head_sha": _sha("a")}
    author = {**key, "dispatch_id": _id("o-1"), "role": "author", "pre_review_trial_arm": "treatment"}
    pre = {**key, "dispatch_id": _id("p-1"), "role": "pre_review", "experimental": True}
    report = _collect(
        prs, dispatch_receipts=[author, pre, dispatch], review_receipts=[receipt]
    )
    assert report["baseline_ready_for_trial"] is True
    arm = report["pre_review_ab_summary"]["treatment_arm"]
    assert (arm["prs"], arm["pre_review_runs"], arm["counted_review_attempts"]) == (1, 1, 1)

    conflicting = {**author, "dispatch_id": _id("o-2"), "pre_review_trial_arm": "control"}
    report = _collect(
        prs, dispatch_receipts=[author, conflicting, dispatch], review_receipts=[receipt]
    )
    assert "conflicting_pre_review_arm_assignment" in report["blocking_reasons"]


def test_token_record_that_names_a_pr_outside_the_window_is_not_reassigned() -> None:
    dispatch, receipt = _make_review("d-a", _sha("a"))
    report = _collect(
        _two_prs_sharing_a_commit(),
        dispatch_receipts=[dispatch],
        review_receipts=[receipt],
        token_records=[{"repo_id": REPO_ID, "pr_number": 999, "weighted_tokens": 5}],
    )
    assert report["baseline_ready_for_trial"] is True
    assert report["token_metrics"]["attributed_pr_count"] == 0


def test_input_format_uses_the_same_words_as_the_collector() -> None:
    words = {name: set(item.get("enum", ())) for name, item in INPUT_SCHEMA["$defs"].items()}
    contract = REPO_ROOT / "config" / "elench-routing-contract.schema.json"
    routing = json.loads(contract.read_text(encoding="utf-8"))
    assert words["Lab"] == set(routing["$defs"]["LabName"]["enum"])
    assert words["Tier1Role"] == baseline.TIER1_REVIEW_ROLES
    assert words["OtherRole"] == baseline.PRE_REVIEW_ROLES | baseline.NON_REVIEW_ROLES
    assert baseline.BLOCKING_VERDICTS < words["Verdict"]
    providers = set(INPUT_SCHEMA["$defs"]["TokenRecord"]["properties"]["provider"]["enum"])
    assert baseline.EXPLICIT_NON_CODEX_PROVIDERS == providers - {"codex", "openai"}


@pytest.mark.parametrize("verdict", INPUT_SCHEMA["$defs"]["Verdict"]["enum"])
def test_every_accepted_verdict_is_a_finished_review(verdict: str) -> None:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    prs = [_make_pr(401, *times, _sha("b"), commit_shas=[_sha("a"), _sha("b")])]
    first, second = _make_review("d-1", _sha("a")), _make_review("d-2", _sha("b"), 2)
    report = _collect(
        prs,
        dispatch_receipts=[first[0], second[0]],
        review_receipts=[first[1] | {"verdict": verdict}, second[1]],
    )
    assert report["baseline_ready_for_trial"] is True
    assert report["review_metrics"]["total_review_attempts"] == 2
    passes = verdict in {"pass", "pass_with_notes", "approve", "approved"}
    assert report["review_metrics"]["post_block_reviewed_commits"] == int(not passes)


def test_trial_arm_goes_to_the_pr_the_run_names() -> None:
    dispatch, receipt = _make_review("d-a", _sha("a"))
    author = {"repo_id": REPO_ID, "role": "author", "dispatch_id": _id("o-1")}

    def arms(**extra: Any) -> tuple[int, int, int]:
        report = _collect(
            _two_prs_sharing_a_commit(),
            dispatch_receipts=[author | {"pre_review_trial_arm": "treatment"} | extra, dispatch],
            review_receipts=[receipt],
        )
        assert report["baseline_ready_for_trial"] is True
        summary = report["pre_review_ab_summary"]
        reviews = summary["treatment_arm"]["counted_review_attempts"]
        return summary["treatment_arm"]["prs"], summary["control_arm"]["prs"], reviews

    assert arms(head_sha=_sha("a")) == (1, 0, 1)
    # The number settles a shared commit. PR 401 has the review and 402 has none.
    assert arms(head_sha=_sha("c"), pr_number=401) == (1, 0, 1)
    assert arms(head_sha=_sha("c"), pr_number=402) == (1, 0, 0)
    assert arms(head_sha=_sha("b"), pr_number=402) == (1, 0, 0)
    # A number that belongs to no PR in the window: no arm.
    assert arms(head_sha=_sha("a"), pr_number=999) == (0, 0, 0)

    # The named PR does not list the commit: no arm, and the report says so. Commit
    # "d" is listed by no PR, as after a force push.
    for sha in ("a", "d"):
        run = {"head_sha": _sha(sha), "pr_number": 402, "pre_review_trial_arm": "treatment"}
        report = _collect(
            _two_prs_sharing_a_commit(),
            dispatch_receipts=[author | run, dispatch],
            review_receipts=[receipt],
        )
        assert report["blocking_reasons"] == ["conflicting_run_pr_number"]
        assert report["integrity_errors"] == 1
        assert report["pre_review_ab_summary"]["treatment_arm"]["prs"] == 0

    # An arm on a shared commit without a number is unclear, and says so.
    for extra, reasons in (
        ({"pre_review_trial_arm": "treatment"}, ["ambiguous_shared_commit"]),
        ({"prospective_match_id": "m-1"}, ["ambiguous_shared_commit"]),
        ({"pre_review_trial_arm": "off"}, []),
        ({}, []),
    ):
        report = _collect(
            _two_prs_sharing_a_commit(),
            dispatch_receipts=[author | {"head_sha": _sha("c")} | extra, dispatch],
            review_receipts=[receipt],
        )
        assert report["blocking_reasons"] == reasons


def test_experiment_records_only_hide_their_own_review() -> None:
    prs, dispatch, receipt = _reviewed_pr()
    mark = {"experimental": True}

    # The same ID in another repository is a different review.
    elsewhere = {"repo_id": 7}
    report = _collect(
        prs,
        dispatch_receipts=[dispatch | elsewhere | mark, dispatch],
        review_receipts=[receipt | elsewhere | mark, receipt],
    )
    assert report["baseline_ready_for_trial"] is True
    assert report["review_metrics"]["total_review_attempts"] == 1

    # Nor does an ordinary record elsewhere turn an experiment here into a review.
    report = _collect(
        prs,
        dispatch_receipts=[dispatch | elsewhere, dispatch | mark],
        review_receipts=[receipt | elsewhere, receipt | mark],
    )
    assert report["blocking_reasons"] == ["no_matched_review_attempts"]

    # In one repository the two records contradict each other: report it, count neither.
    for role in ("tier1_reviewer", "author", "pre_review"):
        twin = dispatch | mark | {"role": role}
        for dispatches in ([dispatch, twin], [twin, dispatch]):
            report = _collect(prs, dispatch_receipts=dispatches, review_receipts=[receipt])
            assert "duplicate_dispatch_id" in report["blocking_reasons"]
            assert report["review_metrics"]["total_review_attempts"] == 0
    blocked = receipt | mark | {"verdict": "changes_requested"}
    for receipts in ([receipt, blocked], [blocked, receipt]):
        report = _collect(prs, dispatch_receipts=[dispatch], review_receipts=receipts)
        assert "duplicate_review_receipt_dispatch_id" in report["blocking_reasons"]
        assert report["review_metrics"]["total_review_attempts"] == 0


@pytest.mark.parametrize("merged_at", ["2026-12-17T00:00:00Z", None], ids=["earlier", "unmerged"])
def test_review_of_a_pr_outside_the_window_is_not_moved_into_it(merged_at: str | None) -> None:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    a, b, shared = _sha("a"), _sha("b"), _sha("c")
    inside = _make_pr(401, *times, b, commit_shas=[shared, a, b])
    outside = _make_pr(300, "2026-12-16T00:00:00Z", merged_at, a, commit_shas=[shared, a])
    real = _make_review("d-real", b)

    for prs in ([inside, outside], [outside, inside]):
        # Unnamed records on a commit both PRs list are unclear, whoever is headed there.
        for sha in (a, shared):
            other = _make_review("d-other", sha, 2)
            report = _collect(
                prs, dispatch_receipts=[real[0], other[0]], review_receipts=[real[1], other[1]]
            )
            assert report["blocking_reasons"] == ["ambiguous_shared_commit"]
            assert report["review_metrics"]["total_review_attempts"] == 1
            tokens = {"repo_id": REPO_ID, "head_sha": sha, "weighted_tokens": 5}
            report = _collect(prs, token_records=[tokens])
            assert "ambiguous_shared_commit" in report["blocking_reasons"]
            assert report["token_metrics"]["attributed_pr_count"] == 0

            # A PR number settles it, and a review of the other PR stays out.
            for number, attempts in ((401, 2), (300, 1)):
                report = _collect(
                    prs,
                    dispatch_receipts=[real[0], other[0] | {"pr_number": number}],
                    review_receipts=[real[1], other[1]],
                )
                assert report["blocking_reasons"] == []
                assert report["review_metrics"]["total_review_attempts"] == attempts


def test_a_shared_commit_is_unclear_whichever_pr_is_headed_there() -> None:
    a, b = _sha("a"), _sha("b")
    dispatch, receipt = _make_review("d-a", a)
    early = ("2026-12-16T00:00:00Z", "2026-12-17T00:00:00Z")
    inside = ("2026-12-19T00:00:00Z", "2026-12-20T00:00:00Z")
    late = ("2026-12-26T00:00:00Z", "2026-12-27T00:00:00Z")
    for prs in (
        # An earlier PR's review must not become coverage of the one headed at A.
        [_make_pr(300, *early, b, commit_shas=[a, b]), _make_pr(401, *inside, a)],
        # Nor may a later PR headed at A take away the review of the earlier one.
        [_make_pr(401, *inside, b, commit_shas=[a, b]), _make_pr(500, *late, a)],
    ):
        report = _collect(prs, dispatch_receipts=[dispatch], review_receipts=[receipt])
        assert report["baseline_ready_for_trial"] is False
        assert "ambiguous_shared_commit" in report["blocking_reasons"]
        assert report["review_metrics"]["reviewed_pr_count"] == 0


def test_a_repeated_id_blocks_wherever_its_copies_point() -> None:
    a, b, outside = _sha("a"), _sha("b"), _sha("e")
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    prs = [
        _make_pr(401, *times, a),
        _make_pr(402, *times, b),
        _make_pr(300, "2026-12-16T00:00:00Z", "2026-12-17T00:00:00Z", outside),
    ]
    good, bad = _make_review("d-good", b), _make_review("d-bad", a)
    away = _make_review("d-bad", outside)
    author = {"repo_id": REPO_ID, "dispatch_id": _id("o-1"), "role": "author", "head_sha": a}
    blocked = away[1] | {"verdict": "changes_requested"}
    for dispatches, receipts, reason in (
        # Both receipts sit on a commit that no PR in the window lists.
        ([bad[0]], [away[1], blocked], "duplicate_review_receipt_dispatch_id"),
        # The copy names a PR outside the window; it must not redirect the real pair.
        ([bad[0], bad[0] | {"pr_number": 300}], [bad[1]], "duplicate_dispatch_id"),
        # No copy belongs to the window, or is a review at all.
        ([away[0], away[0]], [], "duplicate_dispatch_id"),
        ([author, author], [], "duplicate_dispatch_id"),
        ([author, author | {"experimental": True}], [], "duplicate_dispatch_id"),
    ):
        for step in (1, -1):
            report = _collect(
                prs,
                dispatch_receipts=[good[0], *dispatches][::step],
                review_receipts=[good[1], *receipts][::step],
            )
            assert report["blocking_reasons"] == [reason]
            assert report["integrity_errors"] == 1
            assert report["baseline_ready_for_trial"] is False
            # The unaffected review is still counted; nothing under the repeated ID is.
            assert report["review_metrics"]["total_review_attempts"] == 1
            assert report["review_metrics"]["unmatched_dispatches"] == 0

    # The same ID in another repository is another record.
    report = _collect(
        prs, dispatch_receipts=[good[0], good[0] | {"repo_id": 7}], review_receipts=[good[1]]
    )
    assert report["blocking_reasons"] == []


def test_a_review_cannot_name_a_known_pr_that_lacks_its_commit() -> None:
    dispatch, receipt = _make_review("d-1", _sha("a"))
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    early = ("2026-12-16T00:00:00Z", "2026-12-17T00:00:00Z")
    prs = [_make_pr(401, *times, _sha("a")), _make_pr(300, *early, _sha("e"))]
    # 300 is outside the window and does not list the commit; 999 is not known at all.
    for number, reasons in (
        (300, ["conflicting_run_pr_number", "no_matched_review_attempts"]),
        (999, ["no_matched_review_attempts"]),
    ):
        report = _collect(
            prs, dispatch_receipts=[dispatch | {"pr_number": number}], review_receipts=[receipt]
        )
        assert set(report["blocking_reasons"]) == set(reasons)
        assert report["review_metrics"]["total_review_attempts"] == 0

    # A PR supplied twice is an error even when only one copy is in the window.
    for order in (1, -1):
        report = _collect(
            [prs[0], prs[0] | {"mergedAt": early[1], "createdAt": early[0]}][::order],
            dispatch_receipts=[dispatch],
            review_receipts=[receipt],
        )
        assert "duplicate_merged_pr_number" in report["blocking_reasons"]
        assert report["baseline_ready_for_trial"] is False


def test_a_review_of_a_commit_no_pr_lists_is_reported_when_it_names_its_pr() -> None:
    prs, dispatch, receipt = _reviewed_pr()
    early = ("2026-12-16T00:00:00Z", "2026-12-17T00:00:00Z")
    prs.append(_make_pr(300, *early, _sha("e")))
    # The blocked first round was on a commit that a force push removed from the PR.
    old = _make_review("d-old", _sha("b"))
    old[1]["verdict"] = "block"
    dispatch, receipt = dispatch | {"round_index": 2}, receipt | {"round_index": 2}
    for d_pr, r_pr, reasons in (
        (401, None, ["conflicting_run_pr_number"]),
        (None, 401, ["conflicting_run_pr_number"]),
        (401, 300, ["conflicting_run_pr_number"]),
        # These are about another PR, or could be: no number, or not in the window.
        (None, None, []),
        (300, None, []),
        (999, 999, []),
    ):
        halves = [
            half if number is None else half | {"pr_number": number}
            for half, number in zip(old, (d_pr, r_pr))
        ]
        report = _collect(
            prs, dispatch_receipts=[dispatch, halves[0]], review_receipts=[receipt, halves[1]]
        )
        assert report["blocking_reasons"] == reasons
        assert report["baseline_ready_for_trial"] is not bool(reasons)
        assert report["review_metrics"]["total_review_attempts"] == 1


def test_round_numbers_order_the_reviews_of_a_pr() -> None:
    a, b = _sha("a"), _sha("b")
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    first, second = _make_review("d-1", b, 1), _make_review("d-2", a, 2)
    report = _collect(
        [_make_pr(401, *times, b, commit_shas=[a, b])],
        dispatch_receipts=[second[0], first[0]],
        review_receipts=[second[1], first[1] | {"verdict": "changes_requested"}],
    )
    # Commit order alone would put the pass on A before the block on B.
    assert report["review_metrics"]["post_block_reviewed_commits"] == 1


def test_no_copy_of_a_repeated_record_is_used() -> None:
    prs, dispatch, receipt = _reviewed_pr()
    blocked = receipt | {"verdict": "changes_requested"}
    moved = dispatch | {"head_sha": _sha("e")}
    for dispatches, receipts, reason in (
        ([dispatch], [receipt, blocked], "duplicate_review_receipt_dispatch_id"),
        ([dispatch, moved], [receipt], "duplicate_dispatch_id"),
    ):
        reports = [
            _collect(prs, dispatch_receipts=ds, review_receipts=rs)
            for ds, rs in ((dispatches, receipts), (dispatches[::-1], receipts[::-1]))
        ]
        assert reports[0] == reports[1]
        assert reason in reports[0]["blocking_reasons"]
        assert reports[0]["review_metrics"]["total_review_attempts"] == 0


def test_listed_commits_and_the_merge_commit_all_belong_to_a_pr() -> None:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    a, b, c = _sha("a"), _sha("b"), _sha("c")
    dispatch, receipt = _make_review("d-s", c)

    # PR 401 was merged as a commit that only PR 402 lists. Leaving out either
    # source would give the review to one of the two PRs.
    merged_there = _make_pr(401, *times, a, c)
    listed_there = _make_pr(402, *times, b, commit_shas=[c, b])
    for prs in ([merged_there, listed_there], [listed_there, merged_there]):
        report = _collect(prs, dispatch_receipts=[dispatch], review_receipts=[receipt])
        assert report["baseline_ready_for_trial"] is False
        assert "ambiguous_shared_commit" in report["blocking_reasons"]
        assert report["review_metrics"]["total_review_attempts"] == 0

    # A blocking review of an earlier commit is not lost beside a passing one.
    d_head, r_head = _make_review("d-b", b, 2)
    report = _collect(
        [listed_there],
        dispatch_receipts=[dispatch, d_head],
        review_receipts=[receipt | {"verdict": "fail"}, r_head],
    )
    assert report["review_metrics"]["total_review_attempts"] == 2
    assert report["review_metrics"]["post_block_reviewed_commits"] == 1


def test_pre_review_in_another_repository_does_not_taint_a_review_here() -> None:
    prs, dispatch, receipt = _reviewed_pr()
    receipt["counts_as_tier1_review"] = True
    pre_review = {**dispatch, "role": "pre_review"}
    foreign = {**pre_review, "repo_id": REPO_ID + 1}
    report = _collect(prs, dispatch_receipts=[dispatch, foreign], review_receipts=[receipt])
    assert report["baseline_ready_for_trial"] is True

    # The same claim about a pre-review here is refused outright.
    with pytest.raises(ValueError, match="pre_review_claimed_tier1"):
        _collect(prs, dispatch_receipts=[pre_review], review_receipts=[receipt])


def test_escape_on_a_commit_two_prs_share_must_name_one() -> None:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    merge = _sha("d")
    prs = [_make_pr(401, *times, _sha("a"), merge), _make_pr(402, *times, _sha("b"), merge)]
    prs[0]["pre_review_trial_arm"] = "treatment"
    dispatch, receipt = _make_review("d-401", _sha("a"))
    escape = {
        "repo_id": REPO_ID,
        "merged_head_sha": merge,
        "severity": "P1",
        "escape_kind": "hotfix",
        "discovered_utc": "2026-12-20T00:00:00Z",
    }
    for number, reason, count, in_arm in (
        (None, "ambiguous_shared_commit", 0, 0),
        (999, "unmatched_or_premerge_escape", 0, 0),
        (401, None, 1, 1),
        (402, None, 1, 0),
    ):
        reports = [
            _collect(
                order,
                dispatch_receipts=[dispatch],
                review_receipts=[receipt],
                escapes=[escape | ({"pr_number": number} if number else {})],
            )
            for order in (prs, prs[::-1])
        ]
        assert reports[0] == reports[1]
        assert reports[0]["blocking_reasons"] == ([reason] if reason else [])
        assert reports[0]["escape_metrics"]["p0_p1_count"] == count
        arm = reports[0]["pre_review_ab_summary"]["treatment_arm"]
        assert arm["p0_p1_escapes"] == in_arm

    # An earlier commit of a PR is not what it merged, even when no other PR has it.
    times = (prs[0]["createdAt"], prs[0]["mergedAt"])
    stacked = _make_pr(401, *times, _sha("a"), commit_shas=[_sha("d"), _sha("a")])
    report = _collect(
        [stacked], escapes=[escape | {"merged_head_sha": _sha("d"), "pr_number": 401}]
    )
    assert "unmatched_or_premerge_escape" in report["blocking_reasons"]
    assert report["escape_metrics"]["p0_p1_count"] == 0

    # A PR outside the window that lists the commit makes it just as unclear.
    earlier = _make_pr(
        300, "2026-12-16T00:00:00Z", "2026-12-17T00:00:00Z", _sha("e"), commit_shas=[_sha("a"), _sha("e")]
    )
    for number, reason, count in (
        (None, "ambiguous_shared_commit", 0),
        (300, "unmatched_or_premerge_escape", 0),
        (401, None, 1),
    ):
        report = _collect(
            [earlier, *prs],
            dispatch_receipts=[dispatch | {"pr_number": 401}],
            review_receipts=[receipt],
            escapes=[
                escape
                | {"merged_head_sha": _sha("a")}
                | ({"pr_number": number} if number else {})
            ],
        )
        assert report["blocking_reasons"] == ([reason] if reason else [])
        assert report["escape_metrics"]["p0_p1_count"] == count


def test_a_clean_report_is_the_same_for_any_input_order() -> None:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    a, b, c = _sha("a"), _sha("b"), _sha("c")
    prs = [
        _make_pr(401, *times, b, commit_shas=[a, b], pre_review_trial_arm="control"),
        _make_pr(402, *times, c, commit_shas=[a, b, c], pre_review_trial_arm="treatment"),
        _make_pr(300, "2026-12-16T00:00:00Z", "2026-12-17T00:00:00Z", _sha("e"), commit_shas=[_sha("e"), c]),
    ]
    dispatches, receipts = [], []
    # Only the round numbers put the reviews in order; the IDs disagree with them.
    for name, sha, number, round_index, verdict in (
        ("d-2", a, 401, 1, "changes_requested"),
        ("d-1", b, 401, 2, "pass"),
        ("d-3", a, 402, 1, "fail"),
        ("d-4", b, 402, 2, "block"),
        ("d-5", c, 402, 3, "pass"),
        ("d-6", c, 402, 4, "changes_requested"),
    ):
        dispatch, receipt = _make_review(name, sha, round_index)
        dispatches.append(dispatch | {"pr_number": number})
        receipts.append(receipt | {"verdict": verdict})
    dispatches.append({"repo_id": REPO_ID, "dispatch_id": _id("o-1"), "role": "author", "head_sha": a})
    for half in (dispatches, receipts):
        half.append(half[0] | {"dispatch_id": _id("x-1"), "experimental": True})
        half.append(half[0] | {"repo_id": 7})
    inputs: dict[str, list[dict[str, Any]]] = {
        "prs": prs,
        "dispatch_receipts": dispatches,
        "review_receipts": receipts,
        "escapes": [
            {
                "repo_id": REPO_ID,
                "merged_head_sha": sha,
                "pr_number": number,
                "severity": "P1",
                "escape_kind": "hotfix",
                "discovered_utc": "2026-12-20T00:00:00Z",
            }
            for sha, number in ((b, 401), (c, 402))
        ],
        "token_records": [
            {"repo_id": REPO_ID, "pr_number": 401, "weighted_tokens": tokens}
            for tokens in (1, 1, 1e16)
        ],
    }
    expected = _collect(**inputs)
    assert expected["blocking_reasons"] == []
    assert expected["review_metrics"]["total_review_attempts"] == 6
    assert expected["review_metrics"]["post_block_reviewed_commits"] == 3
    rng = random.Random(366)
    for _ in range(100):
        shuffled = {name: rng.sample(rows, len(rows)) for name, rows in inputs.items()}
        assert _collect(**shuffled) == expected


_DROP = object()


def _valid_inputs() -> dict[str, list[dict[str, Any]]]:
    prs, dispatch, receipt = _reviewed_pr()
    return {
        "prs": prs,
        "dispatch_receipts": [dispatch],
        "review_receipts": [receipt],
        "escapes": [
            {
                "repo_id": REPO_ID,
                "merged_head_sha": _sha("a"),
                "severity": "P1",
                "escape_kind": "hotfix",
                "discovered_utc": "2026-12-20T00:00:00Z",
            }
        ],
        "token_records": [{"repo_id": REPO_ID, "pr_number": 401, "weighted_tokens": 5}],
    }


def _collect_changed(kind: str, change: dict[str, Any]) -> dict[str, Any]:
    inputs = _valid_inputs()
    record = {**inputs[kind][0], **change}
    inputs[kind][0] = {key: value for key, value in record.items() if value is not _DROP}
    return _collect(**inputs)


def test_the_unchanged_records_of_the_refusal_tests_are_accepted() -> None:
    report = _collect(**_valid_inputs())
    assert report["blocking_reasons"] == []
    assert report["review_metrics"]["total_review_attempts"] == 1
    assert report["escape_metrics"]["p0_p1_count"] == 1
    assert report["token_metrics"]["attributed_pr_count"] == 1


_NOT_A_SHA = [None, "", "UNKNOWN", "0" * 40, "a" * 39, "a" * 41, "a" * 40 + "\n", "A" * 40, 7, [_sha("a")]]
_NOT_A_NUMBER = [None, 0, -1, True, "401", 1.0, 401.0, 1.5, float("nan"), float("inf"), [401]]
_NOT_AN_ID = [
    None,
    "",
    " ",
    "-",
    "null",
    "none",
    "UNKNOWN",
    "unknown",
    "d-401",
    "00000000-0000-0000-0000-000000000000",
    "ffffffff-ffff-ffff-ffff-ffffffffffff",
    _id("d-401").upper(),
    _id("d-401") + "\n",
    " " + _id("d-401"),
    "1766102400-0-1-2",
    "1766102400-12-1-2\n",
    "0-0-0-0",
    "reconstructed:unknown:r1",
    "reconstructed:clavain366:r0",
    "reconstructed:clavain366",
    "reconstructed:clavain366:r1\n",
    7,
]
_NOT_A_MATCH_ID = [None, "", "-", "null", "unknown", "UNKNOWN", "m 1", "Pair-1", "pair-1\n", "-1", 7]
_NOT_A_TIME = [
    None,
    "",
    "2026-12-19",
    "2026-12-19T00:00:00",
    "2026-12-19T00:00:00+00:00",
    "2026-02-30T00:00:00Z",
    "2026-12-19T24:00:00Z",
    "2026-12-19T00:00:00Z\n",
    "2026-12-19T0:00:00Z",
    1766102400,
]
_REFUSED: dict[tuple[str, str], list[Any]] = {
    ("prs", "number"): [_DROP, *_NOT_A_NUMBER],
    ("prs", "createdAt"): [_DROP, *_NOT_A_TIME],
    ("prs", "mergedAt"): [_DROP, *_NOT_A_TIME],  # None: mergeCommit says it was merged
    ("prs", "headRefOid"): [_DROP, *_NOT_A_SHA],
    ("prs", "mergeCommit"): [_DROP, None, {}, _sha("a"), {"sha": _sha("a")}]
    + [{"oid": bad} for bad in _NOT_A_SHA]
    + [{"oid": _sha("a"), "sha": _sha("b")}],
    ("prs", "commits"): [_DROP, None, [], {}, [_sha("a")], [{}], [{"sha": _sha("a")}]]
    + [[{"oid": _sha("a")}, {"oid": bad}] for bad in _NOT_A_SHA]
    + [[{"oid": _sha("b")}]],  # the head commit is not listed
    ("prs", "repo_id"): [None, REPO_ID, "unknown"],
    ("prs", "pre_review_trial_arm"): [None, "", "Treatment", "unknown"],
    ("prs", "prospective_match_id"): _NOT_A_MATCH_ID,
    ("dispatch_receipts", "prospective_match_id"): _NOT_A_MATCH_ID,
    ("prs", "title"): [None, 7],
    ("prs", "headRefName"): [None, 7],
    ("prs", "baseRefName"): [None, 7],
    ("prs", "merge_commit_sha"): [_sha("a")],
    ("prs", "commit_shas"): [[_sha("a")]],
    ("prs", "pr_number"): [401],
    ("prs", "head_sha"): [_sha("a")],
    ("prs", "merged_at"): ["2026-12-19T02:00:00Z"],
    ("dispatch_receipts", "dispatch_id"): [_DROP, *_NOT_AN_ID],
    ("dispatch_receipts", "repo_id"): [_DROP, *_NOT_A_NUMBER],
    ("dispatch_receipts", "head_sha"): [_DROP, *_NOT_A_SHA],
    ("dispatch_receipts", "role"): [_DROP, None, "", "Tier1_Review", "reviewer"],
    ("dispatch_receipts", "round_index"): [_DROP, *_NOT_A_NUMBER],
    ("dispatch_receipts", "pr_number"): [*_NOT_A_NUMBER, "unclear"],
    ("dispatch_receipts", "counts_as_tier1_review"): [None, 1, "true"],
    ("dispatch_receipts", "experimental"): [None, 1, "true"],
    ("dispatch_receipts", "pre_review_trial_arm"): [None, "", "Control"],
    ("dispatch_receipts", "policy_profile"): [None, "", 3, "Experiment-x", " experiment-x", "ok\n"],
    ("dispatch_receipts", "resolved_route"): [None, "experiment-x", [], {}]
    + [{"profile": "experiment-x"}, {"policy_profile": "Experiment-x"}],
    ("dispatch_receipts", "attempt_id"): ["d-401"],
    ("dispatch_receipts", "gate_review_eligible"): [None, 0, "false"],
    ("dispatch_receipts", "experiment_arm"): [None, 1],
    ("dispatch_receipts", "reconstructed"): [None, 1, "true"],
    ("dispatch_receipts", "source"): [None, 7, [7]],
    ("review_receipts", "dispatch_id"): [_DROP, *_NOT_AN_ID],
    ("review_receipts", "repo_id"): [_DROP, *_NOT_A_NUMBER],
    ("review_receipts", "head_sha"): [_DROP, *_NOT_A_SHA],
    ("review_receipts", "role"): [_DROP, None, "reviewer"],
    ("review_receipts", "round_index"): [_DROP, *_NOT_A_NUMBER],
    ("review_receipts", "pr_number"): [*_NOT_A_NUMBER, "unclear"],
    ("review_receipts", "verdict"): [_DROP, None, "", "UNKNOWN", "PENDING", "cancelled", "Pass"]
    + [True, ["pass"], {"word": "pass"}, "pass ", "pass\n", "pass with notes", "not a pass"],
    ("review_receipts", "producer_lab"): [_DROP, None, "", "unknown", "Anthropic", ["anthropic"]],
    ("review_receipts", "reviewer_lab"): [_DROP, None, "  ", "unknown", " openai", ["openai"]],
    ("review_receipts", "attempt_id"): ["d-401"],
    ("review_receipts", "counts_as_tier1_review"): [None, 1, "true"],
    ("review_receipts", "experimental"): [None, 1, "true"],
    ("review_receipts", "gate_review_eligible"): [None, 0, "false"],
    ("review_receipts", "experiment_arm"): [None, 1],
    ("review_receipts", "reconstructed"): [None, 1, "true"],
    ("review_receipts", "reviewed_utc"): ["2026-12-19T01:00:00Z"],
    ("escapes", "repo_id"): [_DROP, *_NOT_A_NUMBER],
    ("escapes", "merged_head_sha"): [_DROP, *_NOT_A_SHA],
    ("escapes", "pr_number"): _NOT_A_NUMBER,
    ("escapes", "severity"): [_DROP, None, "P4", "p1", 1],
    ("escapes", "escape_kind"): [_DROP, None, "Hotfix", "other"],
    ("escapes", "discovered_utc"): [_DROP, *_NOT_A_TIME],
    ("escapes", "head_sha"): [_sha("a")],
    ("token_records", "repo_id"): [_DROP, *_NOT_A_NUMBER],
    ("token_records", "pr_number"): [_DROP, *_NOT_A_NUMBER],
    ("token_records", "head_sha"): [_sha("a"), None],  # one of the two, never both
    ("token_records", "weighted_tokens"): [_DROP, -1, True, "5", 1e19]
    + [float("nan"), float("inf")],
    ("token_records", "provider"): [None, "Codex", "unknown"],
    ("token_records", "codex_weighted_verified"): [None, 1, "true"],
}


@pytest.mark.parametrize(("kind", "field"), _REFUSED, ids="-".join)
def test_a_record_outside_the_input_format_is_refused(kind: str, field: str) -> None:
    place = "merged_prs" if kind == "prs" else kind
    for value in _REFUSED[kind, field]:
        try:
            _collect_changed(kind, {field: value})
        except ValueError as error:
            message = str(error)
        else:
            pytest.fail(f"accepted {kind}.{field} = {value!r}")
        assert message.startswith(f"{place}[0]"), (value, message)


@pytest.mark.parametrize("bad", _NOT_AN_ID, ids=repr)
def test_two_halves_never_match_on_a_placeholder_id(bad: Any) -> None:
    inputs = _valid_inputs()
    for kind in ("dispatch_receipts", "review_receipts"):
        inputs[kind][0]["dispatch_id"] = bad
    with pytest.raises(ValueError, match=r"^dispatch_receipts\[0\]\.dispatch_id: "):
        _collect(**inputs)


def test_every_way_a_run_is_named_is_accepted() -> None:
    made = subprocess.run(
        ["bash", "-c", "echo $(date +%s)-$$-$RANDOM-$RANDOM"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    for name in (str(uuid.uuid4()), str(uuid.uuid1()), made, "reconstructed:clavain366:r12"):
        inputs = _valid_inputs()
        for kind in ("dispatch_receipts", "review_receipts"):
            inputs[kind][0]["dispatch_id"] = name
        report = _collect(**inputs)
        assert report["blocking_reasons"] == [], name
        assert report["review_metrics"]["total_review_attempts"] == 1


@pytest.mark.parametrize("name", INPUT_SCHEMA["$defs"])
def test_the_input_format_has_no_open_records(name: str) -> None:
    definition = INPUT_SCHEMA["$defs"][name]
    if definition.get("type") == "object":
        assert definition["additionalProperties"] is False
    assert INPUT_SCHEMA["additionalProperties"] is False


@pytest.mark.parametrize("kind", ["prs", *list(_valid_inputs())[1:]])
def test_an_unknown_field_is_refused_and_its_value_is_not_repeated(kind: str) -> None:
    place = "merged_prs" if kind == "prs" else kind
    with pytest.raises(ValueError) as caught:
        _collect_changed(kind, {"note": "private text"})
    assert str(caught.value).startswith(f"{place}[0]")
    assert "'note'" in str(caught.value)
    assert "private text" not in str(caught.value)
    for record in (None, [], "text"):
        inputs: dict[str, Any] = _valid_inputs()
        inputs[kind].append(record)
        with pytest.raises(ValueError, match=rf"^{place}\[1\]"):
            _collect(**inputs)


def test_a_bad_value_is_not_repeated_in_the_error() -> None:
    with pytest.raises(ValueError) as caught:
        _collect_changed("review_receipts", {"verdict": "private text"})
    assert str(caught.value).startswith("review_receipts[0].verdict: ")
    assert "private text" not in str(caught.value)


@pytest.mark.parametrize(
    "scorecard",
    [{}, [], {"distinct_reviewed_heads": None}, {"distinct_reviewed_heads": -1}, {"distinct_reviewed_heads": 1.0}]
    + [{"distinct_reviewed_heads": True}, {"distinct_reviewed_heads": 1, "window": "other"}],
)
def test_a_scorecard_outside_the_input_format_is_refused(scorecard: Any) -> None:
    with pytest.raises(ValueError, match="^r7_scorecard"):
        _collect(**_valid_inputs(), r7_scorecard=scorecard)


def test_a_merged_pr_and_its_merge_commit_come_together() -> None:
    for change in (
        {"mergedAt": None},
        {"mergeCommit": None},
        {"mergedAt": _DROP, "mergeCommit": None},
    ):
        with pytest.raises(ValueError, match=r"^merged_prs\[0\]"):
            _collect_changed("prs", change)
    report = _collect_changed("prs", {"mergedAt": None, "mergeCommit": None})
    assert report["merged_pr_count"] == 0


def _with_reviewed_pr(**extra: list[dict[str, Any]]) -> dict[str, Any]:
    """Collect records about other PRs next to one PR that is ready by itself."""
    inputs = _valid_inputs()
    for kind, records in extra.items():
        inputs[kind] += records
    return _collect(**inputs)


_TIMES = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
_BEFORE = ("2026-12-01T00:00:00Z", "2026-12-01T02:00:00Z")
_PR_B = _make_pr(402, *_TIMES, _sha("b"))
_SHARED = [
    _make_pr(402, *_TIMES, _sha("b"), _sha("c")),
    _make_pr(403, *_TIMES, _sha("d"), _sha("c")),
]
_KEY_B: dict[str, Any] = {"repo_id": REPO_ID, "head_sha": _sha("b")}
_KEY_C: dict[str, Any] = {"repo_id": REPO_ID, "head_sha": _sha("c")}
_REVIEW_B = _make_review("d-402", _sha("b"))
_ESCAPE_B = _valid_inputs()["escapes"][0] | {"merged_head_sha": _sha("b")}
_REVIEW_ERRORS: dict[str, tuple[dict[str, list[dict[str, Any]]], tuple[int, int]]] = {
    "ineligible_tier1_review_receipt": (
        {
            "dispatch_receipts": [_REVIEW_B[0]],
            "review_receipts": [_REVIEW_B[1] | {"counts_as_tier1_review": False}],
        },
        (1, 1),
    ),
    "dispatch_receipt_role_mismatch": (
        {
            "dispatch_receipts": [_REVIEW_B[0]],
            "review_receipts": [_KEY_B | {"dispatch_id": _id("d-402"), "role": "pre_review"}],
        },
        (0, 0),
    ),
    "same_lab_tier1_review_receipt": (
        {
            "dispatch_receipts": [_REVIEW_B[0]],
            "review_receipts": [_REVIEW_B[1] | {"reviewer_lab": "anthropic"}],
        },
        (1, 1),
    ),
    # A receipt for another repository answers nothing here.
    "dispatch_receipt_key_mismatch": (
        {
            "dispatch_receipts": [_REVIEW_B[0]],
            "review_receipts": [_REVIEW_B[1] | {"repo_id": 7}],
        },
        (1, 0),
    ),
}


@pytest.mark.parametrize("reason", _REVIEW_ERRORS)
def test_one_bad_review_blocks_a_baseline_that_is_otherwise_ready(reason: str) -> None:
    records, unmatched = _REVIEW_ERRORS[reason]
    report = _with_reviewed_pr(prs=[_PR_B], **records)
    metrics = report["review_metrics"]
    assert report["blocking_reasons"] == [reason]
    assert report["integrity_errors"] == 1
    assert report["baseline_ready_for_trial"] is False
    assert metrics["total_review_attempts"] == 1
    assert (metrics["unmatched_dispatches"], metrics["unmatched_receipts"]) == unmatched


def test_a_receipt_for_another_commit_than_its_run_is_one_error() -> None:
    run = _make_review("d-402", _sha("9"))[0]
    # The run is on a commit no PR lists, so only the receipt is in the cohort.
    report = _with_reviewed_pr(
        prs=[_PR_B], dispatch_receipts=[run], review_receipts=[_REVIEW_B[1]]
    )
    assert report["blocking_reasons"] == ["dispatch_receipt_key_mismatch"]
    assert (report["integrity_errors"], report["baseline_ready_for_trial"]) == (1, False)
    assert report["review_metrics"]["unmatched_receipts"] == 1

    # When both are in the cohort, the one mistake is still counted once.
    report = _with_reviewed_pr(
        prs=[_PR_B, _make_pr(403, *_TIMES, _sha("9"))],
        dispatch_receipts=[run],
        review_receipts=[_REVIEW_B[1]],
    )
    assert report["blocking_reasons"] == ["dispatch_receipt_key_mismatch"]
    assert report["integrity_errors"] == 1

    # Another repository's pre-review run under that ID is not this review's run.
    report = _with_reviewed_pr(
        prs=[_PR_B],
        dispatch_receipts=[_KEY_B | {"dispatch_id": _id("d-402"), "repo_id": 7, "role": "pre_review"}],
        review_receipts=[_REVIEW_B[1]],
    )
    assert report["blocking_reasons"] == []
    assert report["review_metrics"]["unmatched_receipts"] == 1


_OTHER_ERRORS: list[tuple[str, dict[str, list[dict[str, Any]]]]] = [
    ("negative_pr_lead_time", {"prs": [_make_pr(402, _TIMES[1], _TIMES[0], _sha("b"))]}),
    (
        "conflicting_prospective_match_id",
        {
            "prs": [_make_pr(402, *_TIMES, _sha("b"), prospective_match_id="m-1")],
            "dispatch_receipts": [
                _KEY_B | {"dispatch_id": _id("o-1"), "role": "author", "prospective_match_id": "m-2"}
            ],
        },
    ),
    (
        "ambiguous_shared_commit",
        {
            "prs": _SHARED,
            "dispatch_receipts": [
                _KEY_C
                | {"dispatch_id": _id("o-1"), "role": "author", "pre_review_trial_arm": "control"}
            ],
        },
    ),
    (
        "ambiguous_shared_commit",
        {
            "prs": _SHARED,
            "dispatch_receipts": [_KEY_C | {"dispatch_id": _id("p-1"), "role": "pre_review"}],
        },
    ),
    (
        "ambiguous_shared_commit",
        {"prs": _SHARED, "token_records": [_KEY_C | {"weighted_tokens": 5}]},
    ),
    (
        "ambiguous_shared_commit",
        {"prs": _SHARED, "escapes": [_ESCAPE_B | {"merged_head_sha": _sha("c")}]},
    ),
    ("unmatched_or_premerge_escape", {"escapes": [_ESCAPE_B]}),
    ("unmatched_or_premerge_escape", {"prs": [_PR_B], "escapes": [_ESCAPE_B | {"repo_id": 7}]}),
    (
        "unmatched_or_premerge_escape",
        {
            "prs": [_make_pr(402, *_TIMES, _sha("d"), commit_shas=[_sha("b"), _sha("d")])],
            "escapes": [_ESCAPE_B],
        },
    ),
    (
        "unmatched_or_premerge_escape",
        {"prs": [_PR_B], "escapes": [_ESCAPE_B | {"discovered_utc": "2026-12-19T01:00:00Z"}]},
    ),
]


@pytest.mark.parametrize(("reason", "records"), _OTHER_ERRORS)
def test_one_error_blocks_a_baseline_that_is_otherwise_ready(
    reason: str, records: dict[str, list[dict[str, Any]]]
) -> None:
    report = _with_reviewed_pr(**records)
    assert report["review_metrics"]["total_review_attempts"] == 1
    assert report["blocking_reasons"] == [reason]
    assert report["integrity_errors"] == 1
    assert report["baseline_ready_for_trial"] is False
    escape_metrics = report["escape_metrics"]
    assert escape_metrics["unmatched_or_premerge_escapes"] == len(records.get("escapes", []))
    assert escape_metrics["p0_p1_count"] == 1


def test_records_with_nothing_to_measure_here_change_nothing() -> None:
    expected = _with_reviewed_pr(prs=[_PR_B])
    arm = {"role": "author", "pre_review_trial_arm": "control"}
    old = [
        _make_pr(number, *_BEFORE, sha, _sha("e"))
        for number, sha in ((301, _sha("d")), (302, _sha("f")))
    ]
    for records in (
        # Receipts of runs that are not reviews.
        {"review_receipts": [_KEY_B | {"dispatch_id": _id("o-1"), "role": "author"}]},
        {"review_receipts": [_KEY_B | {"dispatch_id": _id("p-1"), "role": "pre_review"}]},
        # Another repository's records, even under the same commit or ID.
        {"dispatch_receipts": [_KEY_B | arm | {"dispatch_id": _id("o-1"), "repo_id": 7}]},
        {
            "dispatch_receipts": [
                _KEY_B | {"dispatch_id": _id("d-401"), "repo_id": 7, "role": "author"},
                _make_review("d-401", _sha("b"))[0] | {"repo_id": 7, "pr_number": 402},
            ]
        },
        {"token_records": [_KEY_B | {"repo_id": 7, "weighted_tokens": 5}]},
        # A commit that no PR in the window lists, unknown or shared by older PRs.
        {"dispatch_receipts": [_KEY_C | arm | {"dispatch_id": _id("o-1")}]},
        {"token_records": [_KEY_C | {"weighted_tokens": 5}]},
        {
            "prs": old,
            "dispatch_receipts": [_KEY_C | arm | {"dispatch_id": _id("o-1"), "head_sha": _sha("e")}],
            "token_records": [_KEY_C | {"head_sha": _sha("e"), "weighted_tokens": 5}],
        },
    ):
        records = {**records, "prs": [_PR_B, *records.get("prs", [])]}
        assert _with_reviewed_pr(**records) == expected, records


_KINDS = {
    "tier1": ["tier1_review", "tier1_reviewer", "review", "counted_review", "cross-lab-review"],
    "pre_review": ["pre_review", "uncounted_pre_review"],
    "other": ["author", "shadow", "specialist"],
}
_EXPERIMENTAL: list[dict[str, Any]] = [
    {"experimental": True},
    {"gate_review_eligible": False},
    {"policy_profile": "experiment-x"},
]


def _run_with_roles(run_role: str, receipt_role: str) -> tuple[dict[str, Any], dict[str, Any]]:
    run = _REVIEW_B[0] | {"role": run_role}
    whole = _REVIEW_B[1] if receipt_role in _KINDS["tier1"] else run
    return run, whole | {"role": receipt_role}


@pytest.mark.parametrize("receipt_kind", _KINDS)
@pytest.mark.parametrize("run_kind", _KINDS)
def test_the_two_halves_of_a_run_must_agree_on_its_kind(run_kind: str, receipt_kind: str) -> None:
    for run_role in _KINDS[run_kind]:
        for receipt_role in _KINDS[receipt_kind]:
            run, receipt = _run_with_roles(run_role, receipt_role)
            report = _with_reviewed_pr(
                prs=[_PR_B], dispatch_receipts=[run], review_receipts=[receipt]
            )
            metrics = report["review_metrics"]
            agree = run_kind == receipt_kind
            reasons = [] if agree else ["dispatch_receipt_role_mismatch"]
            assert report["blocking_reasons"] == reasons, (run_role, receipt_role)
            assert report["integrity_errors"] == len(reasons)
            assert report["baseline_ready_for_trial"] is agree
            # Neither half is used: not as a review, not as a missing one.
            assert metrics["total_review_attempts"] == 1 + (agree and run_kind == "tier1")
            assert metrics["unmatched_dispatches"] == metrics["unmatched_receipts"] == 0


@pytest.mark.parametrize("mark", _EXPERIMENTAL, ids=lambda mark: next(iter(mark)))
@pytest.mark.parametrize(
    ("run_role", "receipt_role"),
    [("tier1_review", "pre_review"), ("pre_review", "tier1_review"), ("author", "tier1_review")],
)
def test_experiment_evidence_does_not_hide_a_role_mismatch(
    run_role: str, receipt_role: str, mark: dict[str, Any]
) -> None:
    pair = _run_with_roles(run_role, receipt_role)
    for marks in ((mark, {}), ({}, mark), (mark, mark)):
        run, receipt = (half | extra for half, extra in zip(pair, marks))
        report = _with_reviewed_pr(prs=[_PR_B], dispatch_receipts=[run], review_receipts=[receipt])
        assert report["blocking_reasons"] == ["dispatch_receipt_role_mismatch"], marks
        assert report["integrity_errors"] == 1


@pytest.mark.parametrize("role", _KINDS["pre_review"] + _KINDS["other"])
def test_the_two_halves_of_any_run_must_name_one_commit_and_round(role: str) -> None:
    run = _KEY_B | {"dispatch_id": _id("x-1"), "role": role, "round_index": 1}
    for change in ({"head_sha": _sha("a")}, {"round_index": 2}):
        for pair in ((run, run | change), (run | change, run)):
            report = _with_reviewed_pr(
                prs=[_PR_B], dispatch_receipts=[pair[0]], review_receipts=[pair[1]]
            )
            assert report["blocking_reasons"] == ["dispatch_receipt_key_mismatch"]
            assert report["integrity_errors"] == 1
    # These runs need no round, so a round on one half only is no contradiction.
    no_round = {name: value for name, value in run.items() if name != "round_index"}
    report = _with_reviewed_pr(prs=[_PR_B], dispatch_receipts=[no_round], review_receipts=[run])
    assert report["blocking_reasons"] == []


def test_another_repositorys_record_under_the_same_id_is_no_role_mismatch() -> None:
    run, receipt = _REVIEW_B
    # The other half of this review is missing here, which is no error by itself.
    for records in (
        {"dispatch_receipts": [run | {"repo_id": 7, "role": "author"}], "review_receipts": [receipt]},
        {"dispatch_receipts": [run], "review_receipts": [run | {"repo_id": 7, "role": "author"}]},
    ):
        report = _with_reviewed_pr(prs=[_PR_B], **records)
        metrics = report["review_metrics"]
        assert report["integrity_errors"] == 0
        assert metrics["unmatched_dispatches"] + metrics["unmatched_receipts"] == 1


@pytest.mark.parametrize("mark", [{}, *_EXPERIMENTAL], ids=lambda mark: next(iter(mark), "plain"))
@pytest.mark.parametrize("role", ["pre_review", "author", "shadow", "specialist"])
def test_a_receipts_pr_number_places_a_run_that_is_no_review(
    role: str, mark: dict[str, Any]
) -> None:
    # PRs 402 and 403 both list this commit, so the commit alone does not say which.
    run = _KEY_C | {"dispatch_id": _id("x-1"), "role": role, "round_index": 1} | mark
    run |= {"pre_review_trial_arm": "treatment", "prospective_match_id": "pair-001"}
    receipt = _KEY_C | {"dispatch_id": _id("x-1"), "role": role, "round_index": 1}
    for number in (402, 403):
        report = _with_reviewed_pr(
            prs=_SHARED, dispatch_receipts=[run], review_receipts=[receipt | {"pr_number": number}]
        )
        assert report["blocking_reasons"] == [], number
        arm = report["pre_review_ab_summary"]["treatment_arm"]
        assert arm["prs"] == 1
        assert arm["pre_review_runs"] == (role == "pre_review")
        assert report["review_metrics"]["total_review_attempts"] == 1
    report = _with_reviewed_pr(prs=_SHARED, dispatch_receipts=[run], review_receipts=[receipt])
    assert report["blocking_reasons"] == ["ambiguous_shared_commit"]


def test_a_pre_review_receipt_alone_cannot_claim_to_count() -> None:
    claim = _KEY_B | {"dispatch_id": _id("p-1"), "role": "pre_review", "counts_as_tier1_review": True}
    with pytest.raises(ValueError, match="pre_review_claimed_tier1"):
        _with_reviewed_pr(review_receipts=[claim])


def test_a_repeated_id_hides_the_other_half_too() -> None:
    dispatch, receipt = _REVIEW_B
    for records in (
        {"dispatch_receipts": [dispatch, dispatch], "review_receipts": [receipt]},
        {"dispatch_receipts": [dispatch], "review_receipts": [receipt, receipt]},
    ):
        report = _with_reviewed_pr(prs=[_PR_B], **records)
        assert report["integrity_errors"] == 1
        assert report["review_metrics"]["total_review_attempts"] == 1
        assert report["review_metrics"]["unmatched_dispatches"] == 0
        assert report["review_metrics"]["unmatched_receipts"] == 0


def test_only_a_prospective_cohort_with_reviews_is_ready() -> None:
    report = _collect(**_valid_inputs(), cohort_mode="retrospective_observational_only")
    assert report["blocking_reasons"] == ["retrospective_observational_only"]
    assert report["integrity_errors"] == 0
    assert report["baseline_ready_for_trial"] is False
    report = _collect([])
    assert report["blocking_reasons"] == ["empty_merged_pr_cohort"]
    assert report["baseline_ready_for_trial"] is False


@pytest.mark.parametrize(
    "change",
    [{"cohort_mode": "Prospective"}, {"window_end_utc": WIN_START}, {"window_start_utc": WIN_END}]
    + [{"repo_id": bad} for bad in ("1", 1.0, True, 0, -1)],
)
def test_a_bad_repository_or_window_is_refused(change: dict[str, Any]) -> None:
    window = {"window_start_utc": WIN_START, "window_end_utc": WIN_END}
    arguments = {"repo_full_name": REPO_NAME, "repo_id": REPO_ID, "merged_prs": [], **window}
    assert collect_baseline(**arguments)["merged_pr_count"] == 0
    with pytest.raises(ValueError, match="cohort_mode|Invalid window|Invalid repo_id"):
        collect_baseline(**(arguments | change))


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ([{"codex_weighted_verified": True}], "verified"),
        ([{"provider": "codex", "codex_weighted_verified": True}], "verified"),
        ([{"provider": "claude"}], "unverified"),
        ([{"codex_weighted_verified": True}, {"provider": "claude"}], "verified"),
        ([{"codex_weighted_verified": True}, {"provider": "codex"}], "unverified"),
        ([{"codex_weighted_verified": True}, {}], "unverified"),
        (
            [
                {"codex_weighted_verified": True},
                {"provider": "claude", "codex_weighted_verified": False},
            ],
            "unverified",
        ),
        ([{"codex_weighted_verified": True}, {"weighted_tokens": None}], "verified"),
        (
            [
                {"codex_weighted_verified": True},
                {"weighted_tokens": None, "codex_weighted_verified": False},
            ],
            "unverified",
        ),
    ],
)
def test_codex_weights_are_verified_only_when_no_record_says_otherwise(
    changes: list[dict[str, Any]], status: str
) -> None:
    inputs = _valid_inputs()
    inputs["token_records"] = [inputs["token_records"][0] | change for change in changes]
    assert _collect(**inputs)["token_metrics"]["codex_weighting_status"] == status


@pytest.mark.parametrize(
    ("arms", "pairs"),
    [
        ([("control", "m-1"), ("treatment", "m-1")], 1),
        ([("control", "m-1"), ("treatment", "m-2")], 0),
        ([("control", "m-1"), ("control", "m-1")], 0),
        ([("treatment", "m-1"), ("treatment", "m-1")], 0),
        ([("control", None), ("treatment", None)], 0),
    ],
)
def test_a_matched_pair_is_one_control_and_one_treatment(
    arms: list[tuple[str, str | None]], pairs: int
) -> None:
    prs = [
        _make_pr(
            402 + index, *_TIMES, _sha(sha), pre_review_trial_arm=arm, prospective_match_id=mid
        )
        for index, (sha, (arm, mid)) in enumerate(zip("bc", arms, strict=True))
    ]
    assert _with_reviewed_pr(prs=prs)["pre_review_ab_summary"]["matched_pairs"] == pairs


def test_a_pr_exactly_as_github_lists_it_is_accepted() -> None:
    commit = {
        "authoredDate": "2026-12-19T00:00:00Z",
        "authors": [{"login": "someone", "name": "Someone"}],
        "committedDate": "2026-12-19T00:00:00Z",
        "messageBody": "",
        "messageHeadline": "synthetic",
        "oid": _sha("a"),
    }
    report = _collect_changed("prs", {"commits": [commit], "headRefName": "fix/something"})
    assert report["baseline_ready_for_trial"] is True


def test_the_rounds_of_a_pr_must_make_sense() -> None:
    times = ("2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z")
    a, b = _sha("a"), _sha("b")
    prs = [_make_pr(401, *times, b, commit_shas=[a, b])]
    first, second = _make_review("d-1", a), _make_review("d-2", b)

    # One round cannot review two commits: nobody can say which came first.
    for step in (1, -1):
        report = _collect(
            prs,
            dispatch_receipts=[first[0], second[0]][::step],
            review_receipts=[first[1], second[1]][::step],
        )
        assert "conflicting_review_round" in report["blocking_reasons"]
        assert report["baseline_ready_for_trial"] is False

    # Two reviews of one commit may share a round.
    again = _make_review("d-3", a)
    report = _collect(
        prs, dispatch_receipts=[first[0], again[0]], review_receipts=[first[1], again[1]]
    )
    assert report["blocking_reasons"] == []
    assert report["review_metrics"]["total_review_attempts"] == 2

    # The two halves of one review must name the same round.
    report = _collect(
        prs, dispatch_receipts=[first[0]], review_receipts=[first[1] | {"round_index": 2}]
    )
    assert "dispatch_receipt_key_mismatch" in report["blocking_reasons"]
    assert report["review_metrics"]["total_review_attempts"] == 0


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ('[{"number": 1, "number": 2}]', "duplicate_json_key"),
        ('{"merged_prs": []}', "merged-prs"),
        ("null", "merged-prs"),
        ("[NaN]", "non_finite_number"),
        ("[", "line 1 column 2"),
    ],
)
def test_the_command_line_refuses_files_it_would_have_to_interpret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, reason: str
) -> None:
    path = tmp_path / "merged-prs.json"
    path.write_text(text, encoding="utf-8")
    code = run_baseline_cli(
        ["collect", "--cohort", str(T0_COHORT_PATH), "--merged-prs", str(path), "--json"]
    )
    captured = capsys.readouterr()
    assert code != 0
    assert captured.out == ""
    assert reason in captured.err, captured.err
    assert text.startswith("[{") is False or str(path) in captured.err


@pytest.mark.parametrize("command", ["verify-t0", "collect"])
def test_a_bad_cohort_file_is_named_and_not_repeated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    cohort = json.loads(T0_COHORT_PATH.read_text(encoding="utf-8"))
    empty = tmp_path / "merged-prs.json"
    empty.write_text("[]", encoding="utf-8")
    path = tmp_path / "cohort.json"
    more = ["--merged-prs", str(empty)] if command == "collect" else []
    sha_field = next(name for name in cohort if name.endswith("sha"))
    for change in ({"note": "private text"}, {"repo_id": "private text"}, {sha_field: "0" * 40}):
        path.write_text(json.dumps(cohort | change), encoding="utf-8")
        assert run_baseline_cli([command, "--cohort", str(path), *more]) != 0
        captured = capsys.readouterr()
        assert captured.out == ""
        assert str(path) in captured.err
        assert next(iter(change)) in captured.err
        assert "private text" not in captured.err
        assert "0" * 40 not in captured.err


def test_retrospective_mode_guard_blocks_trial_readiness() -> None:
    pr1 = _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", _sha("a"))
    report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=[pr1],
        cohort_mode="retrospective_observational_only",
    )
    assert report["cohort_mode"] == "retrospective_observational_only"
    assert report["merged_pr_count"] == 1
    assert report["integrity_errors"] == 0
    assert report["baseline_ready_for_trial"] is False
    assert "retrospective_observational_only" in report["blocking_reasons"]


def test_join1_repeat_reviews_post_block_commits_and_r7_undercount_delta() -> None:
    sha_401 = _sha("a")
    c1, c2, c3 = _sha("1"), _sha("2"), _sha("3")
    prs = [
        _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T04:00:00Z", sha_401),
        _make_pr(
            402,
            "2026-12-20T00:00:00Z",
            "2026-12-20T06:00:00Z",
            c3,
            commit_shas=[c1, c2, c3],
        ),
    ]
    dispatches = [
        # PR #401: 3 repeat reviews on the SAME head_sha (block, block, pass)
        {"dispatch_id": _id("d1"), "repo_id": REPO_ID, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 1},
        {"dispatch_id": _id("d2"), "repo_id": REPO_ID, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 2},
        {"dispatch_id": _id("d3"), "repo_id": REPO_ID, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 3},
        # PR #402: c1 block -> c2 block -> c2 pass (repeat on c2) -> c3 pass (post-block)
        {"dispatch_id": _id("d4"), "repo_id": REPO_ID, "head_sha": c1, "role": "tier1_review", "round_index": 1},
        {"dispatch_id": _id("d5"), "repo_id": REPO_ID, "head_sha": c2, "role": "tier1_review", "round_index": 2},
        {"dispatch_id": _id("d6"), "repo_id": REPO_ID, "head_sha": c2, "role": "tier1_review", "round_index": 3},
        {"dispatch_id": _id("d7"), "repo_id": REPO_ID, "head_sha": c3, "role": "tier1_review", "round_index": 4},
        # Out-of-repo & out-of-cohort dispatches must be excluded by scope
        {"dispatch_id": _id("d-other-repo"), "repo_id": 999999, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 1},
        {"dispatch_id": _id("d-other-sha"), "repo_id": REPO_ID, "head_sha": _sha("f"), "role": "tier1_reviewer", "round_index": 1},
    ]
    receipts = [
        {"dispatch_id": _id("d1"), "repo_id": REPO_ID, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 1, "verdict": "block", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("d2"), "repo_id": REPO_ID, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 2, "verdict": "fail", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("d3"), "repo_id": REPO_ID, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 3, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("d4"), "repo_id": REPO_ID, "head_sha": c1, "role": "tier1_review", "round_index": 1, "verdict": "changes_requested", "producer_lab": "google", "reviewer_lab": "anthropic"},
        {"dispatch_id": _id("d5"), "repo_id": REPO_ID, "head_sha": c2, "role": "tier1_review", "round_index": 2, "verdict": "block", "producer_lab": "google", "reviewer_lab": "anthropic"},
        {"dispatch_id": _id("d6"), "repo_id": REPO_ID, "head_sha": c2, "role": "tier1_review", "round_index": 3, "verdict": "pass", "producer_lab": "google", "reviewer_lab": "anthropic"},
        {"dispatch_id": _id("d7"), "repo_id": REPO_ID, "head_sha": c3, "role": "tier1_review", "round_index": 4, "verdict": "approve", "producer_lab": "google", "reviewer_lab": "anthropic"},
        {"dispatch_id": _id("d-other-repo"), "repo_id": 999999, "head_sha": sha_401, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("d-other-sha"), "repo_id": REPO_ID, "head_sha": _sha("f"), "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
    ]

    # Without r7_scorecard: r7_undercount_delta falls back to repeat_review_attempts_on_same_head.
    report_no_r7 = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=dispatches,
        review_receipts=receipts,
    )
    rm = report_no_r7["review_metrics"]
    assert rm["distinct_reviewed_heads"] == 4  # sha_401, c1, c2, c3
    assert rm["total_review_attempts"] == 7
    assert rm["repeat_review_attempts_on_same_head"] == 3  # 2 on sha_401 + 1 on c2
    assert rm["post_block_reviewed_commits"] == 2  # c2 and c3 after blocks on c1/c2
    assert rm["r7_undercount_delta"] == 3
    assert rm["unmatched_dispatches"] == 0
    assert rm["unmatched_receipts"] == 0
    assert report_no_r7["integrity_errors"] == 0
    assert report_no_r7["baseline_ready_for_trial"] is True

    # With explicit R7 scorecard reporting only 3 distinct heads: delta = 7 - 3 = 4.
    report_with_r7 = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=dispatches,
        review_receipts=receipts,
        r7_scorecard={"distinct_reviewed_heads": 3},
    )
    assert report_with_r7["review_metrics"]["r7_undercount_delta"] == 4


def test_join1_unmatched_dispatches_receipts_and_integrity_violations() -> None:
    sha_a = _sha("a")
    sha_b = _sha("b")
    prs = [
        _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", sha_a),
        _make_pr(402, "2026-12-20T00:00:00Z", "2026-12-20T02:00:00Z", sha_b),
    ]

    # Unmatched dispatch + unmatched receipt tracked honestly.
    report_unmatched = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=[
            {"dispatch_id": _id("d-matched"), "repo_id": REPO_ID, "head_sha": sha_a, "role": "tier1_reviewer", "round_index": 1},
            {"dispatch_id": _id("d-orphan"), "repo_id": REPO_ID, "head_sha": sha_b, "role": "tier1_reviewer", "round_index": 1},
        ],
        review_receipts=[
            {"dispatch_id": _id("d-matched"), "repo_id": REPO_ID, "head_sha": sha_a, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
            {"dispatch_id": _id("r-orphan"), "repo_id": REPO_ID, "head_sha": sha_b, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        ],
    )
    assert report_unmatched["review_metrics"]["total_review_attempts"] == 1
    assert report_unmatched["review_metrics"]["unmatched_dispatches"] == 1
    assert report_unmatched["review_metrics"]["unmatched_receipts"] == 1
    assert report_unmatched["integrity_errors"] == 0

    # Key mismatch on same dispatch_id increments integrity_errors ONCE and blocks trial.
    report_mismatch = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=[
            {"dispatch_id": _id("d-bad"), "repo_id": REPO_ID, "head_sha": sha_a, "role": "tier1_reviewer", "round_index": 1},
        ],
        review_receipts=[
            {"dispatch_id": _id("d-bad"), "repo_id": REPO_ID, "head_sha": sha_b, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        ],
    )
    assert report_mismatch["integrity_errors"] == 1
    assert "dispatch_receipt_key_mismatch" in report_mismatch["blocking_reasons"]
    assert report_mismatch["baseline_ready_for_trial"] is False

    # Same-lab Tier 1 review receipt violates cross-lab independence (integrity error).
    report_same_lab = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=[
            {"dispatch_id": _id("d-same"), "repo_id": REPO_ID, "head_sha": sha_a, "role": "tier1_reviewer", "round_index": 1},
        ],
        review_receipts=[
            {"dispatch_id": _id("d-same"), "repo_id": REPO_ID, "head_sha": sha_a, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "openai", "reviewer_lab": "openai"},
        ],
    )
    assert report_same_lab["integrity_errors"] == 1
    assert "same_lab_tier1_review_receipt" in report_same_lab["blocking_reasons"]
    assert report_same_lab["baseline_ready_for_trial"] is False


def test_join2_escaped_defects_and_premerge_or_unmatched_rejection() -> None:
    head_1, merge_1 = _sha("a"), _sha("b")
    head_2, merge_2 = _sha("c"), _sha("d")
    prs = [
        _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T05:00:00Z", head_1, merge_1),
        _make_pr(402, "2026-12-20T00:00:00Z", "2026-12-20T05:00:00Z", head_2, merge_2),
    ]

    valid_escapes = [
        {"repo_id": REPO_ID, "merged_head_sha": head_1, "severity": "P0", "escape_kind": "revert", "discovered_utc": "2026-12-19T06:00:00Z"},
        {"repo_id": REPO_ID, "merged_head_sha": merge_1, "severity": "P1", "escape_kind": "hotfix", "discovered_utc": "2026-12-19T07:00:00Z"},
        # Exact boundary discovered_utc == merged_at -> valid post-merge escape
        {"repo_id": REPO_ID, "merged_head_sha": head_2, "severity": "P2", "escape_kind": "post_merge_bug", "discovered_utc": "2026-12-20T05:00:00Z"},
        {"repo_id": REPO_ID, "merged_head_sha": merge_2, "severity": "P3", "escape_kind": "incident", "discovered_utc": "2026-12-21T00:00:00Z"},
    ]
    dispatch, receipt = _make_review("d-401", head_1)
    clean_report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=[dispatch],
        review_receipts=[receipt],
        escapes=valid_escapes,
    )
    em = clean_report["escape_metrics"]
    assert em["p0_p1_count"] == 2
    assert em["p0_p1_rate"] == 1.0
    assert em["p2_p3_count"] == 2
    assert em["p2_p3_rate"] == 1.0
    assert em["unmatched_or_premerge_escapes"] == 0
    assert clean_report["integrity_errors"] == 0
    assert clean_report["baseline_ready_for_trial"] is True

    # Pre-merge escape + out-of-cohort SHA + wrong repo_id all rejected & increment integrity_errors.
    bad_escapes = [
        # Pre-merge (1 second before mergedAt)
        {"repo_id": REPO_ID, "merged_head_sha": head_1, "severity": "P1", "escape_kind": "hotfix", "discovered_utc": "2026-12-19T04:59:59Z"},
        # Out-of-cohort SHA
        {"repo_id": REPO_ID, "merged_head_sha": _sha("9"), "severity": "P0", "escape_kind": "revert", "discovered_utc": "2026-12-21T00:00:00Z"},
        # Wrong repo_id
        {"repo_id": 12345, "merged_head_sha": head_2, "severity": "P2", "escape_kind": "post_merge_bug", "discovered_utc": "2026-12-21T00:00:00Z"},
    ]
    bad_report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        escapes=bad_escapes,
    )
    assert bad_report["escape_metrics"]["p0_p1_count"] == 0
    assert bad_report["escape_metrics"]["p2_p3_count"] == 0
    assert bad_report["escape_metrics"]["unmatched_or_premerge_escapes"] == 3
    assert bad_report["integrity_errors"] == 3
    assert "unmatched_or_premerge_escape" in bad_report["blocking_reasons"]
    assert bad_report["baseline_ready_for_trial"] is False


def test_token_accounting_honest_unverified_codex_and_unknown_denominators() -> None:
    prs = [
        _make_pr(401, "2026-12-19T00:00:00Z", "2026-12-19T01:00:00Z", _sha("a")),
        _make_pr(402, "2026-12-20T00:00:00Z", "2026-12-20T01:00:00Z", _sha("b")),
        _make_pr(403, "2026-12-21T00:00:00Z", "2026-12-21T01:00:00Z", _sha("c")),
    ]

    # Case 1: No token records -> unverified, all 3 unknown (never zero-filled).
    r_empty = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        token_records=[],
    )
    assert r_empty["token_metrics"] == {
        "attributed_weighted_tokens": 0.0,
        "codex_weighting_status": "unverified",
        "attributed_pr_count": 0,
        "unknown_token_pr_count": 3,
        "coverage_ratio": 0.0,
    }

    # Case 2: 2 attributed (one verified, one unverified Codex) + 1 explicit None -> unverified, 1 unknown.
    r_mixed = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        token_records=[
            {"repo_id": REPO_ID, "pr_number": 401, "weighted_tokens": 1250.5, "codex_weighted_verified": True},
            {"repo_id": REPO_ID, "head_sha": _sha("b"), "provider": "codex", "weighted_tokens": 749.5, "codex_weighted_verified": False},
            {"repo_id": REPO_ID, "pr_number": 403, "weighted_tokens": None, "codex_weighted_verified": False},
        ],
    )
    assert r_mixed["token_metrics"]["attributed_weighted_tokens"] == 2000.0
    assert r_mixed["token_metrics"]["codex_weighting_status"] == "unverified"
    assert r_mixed["token_metrics"]["attributed_pr_count"] == 2
    assert r_mixed["token_metrics"]["unknown_token_pr_count"] == 1
    assert r_mixed["token_metrics"]["coverage_ratio"] == round(2 / 3, 6)

    # Case 3: All attributed records verified -> codex_weighting_status == "verified".
    r_verified = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        token_records=[
            {"repo_id": REPO_ID, "pr_number": 401, "weighted_tokens": 1000, "codex_weighted_verified": True},
            {"repo_id": REPO_ID, "head_sha": _sha("b"), "weighted_tokens": 2500, "codex_weighted_verified": True},
        ],
    )
    assert r_verified["token_metrics"]["attributed_weighted_tokens"] == 3500.0
    assert r_verified["token_metrics"]["codex_weighting_status"] == "verified"
    assert r_verified["token_metrics"]["attributed_pr_count"] == 2
    assert r_verified["token_metrics"]["unknown_token_pr_count"] == 1


def test_pre_review_ab_matched_pairs_and_fail_closed_tier1_claim() -> None:
    s1, s2, s3, s4, s5 = _sha("1"), _sha("2"), _sha("3"), _sha("4"), _sha("5")
    prs = [
        _make_pr(501, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", s1, pre_review_trial_arm="control", prospective_match_id="pair-001"),
        _make_pr(502, "2026-12-19T03:00:00Z", "2026-12-19T05:00:00Z", s2),  # arm supplied by dispatch
        _make_pr(503, "2026-12-20T00:00:00Z", "2026-12-20T02:00:00Z", s3, pre_review_trial_arm="control", prospective_match_id="pair-002"),
        _make_pr(504, "2026-12-20T03:00:00Z", "2026-12-20T05:00:00Z", s4, pre_review_trial_arm="treatment", prospective_match_id="pair-002"),
        # Unpaired treatment PR (pair-003 has no control)
        _make_pr(505, "2026-12-21T00:00:00Z", "2026-12-21T02:00:00Z", s5, pre_review_trial_arm="treatment", prospective_match_id="pair-003"),
    ]
    dispatches = [
        # Control PR #501: 2 Tier 1 attempts
        {"dispatch_id": _id("t1-1a"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 1},
        {"dispatch_id": _id("t1-1b"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 2},
        # Treatment PR #502: 2 uncounted pre-reviews + 1 Tier 1 attempt
        {"dispatch_id": _id("pre-2a"), "repo_id": REPO_ID, "head_sha": s2, "role": "pre_review", "pre_review_trial_arm": "treatment", "prospective_match_id": "pair-001", "counts_as_tier1_review": False},
        {"dispatch_id": _id("pre-2b"), "repo_id": REPO_ID, "head_sha": s2, "role": "pre_review", "pre_review_trial_arm": "treatment", "prospective_match_id": "pair-001", "counts_as_tier1_review": False},
        {"dispatch_id": _id("t1-2"), "repo_id": REPO_ID, "head_sha": s2, "role": "tier1_reviewer", "round_index": 1},
        # Control PR #503: 1 Tier 1 attempt
        {"dispatch_id": _id("t1-3"), "repo_id": REPO_ID, "head_sha": s3, "role": "tier1_reviewer", "round_index": 1},
        # Treatment PR #504: 1 pre-review + 1 Tier 1 attempt
        {"dispatch_id": _id("pre-4"), "repo_id": REPO_ID, "head_sha": s4, "role": "pre_review", "counts_as_tier1_review": False},
        {"dispatch_id": _id("t1-4"), "repo_id": REPO_ID, "head_sha": s4, "role": "tier1_reviewer", "round_index": 1},
        # Unpaired Treatment PR #505: 1 pre-review + 1 Tier 1 attempt
        {"dispatch_id": _id("pre-5"), "repo_id": REPO_ID, "head_sha": s5, "role": "pre_review", "counts_as_tier1_review": False},
        {"dispatch_id": _id("t1-5"), "repo_id": REPO_ID, "head_sha": s5, "role": "tier1_reviewer", "round_index": 1},
    ]
    receipts = [
        {"dispatch_id": _id("t1-1a"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 1, "verdict": "block", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("t1-1b"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 2, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("t1-2"), "repo_id": REPO_ID, "head_sha": s2, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("t1-3"), "repo_id": REPO_ID, "head_sha": s3, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("t1-4"), "repo_id": REPO_ID, "head_sha": s4, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        {"dispatch_id": _id("t1-5"), "repo_id": REPO_ID, "head_sha": s5, "role": "tier1_reviewer", "round_index": 1, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
    ]
    escapes = [
        {"repo_id": REPO_ID, "merged_head_sha": s1, "severity": "P1", "escape_kind": "hotfix", "discovered_utc": "2026-12-19T04:00:00Z"},
    ]

    report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=prs,
        dispatch_receipts=dispatches,
        review_receipts=receipts,
        escapes=escapes,
    )
    assert report["review_metrics"]["total_review_attempts"] == 6
    assert report["review_metrics"]["unmatched_dispatches"] == 0
    ab = report["pre_review_ab_summary"]
    assert ab["matched_pairs"] == 2
    assert ab["any_pre_review_counted_as_tier1"] is False
    assert ab["control_arm"] == {
        "prs": 2,
        "counted_review_attempts": 3,
        "p0_p1_escapes": 1,
        "pre_review_runs": 0,
    }
    assert ab["treatment_arm"] == {
        "prs": 3,
        "counted_review_attempts": 3,
        "p0_p1_escapes": 0,
        "pre_review_runs": 4,
    }

    # Fail-closed: pre_review dispatch claiming counts_as_tier1_review == True raises ValueError.
    with pytest.raises(ValueError, match="pre_review_claimed_tier1"):
        collect_baseline(
            repo_full_name=REPO_NAME,
            repo_id=REPO_ID,
            window_start_utc=WIN_START,
            window_end_utc=WIN_END,
            merged_prs=prs,
            dispatch_receipts=[
                {
                    "dispatch_id": _id("pre-bad"),
                    "repo_id": REPO_ID,
                    "head_sha": s2,
                    "role": "pre_review",
                    "counts_as_tier1_review": True,
                }
            ],
        )

    # Fail-closed: review receipt joined to a pre_review dispatch claiming Tier 1 raises ValueError.
    with pytest.raises(ValueError, match="pre_review_claimed_tier1"):
        collect_baseline(
            repo_full_name=REPO_NAME,
            repo_id=REPO_ID,
            window_start_utc=WIN_START,
            window_end_utc=WIN_END,
            merged_prs=prs,
            dispatch_receipts=[
                {
                    "dispatch_id": _id("pre-ok-d"),
                    "repo_id": REPO_ID,
                    "head_sha": s2,
                    "role": "pre_review",
                    "counts_as_tier1_review": False,
                }
            ],
            review_receipts=[
                {
                    "dispatch_id": _id("pre-ok-d"),
                    "repo_id": REPO_ID,
                    "head_sha": s2,
                    "role": "tier1_reviewer",
                    "round_index": 1,
                    "verdict": "pass",
                    "producer_lab": "anthropic",
                    "reviewer_lab": "google",
                    "counts_as_tier1_review": True,
                }
            ],
        )


def test_real_clavain_public_fixture_prospective_vs_observational_replay() -> None:
    fixture_prs = json.loads(CLAVAIN_FIXTURE_PATH.read_text(encoding="utf-8"))

    # Against frozen T0 prospective window: all 25 PRs precede T0 -> 0 merged PRs, NOT ready.
    prosp = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=fixture_prs,
        cohort_mode="prospective",
    )
    assert prosp["merged_pr_count"] == 0
    assert prosp["baseline_ready_for_trial"] is False
    assert "empty_merged_pr_cohort" in prosp["blocking_reasons"]

    # Observational pre-T0 replay: computes exact 25-PR metrics but stays strictly blocked.
    obs = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc="2026-12-05T00:00:00Z",
        window_end_utc=WIN_START,
        merged_prs=fixture_prs,
        cohort_mode="retrospective_observational_only",
    )
    assert obs["merged_pr_count"] == 25
    assert obs["lead_time_seconds"] == {
        "p50": 25138.0,
        "p95": 447340.6,
        "total": 1992739.0,
    }
    assert obs["token_metrics"]["unknown_token_pr_count"] == 25
    assert obs["token_metrics"]["codex_weighting_status"] == "unverified"
    assert obs["baseline_ready_for_trial"] is False
    assert "retrospective_observational_only" in obs["blocking_reasons"]


def test_run_baseline_cli_verify_t0_and_collect_json_markdown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. verify-t0 succeeds on frozen t0-clavain-cohort.json.
    rc = run_baseline_cli(["verify-t0", "--cohort", str(T0_COHORT_PATH)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] is True
    assert out["pre_t0_merged_pr_count"] == 25
    assert out["pre_t0_prospective_eligible"] is False

    # 2. verify-t0 fails closed on tampered cohort.
    tampered = json.loads(T0_COHORT_PATH.read_text(encoding="utf-8"))
    tampered["pre_t0_observational_summary"]["prospective_eligible"] = True
    bad_cohort_path = tmp_path / "bad_cohort.json"
    bad_cohort_path.write_text(json.dumps(tampered), encoding="utf-8")
    rc_bad = run_baseline_cli(["verify-t0", "--cohort", str(bad_cohort_path)])
    assert rc_bad != 0
    capsys.readouterr()

    # 3. collect --json & --markdown on a prospective fixture.
    secret_title = "SECRET_TITLE_TOKEN_MUST_NOT_APPEAR_IN_MARKDOWN"
    s1 = _sha("e")
    prs_path = tmp_path / "prs.json"
    prs_path.write_text(
        json.dumps([_make_pr(601, "2026-12-19T00:00:00Z", "2026-12-19T02:00:00Z", s1, title=secret_title)]),
        encoding="utf-8",
    )
    dispatches_path = tmp_path / "dispatches.json"
    dispatches_path.write_text(
        json.dumps([
            {"dispatch_id": _id("d1"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 1},
            {"dispatch_id": _id("d2"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 2},
        ]),
        encoding="utf-8",
    )
    receipts_path = tmp_path / "receipts.json"
    receipts_path.write_text(
        json.dumps([
            {"dispatch_id": _id("d1"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 1, "verdict": "block", "producer_lab": "anthropic", "reviewer_lab": "openai"},
            {"dispatch_id": _id("d2"), "repo_id": REPO_ID, "head_sha": s1, "role": "tier1_reviewer", "round_index": 2, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        ]),
        encoding="utf-8",
    )
    tokens_path = tmp_path / "tokens.json"
    tokens_path.write_text(
        json.dumps([{"repo_id": REPO_ID, "pr_number": 601, "weighted_tokens": 4200, "codex_weighted_verified": True}]),
        encoding="utf-8",
    )
    r7_path = tmp_path / "r7.json"
    r7_path.write_text(json.dumps({"distinct_reviewed_heads": 1}), encoding="utf-8")

    rc_json = run_baseline_cli([
        "collect",
        "--cohort", str(T0_COHORT_PATH),
        "--merged-prs", str(prs_path),
        "--dispatch-receipts", str(dispatches_path),
        "--review-receipts", str(receipts_path),
        "--token-records", str(tokens_path),
        "--r7-scorecard", str(r7_path),
        "--cohort-mode", "prospective",
        "--json",
    ])
    assert rc_json == 0
    report = json.loads(capsys.readouterr().out)
    validate_baseline_artifact(report)
    assert report["baseline_ready_for_trial"] is True
    assert report["review_metrics"]["repeat_review_attempts_on_same_head"] == 1
    assert report["review_metrics"]["r7_undercount_delta"] == 1
    assert report["token_metrics"]["codex_weighting_status"] == "verified"

    rc_md = run_baseline_cli([
        "collect",
        "--cohort", str(T0_COHORT_PATH),
        "--merged-prs", str(prs_path),
        "--dispatch-receipts", str(dispatches_path),
        "--review-receipts", str(receipts_path),
        "--token-records", str(tokens_path),
        "--r7-scorecard", str(r7_path),
        "--markdown",
    ])
    assert rc_md == 0
    md_out = capsys.readouterr().out
    assert "# Elench Baseline Report — `mistakeknot/Clavain`" in md_out
    assert "**READY**" in md_out
    assert "R7 Undercount Delta | `1`" in md_out
    assert secret_title not in md_out
    assert format_markdown_report(report).strip() == md_out.strip()

    # 4. Fail-closed CLI rejection when prospective window precedes T0.
    rc_pre_t0 = run_baseline_cli([
        "collect",
        "--cohort", str(T0_COHORT_PATH),
        "--merged-prs", str(CLAVAIN_FIXTURE_PATH),
        "--cohort-mode", "prospective",
        "--window-start", "2026-12-05T00:00:00Z",
        "--window-end", WIN_START,
        "--json",
    ])
    assert rc_pre_t0 == 2
    assert "prospective_window_precedes_t0" in capsys.readouterr().err

    # 5. Fail-closed CLI rejection on pre_review claiming counts_as_tier1_review == True.
    bad_disp_path = tmp_path / "bad_disp.json"
    bad_disp_path.write_text(
        json.dumps([
            {"dispatch_id": _id("pre-evil"), "repo_id": REPO_ID, "head_sha": s1, "role": "pre_review", "counts_as_tier1_review": True}
        ]),
        encoding="utf-8",
    )
    rc_evil = run_baseline_cli([
        "collect",
        "--cohort", str(T0_COHORT_PATH),
        "--merged-prs", str(prs_path),
        "--dispatch-receipts", str(bad_disp_path),
        "--json",
    ])
    assert rc_evil == 2
    assert "pre_review_claimed_tier1" in capsys.readouterr().err


def test_gh_commits_shape_multi_token_records_and_conflicting_arm_integrity() -> None:
    c1, c2 = _sha("1"), _sha("2")
    pr_gh = {
        "number": 701,
        "createdAt": "2026-12-19T00:00:00Z",
        "mergedAt": "2026-12-19T03:00:00Z",
        "headRefOid": c2,
        "mergeCommit": {"oid": _sha("3")},
        "commits": [{"oid": c1}, {"oid": c2}],
    }
    report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=[pr_gh],
        dispatch_receipts=[
            {"dispatch_id": _id("sp-1"), "repo_id": REPO_ID, "head_sha": c1, "role": "specialist", "pre_review_trial_arm": "control", "prospective_match_id": "m-701"},
            {"dispatch_id": _id("r-1"), "repo_id": REPO_ID, "head_sha": c1, "role": "tier1_reviewer", "round_index": 1},
            {"dispatch_id": _id("r-2"), "repo_id": REPO_ID, "head_sha": c2, "role": "tier1_reviewer", "round_index": 2},
        ],
        review_receipts=[
            {"dispatch_id": _id("r-1"), "repo_id": REPO_ID, "head_sha": c1, "role": "tier1_reviewer", "round_index": 1, "verdict": "block", "producer_lab": "anthropic", "reviewer_lab": "openai"},
            {"dispatch_id": _id("r-2"), "repo_id": REPO_ID, "head_sha": c2, "role": "tier1_reviewer", "round_index": 2, "verdict": "pass", "producer_lab": "anthropic", "reviewer_lab": "openai"},
        ],
        token_records=[
            {"repo_id": REPO_ID, "pr_number": 701, "weighted_tokens": 1200, "codex_weighted_verified": True},
            {"repo_id": REPO_ID, "head_sha": c2, "weighted_tokens": 800, "codex_weighted_verified": True},
        ],
    )
    assert report["review_metrics"]["post_block_reviewed_commits"] == 1
    assert report["token_metrics"]["attributed_weighted_tokens"] == 2000.0
    assert report["token_metrics"]["attributed_pr_count"] == 1
    assert report["token_metrics"]["unknown_token_pr_count"] == 0
    assert report["token_metrics"]["coverage_ratio"] == 1.0
    assert report["pre_review_ab_summary"]["control_arm"]["prs"] == 1
    assert report["pre_review_ab_summary"]["control_arm"]["counted_review_attempts"] == 2
    assert report["baseline_ready_for_trial"] is True

    # Conflicting arm tags on the same PR must trigger an integrity error.
    conflict_report = collect_baseline(
        repo_full_name=REPO_NAME,
        repo_id=REPO_ID,
        window_start_utc=WIN_START,
        window_end_utc=WIN_END,
        merged_prs=[pr_gh],
        dispatch_receipts=[
            {"dispatch_id": _id("sp-1"), "repo_id": REPO_ID, "head_sha": c1, "role": "specialist", "pre_review_trial_arm": "control", "prospective_match_id": "m-701"},
            {"dispatch_id": _id("pre-1"), "repo_id": REPO_ID, "head_sha": c2, "role": "pre_review", "pre_review_trial_arm": "treatment", "prospective_match_id": "m-701", "counts_as_tier1_review": False},
        ],
    )
    assert conflict_report["integrity_errors"] == 1
    assert "conflicting_pre_review_arm_assignment" in conflict_report["blocking_reasons"]
    assert conflict_report["baseline_ready_for_trial"] is False
