"""Offline telemetry acceptance tests. All state lives in temporary directories."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_clavain_review_gate as fixtures
import elench_metrics as metrics


CLI = Path(metrics.__file__)
HEAD = fixtures.HEAD
OTHER = "d" * 40
H2, H3 = "e" * 40, "f" * 40
TREE2, TREE3 = "2" * 40, "3" * 40
HISTORICAL = 15 * 86400
T1, T2 = "TIER_1", "TIER_2"
SECRET = "PRIVATE_DO_NOT_ECHO"


def event(tier=T1, **changes):
    row = dict(repo_id="123", work_key="mk-9.1" if tier == T1 else "mk-9.2",
               head_sha=HEAD if tier == T1 else OTHER, tier=tier, stage="verify",
               duration_seconds=4, human_intervention=False, outcome="accepted",
               producer_family="openai", reviewer_family="anthropic" if tier == T1 else "automated",
               verdict="PASS", observed_utc=fixtures.observed())
    return {**row, **changes}


def escape(tier=T2, **changes):
    row = event(tier)
    return dict(dict(repo_id=row["repo_id"], work_key=row["work_key"],
                     merged_head_sha=row["head_sha"], tier=tier, severity="P1",
                     escape_kind="hotfix", discovered_utc=fixtures.observed()), **changes)


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.GateTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.state = self.fixture.state
        self.events = self.state.parent / "events"
        self.escapes = self.state.parent / "escapes"
        self.baseline = [event(), event(T2)]
        self.events.write_text(json.dumps(self.baseline))
        self.escapes.write_text("[]")

    def read(self, **changes):
        opts = dict(state_dirs=[self.state], events_json=self.events,
                    escapes_json=self.escapes, min_prospective_samples=1)
        return metrics.report(**{**opts, **changes})

    def sealed(self, verdict="PASS"):
        aid = self.fixture.review(verdict)
        return self.fixture.commit / "receipts" / (aid + ".json")

    def blocked(self, report):
        self.assertEqual(report["signal_maturity"], "S0")
        self.assertFalse(report["tier_2_code_expansion_gate"]["eligible"])
        self.assertTrue(report["tier_2_code_expansion_gate"]["reasons"])

    def compromised(self, report):
        self.blocked(report)
        self.assertIsNone(report["matched_prospective_pairs"])
        for row in report["defect_escape_rate_by_tier"].values():
            for band in ("p0_p1", "p2_p3"):
                self.assertIsNone(row[band + "_rate"])

    def peer(self, head=OTHER):
        peer = fixtures.GateTests()
        self.addCleanup(peer.doCleanups)
        peer.setUp()
        peer.classify(head_sha=head)
        return peer

    def test_missing_inputs_unknown(self):
        r = metrics.report()
        self.blocked(r)
        for key in ("review_health", "review_matrix", "accepted_outcomes",
                    "human_interventions_total", "failed_or_unresolved_outcomes"):
            self.assertIsNone(r[key])
        self.assertIsNone(r["stage_cycle_times"]["T_queue"]["total_seconds"])
        self.assertIsNone(r["defect_escape_rate_by_tier"][T2]["p0_p1_count"])

    def test_unreadable_stream(self):
        self.sealed()
        r = self.read(events_json=self.state)
        self.blocked(r)
        self.assertIsNone(r["accepted_outcomes"])

    def test_absent_escapes(self):
        self.sealed()
        r = self.read(escapes_json=None)
        self.blocked(r)
        self.assertIsNone(r["defect_escape_rate_by_tier"][T1]["p0_p1_rate"])

    def test_empty_file_is_not_empty_array(self):
        self.sealed()
        self.escapes.write_text(" \n")
        self.blocked(self.read())

    def test_partial_jsonl_cannot_hide_escape(self):
        self.sealed()
        self.escapes.write_text(json.dumps(escape()) + '\n{"unclosed":')
        r = self.read()
        self.blocked(r)
        self.assertIsNone(r["defect_escape_rate_by_tier"][T2]["p0_p1_count"])

    def test_duplicate_json_keys(self):
        self.sealed()
        self.escapes.write_text(json.dumps(escape()).replace('"P1"', '"P1", "severity":"P3"'))
        self.blocked(self.read())

    def test_receipt_damage(self):
        path = self.sealed()
        path.write_text(json.dumps(dict(json.loads(path.read_text()), notes=SECRET)))
        r = self.read()
        self.blocked(r)
        self.assertGreater(r["integrity_errors"], 0)
        self.assertNotIn(SECRET, json.dumps(r))

    def test_resealed_receipt_must_match_admission(self):
        path = self.sealed()
        row = json.loads(path.read_text())
        del row["receipt_sha256"]
        row["verdict"] = "FAIL"
        fixtures.gate.save(path, fixtures.gate.sealed(row, "receipt_sha256"))
        self.blocked(self.read())

    def test_admission_issuance_seal(self):
        path = self.fixture.commit / "admissions" / self.sealed().name
        row = json.loads(path.read_text())
        del row["state_sha256"]
        row["tier"] = T2
        fixtures.gate.save(path, fixtures.gate.sealed(row, "state_sha256"))
        self.blocked(self.read())

    def test_admission_state_seal(self):
        path = self.fixture.commit / "admissions" / self.sealed().name
        path.write_text(path.read_text().replace("completed", "issued"))
        self.blocked(self.read())

    def test_missing_bound_receipt(self):
        self.sealed().unlink()
        r = self.read()
        self.blocked(r)
        self.assertEqual(r["integrity_errors"], 1)

    def test_orphan_receipt(self):
        (self.fixture.commit / "admissions" / self.sealed().name).unlink()
        self.blocked(self.read())

    def test_corrupt_peer_preserves_verified_counts(self):
        path = self.sealed()
        (path.parent / "bad.json").write_text("{")
        r = self.read()
        self.blocked(r)
        self.assertEqual(r["review_health"]["verdict_counts"]["PASS"], 1)

    def test_symlink_rejected(self):
        path = self.sealed()
        other = self.state.parent / "other"
        path.rename(other)
        path.symlink_to(other)
        self.blocked(self.read())

    def test_duplicate_roots_and_rounds(self):
        self.sealed()
        self.sealed("PASS WITH NOTES")
        r = self.read(state_dirs=[self.state, self.state])
        self.assertEqual(r["review_health"]["rounds_per_accepted_outcome"], 2)
        self.assertEqual(r["review_matrix"][0]["total_reviews"], 2)
        self.assertIsNone(r["review_matrix"][0]["disagreement_rate"])

    def test_negative_verdicts_are_real_reviews(self):
        for verdict in fixtures.gate.NEGATIVE:
            with self.subTest(verdict=verdict):
                f = fixtures.GateTests()
                self.addCleanup(f.doCleanups)
                f.setUp()
                f.review(verdict)
                r = self.read(state_dirs=[f.state], events_json=None)
                self.assertEqual(r["integrity_errors"], 0)
                self.assertEqual(r["review_health"]["verdict_counts"][verdict], 1)
                self.assertEqual(r["review_health"]["total_reviews"], 1)
                self.assertIsNone(r["review_health"]["rounds_per_accepted_outcome"])
                key = "fail_catch_rate" if verdict == "FAIL" else verdict.lower() + "_rate"
                self.assertEqual(r["review_matrix"][0][key], 1)

    def test_expired_zero_call(self):
        a = self.fixture.run_gate("admit")
        fixtures.gate.transition(self.fixture.commit, a, "expired")
        health = self.read()["review_health"]
        self.assertEqual(health["expired_prelaunch_zero_call"], 1)
        self.assertEqual(health["active_dangling_admissions"], 0)
        self.assertEqual(health["verdict_counts"]["UNKNOWN"], 0)

    def test_dangling_consumed(self):
        self.fixture.consumed()
        self.assertEqual(self.read()["review_health"]["active_dangling_admissions"], 1)

    def test_distinct_reviewers_same_head_and_work_count_once(self):
        self.sealed()
        self.fixture.quota.write_text(json.dumps(dict(
            governor_level=0, weekly_remaining_points=80, five_hour_remaining_points=80,
            observed_utc=fixtures.observed())))
        aid = self.fixture.consumed(reviewer_provider="neon", reviewer_family="google",
                                    reviewer_model="gemini-4-neon")
        self.fixture.run_gate("record-receipt", admission_id=aid, verdict="FAIL",
                              observed_family="google", observed_model="gemini-4-neon")
        rows = self.read()["review_matrix"]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row["comparisons"], 1)
            self.assertEqual(row["disagreement_rate"], 1)

    def test_no_accepted_totals_only(self):
        rows = [event(outcome="failed", human_intervention=True), event(T2, outcome="unresolved")]
        self.events.write_text("\n".join(map(json.dumps, rows)))
        r = self.read()
        self.assertEqual(r["accepted_outcomes"], 0)
        self.assertEqual(r["failed_or_unresolved_outcomes"], 2)
        self.assertEqual(r["human_interventions_total"], 1)
        self.assertIsNone(r["human_interventions_per_accepted_outcome"])

    def test_stages_linear_percentiles_and_dedup(self):
        rows = [event(stage=stage, duration_seconds=n, human_intervention=n == 2)
                for stage in ("queue", "preflight", "build", "verify", "rework", "human_wait")
                for n in (2, 12)]
        self.events.write_text(json.dumps(rows + rows))
        r = self.read()
        self.assertEqual(r["accepted_outcomes"], 1)
        self.assertEqual(r["human_interventions_per_accepted_outcome"], 6)
        for stats in r["stage_cycle_times"].values():
            self.assertEqual(stats["total_seconds"], 14)
            self.assertEqual(stats["p50_seconds"], 7)
            self.assertEqual(stats["p95_seconds"], 11.5)

    def test_failed_revision_cost_preserved(self):
        rows = [event(), event(head_sha=OTHER, outcome="failed", human_intervention=True)]
        self.events.write_text(json.dumps(rows))
        r = self.read()
        self.assertEqual(r["accepted_outcomes"], 1)
        self.assertEqual(r["failed_or_unresolved_outcomes"], 1)
        self.assertEqual(r["human_interventions_per_accepted_outcome"], 1)

    def test_window_and_future(self):
        self.events.write_text(json.dumps([event(observed_utc=fixtures.observed(86401)), event(T2)]))
        self.assertEqual(self.read(window_days=1)["accepted_outcomes"], 1)
        self.events.write_text(json.dumps(event(observed_utc=fixtures.observed(-3600))))
        self.assertIsNone(self.read()["accepted_outcomes"])

    def test_invalid_events(self):
        self.sealed()
        for change in (dict(stage="other"), dict(duration_seconds=True), dict(duration_seconds=-1),
                       dict(duration_seconds=float("nan")), dict(duration_seconds=1e308),
                       dict(human_intervention=1), dict(observed_utc="today"), dict(tier="TIER_3"),
                       dict(head_sha="invalid"), dict(reviewer_family=SECRET)):
            with self.subTest(change=change):
                self.events.write_text(json.dumps([*self.baseline, event(**change)]))
                r = self.read()
                self.blocked(r)
                self.assertNotIn(SECRET, json.dumps(r))

    def test_insufficient_each_tier(self):
        self.sealed()
        self.events.write_text(json.dumps([*self.baseline, event(stage="queue")]))
        self.blocked(self.read(min_prospective_samples=2))

    def test_baseline_without_matched_comparison(self):
        self.sealed()
        r = self.read()
        self.assertEqual(r["signal_maturity"], "S1")
        self.assertFalse(r["tier_2_code_expansion_gate"]["eligible"])

    def matched(self):
        self.sealed()
        rows = [dict(row, prospective_match_id="trial-1") for row in self.baseline]
        self.events.write_text(json.dumps(rows))
        return rows

    def check_rejected(self, rows, *peers, reason="unverified_acceptances"):
        self.events.write_text(json.dumps(rows))
        r = self.read(state_dirs=[self.state, *(p.state for p in peers)])
        self.compromised(r)
        self.assertIn(reason, r["tier_2_code_expansion_gate"]["reasons"])
        if reason == "unverified_acceptances":
            self.assertEqual(r["integrity_errors"], 0)
        else:
            self.assertGreater(r["integrity_errors"], 0)
        return r

    def test_historical_tree_links_omitted_tree_to_denials(self):
        rows = self.matched()
        rows.append(event(T2, stage="build", outcome="failed", tree_sha=TREE2,
                          observed_utc=fixtures.observed(HISTORICAL)))
        refusal = event(T2, head_sha=H2, tree_sha=TREE2, work_key="mk-ref",
                        outcome="unresolved", verdict="SAFETY_REFUSAL")
        with self.subTest(source="event"):
            self.check_rejected([*rows, refusal])
        for verdict in fixtures.gate.NEGATIVE:
            with self.subTest(verdict=verdict):
                peer = self.peer(H2)
                peer.classify(T2, head_sha=H2)
                peer.review(verdict, head_sha=H2, tree_sha=TREE2, work_key="mk-ref")
                r = self.check_rejected(rows, peer)
                self.assertEqual(r["failed_or_unresolved_outcomes"], 0)
                self.assertIsNone(r["stage_cycle_times"]["T_build"]["total_seconds"])

    def test_historical_tree_conflicts_with_gate_or_current_tree(self):
        base, candidate = self.matched()
        for old_tree, retry in ((fixtures.TREE, candidate), (TREE2, dict(candidate, tree_sha=TREE3))):
            with self.subTest(tree=old_tree):
                old = event(T2, stage="build", tree_sha=old_tree, outcome="failed",
                            observed_utc=fixtures.observed(HISTORICAL))
                self.check_rejected([base, retry, old], reason="gate_tier_or_tree_conflict")

    def test_historical_failed_event_conflicts_with_separate_gate_head(self):
        rows = self.matched()
        peer = self.peer(H2)
        peer.run_gate("admit", head_sha=H2, tree_sha=TREE2, work_key="mk-old")
        old = event(T2, head_sha=H2, work_key="mk-old", outcome="failed",
                    observed_utc=fixtures.observed(HISTORICAL))
        self.check_rejected([*rows, old], peer, reason="gate_tier_or_tree_conflict")

    def test_ungated_tree_cannot_change_tier_across_heads(self):
        base, candidate = self.matched()
        for age in (3600, HISTORICAL):
            with self.subTest(age=age):
                failed = event(T1, stage="build", head_sha=H2, tree_sha=TREE2, work_key="mk-old",
                               outcome="failed", verdict="FAIL", observed_utc=fixtures.observed(age))
                self.check_rejected([base, dict(candidate, tree_sha=TREE2), failed],
                                    reason="gate_tier_or_tree_conflict")

    def test_refusal_without_tree_follows_gate_and_event_bindings(self):
        base, candidate = self.matched()
        old = self.peer(H2)
        old.run_gate("admit", head_sha=H2, tree_sha=TREE2, work_key="mk-old")
        retry = self.peer(H3)
        retry.review("PASS", head_sha=H3, tree_sha=TREE2, work_key="mk-new")
        refusal = event(T1, head_sha=H2, work_key="mk-ref", outcome="failed",
                        verdict="SAFETY_REFUSAL", observed_utc=fixtures.observed(3600))
        with self.subTest(tier=T1):
            self.check_rejected([dict(base, head_sha=H3, work_key="mk-new"), candidate, refusal],
                                old, retry)
        build = event(T2, head_sha=H2, work_key="mk-old", tree_sha=TREE2, stage="build",
                      outcome="failed", observed_utc=fixtures.observed(7200))
        self.check_rejected([base, dict(candidate, tree_sha=TREE2), build, dict(refusal, tier=T2)])

    def test_refused_work_follows_event_commit_alias(self):
        rows = self.matched()
        rows.append(event(T2, stage="build", work_key="mk-ref", outcome="failed",
                          observed_utc=fixtures.observed(3600)))
        refusal = event(T2, head_sha=H2, work_key="mk-ref", outcome="failed",
                        verdict="SAFETY_REFUSAL", observed_utc=fixtures.observed(7200))
        with self.subTest(source="event"):
            self.check_rejected([*rows, refusal])
        peer = self.peer(H2)
        peer.review("SAFETY_REFUSAL", head_sha=H2, tree_sha=TREE2, work_key="mk-ref")
        self.check_rejected(rows, peer)

    def test_refusal_follows_gate_work_from_event_alias(self):
        base, candidate = self.matched()
        peer = self.peer(H2)
        peer.run_gate("admit", head_sha=H2, tree_sha=TREE2, work_key="mk-old")
        refusal = event(T1, head_sha=H2, work_key="mk-alias", outcome="failed",
                        verdict="SAFETY_REFUSAL")
        self.check_rejected([base, dict(candidate, head_sha=H3, work_key="mk-old"), refusal], peer)

    def test_refusal_closes_alternating_tree_and_work_chain(self):
        base, candidate = self.matched()
        refusal = event(T2, head_sha=H2, work_key="mk-ref", outcome="unresolved",
                        verdict="SAFETY_REFUSAL", observed_utc=fixtures.observed(HISTORICAL))
        link = event(T2, head_sha=H3, tree_sha=TREE2, work_key="mk-ref", outcome="failed",
                     observed_utc=fixtures.observed(HISTORICAL))
        bridge = event(T2, head_sha="4" * 40, tree_sha=TREE2, work_key="mk-next",
                       outcome="failed", observed_utc=fixtures.observed(3600))
        alias = event(T2, work_key="mk-next", tree_sha=TREE3, outcome="failed",
                      observed_utc=fixtures.observed(60))
        rows = [base, candidate, alias, bridge, link]
        self.check_rejected([*rows, refusal])
        self.events.write_text(json.dumps([*rows, dict(refusal, repo_id="124")]))
        self.assertTrue(self.read()["tier_2_code_expansion_gate"]["eligible"])

    def test_ordinary_denial_allows_new_tree_under_same_work(self):
        base, candidate = self.matched()
        candidate.update(head_sha=H3, tree_sha=TREE3, work_key="mk-1")
        self.events.write_text(json.dumps([base, candidate]))
        for verdict in ("FAIL", "UNKNOWN"):
            with self.subTest(verdict=verdict):
                peer = self.peer(H2)
                peer.review(verdict, head_sha=H2, tree_sha=TREE2, work_key="mk-1")
                r = self.read(state_dirs=[self.state, peer.state])
                self.assertTrue(r["tier_2_code_expansion_gate"]["eligible"])

    def test_alias_failure_requires_fresh_verification(self):
        base, candidate = self.matched()
        verify = dict(candidate, observed_utc=fixtures.observed(7200))
        failed = event(T2, stage="rework", outcome="failed", verdict="FAIL",
                       work_key="mk-alias", observed_utc=fixtures.observed(3600))
        retry = dict(candidate, observed_utc=fixtures.observed(60))
        self.check_rejected([base, verify, failed, dict(retry, stage="queue")])
        self.events.write_text(json.dumps([base, verify, failed, retry]))
        self.assertTrue(self.read()["tier_2_code_expansion_gate"]["eligible"])

    def test_latest_alias_failure_invalidates_both_tiers(self):
        rows = self.matched()
        for target, other in (rows, rows[::-1]):
            for stage in ("verify", "rework"):
                with self.subTest(tier=target["tier"], stage=stage):
                    accepted = dict(target, observed_utc=fixtures.observed(7200))
                    failed = event(target["tier"], stage=stage, work_key="mk-alias",
                                   outcome="failed", verdict="FAIL", observed_utc=fixtures.observed(10))
                    self.check_rejected([failed, other, accepted], reason="events_invalid")

    def test_alias_ties_reject_conflicting_outcomes_or_verdicts(self):
        base, candidate = self.matched()
        alias = dict(candidate, work_key="mk-alias", prospective_match_id=None,
                     outcome="failed", verdict="FAIL")
        with self.subTest(conflict="outcome"):
            self.check_rejected([base, candidate, alias], reason="events_invalid")
        # Even if followed by a fresh verification, contradictory verdicts are invalid.
        failed = dict(alias, work_key="mk-9.2", observed_utc=fixtures.observed(7200))
        other = dict(alias, verdict="UNKNOWN", observed_utc=failed["observed_utc"])
        self.check_rejected([base, candidate, failed, other], reason="events_invalid")

    def test_matched_no_regression(self):
        self.matched()
        r = self.read()
        self.assertEqual(r["signal_maturity"], "S2")
        self.assertTrue(r["tier_2_code_expansion_gate"]["eligible"])
        self.assertTrue(r["tier_2_code_expansion_gate"]["separate_ratified_policy_pr_required"])

    def test_mismatched_pairs(self):
        self.sealed()
        rows = [dict(row, prospective_match_id=f"trial-{i}")
                for i, row in enumerate(self.baseline, 1)]
        self.events.write_text(json.dumps(rows))
        r = self.read()
        self.assertEqual(r["streams"]["events"], "observed")
        self.assertEqual(r["integrity_errors"], 0)
        self.assertEqual(r["signal_maturity"], "S1")
        self.assertEqual(r["matched_prospective_pairs"], 0)
        self.assertFalse(r["tier_2_code_expansion_gate"]["eligible"])
        self.assertIn("insufficient_matched_prospective_pairs",
                      r["tier_2_code_expansion_gate"]["reasons"])

    def test_duplicate_match_cannot_evict_escaping_candidate(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        # A second clean pair still meets the minimum if the first disappears.
        peer = self.peer("e" * 40)
        peer.review("PASS", head_sha="e" * 40, work_key="clean", tree_sha="1" * 40)
        rows += [event(head_sha="e" * 40, work_key="clean", prospective_match_id="trial-2"),
                 event(T2, head_sha="f" * 40, work_key="extra", prospective_match_id="trial-2")]
        # An unmatched baseline escape masks the cohort-wide increase. Dropping
        # trial-1 would leave only a clean matched pair and make the gate pass.
        historical = self.peer("3" * 40)
        historical.review("PASS", head_sha="3" * 40, work_key="history", tree_sha="4" * 40)
        rows.append(event(head_sha="3" * 40, work_key="history"))
        self.escapes.write_text(json.dumps([escape(), escape(T1, merged_head_sha="3" * 40,
                                                            work_key="history")]))
        self.events.write_text(json.dumps(rows))
        roots = [peer.state, self.state, historical.state]
        before = self.read(state_dirs=roots)
        self.assertEqual(before["matched_prospective_pairs"], 2)
        self.assertIn("matched_p0_p1_regression", before["tier_2_code_expansion_gate"]["reasons"])
        rows.append(event(T2, head_sha="2" * 40, work_key="duplicate",
                          prospective_match_id="trial-1"))
        self.events.write_text(json.dumps(rows))
        r = self.read(state_dirs=roots)
        self.compromised(r)
        self.assertGreater(r["integrity_errors"], 0)
        self.assertIn("duplicate_prospective_match_id", r["tier_2_code_expansion_gate"]["reasons"])

    def test_gate_tier_cannot_be_relabeled(self):
        self.matched()
        for status in ("completed", "consumed", "issued", "expired"):
            with self.subTest(status=status):
                peer = self.peer()
                opts = dict(head_sha=OTHER, tree_sha="1" * 40, work_key="mk-9.2")
                if status == "completed":
                    peer.review("PASS", **opts)
                elif status == "consumed":
                    peer.consumed(**opts)
                else:
                    a = peer.run_gate("admit", **opts)
                    if status == "expired":
                        fixtures.gate.transition(peer.commit.parent / OTHER, a, status)
                r = self.read(state_dirs=[self.state, peer.state])
                self.compromised(r)
                self.assertIn("unverified_acceptances", r["tier_2_code_expansion_gate"]["reasons"])

    def test_attested_tree_tier_conflict(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        rows[1]["tree_sha"] = fixtures.TREE
        self.events.write_text(json.dumps(rows))
        self.compromised(self.read())

    def test_failed_event_cannot_contradict_gate_tier(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        rows.append(event(T2, head_sha=HEAD, work_key="alias", outcome="failed"))
        self.events.write_text(json.dumps(rows))
        r = self.read()
        self.compromised(r)
        self.assertGreater(r["integrity_errors"], 0)

    def test_ungated_head_cannot_change_tier_by_work_alias(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        for age in (3600, 15 * 86400):
            with self.subTest(age=age):
                failed = event(T1, head_sha=OTHER, work_key="mk-alias", stage="build",
                               outcome="failed", verdict="FAIL", observed_utc=fixtures.observed(age))
                self.events.write_text(json.dumps([*rows, failed]))
                r = self.read()
                self.compromised(r)
                self.assertEqual(r["streams"]["events"], "invalid")
                self.assertGreater(r["integrity_errors"], 0)

    def test_event_refusal_blocks_retries_across_aliases_and_windows(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        for tier, target in ((T1, base), (T2, candidate)):
            for age in (3600, 15 * 86400):
                for identity in ("retry", "head", "work", "tree"):
                    with self.subTest(tier=tier, age=age, identity=identity):
                        refusal = event(tier, repo_id=123, outcome="unresolved",
                                        reviewer_family="google", verdict="SAFETY_REFUSAL",
                                        observed_utc=fixtures.observed(age))
                        if identity in ("work", "tree"):
                            refusal["head_sha"] = "e" * 40
                        if identity in ("head", "tree"):
                            refusal["work_key"] = "mk-alias"
                        retry = target.copy()
                        if identity == "tree":
                            refusal["tree_sha"] = retry["tree_sha"] = (
                                fixtures.TREE if tier == T1 else "1" * 40)
                        other = candidate if tier == T1 else base
                        self.events.write_text(json.dumps([other, retry, refusal]))
                        r = self.read()
                        self.compromised(r)
                        self.assertIn("unverified_acceptances", r["tier_2_code_expansion_gate"]["reasons"])
                        self.assertEqual(r["integrity_errors"], 0)
                        self.assertEqual(r["review_health"]["total_reviews"], 1)
                        self.assertEqual(r["review_health"]["verdict_counts"]["SAFETY_REFUSAL"], 0)
                        if age > 14 * 86400:
                            self.assertEqual(r["failed_or_unresolved_outcomes"], 0)

    def test_event_refusal_does_not_duplicate_gate_review(self):
        self.sealed("SAFETY_REFUSAL")
        self.events.write_text(json.dumps(event(outcome="failed", verdict="SAFETY_REFUSAL")))
        r = self.read()
        self.assertEqual(r["review_health"]["total_reviews"], 1)
        self.assertEqual(r["review_health"]["verdict_counts"]["SAFETY_REFUSAL"], 1)
        self.assertEqual(r["review_matrix"][0]["total_reviews"], 1)

    def test_tier_two_work_refusal_without_admission(self):
        self.matched()
        peer = self.peer("e" * 40)
        peer.review("SAFETY_REFUSAL", head_sha="e" * 40, tree_sha="1" * 40, work_key="mk-9.2")
        r = self.read(state_dirs=[self.state, peer.state])
        self.compromised(r)
        self.assertEqual(r["integrity_errors"], 0)
        self.assertIn("unverified_acceptances", r["tier_2_code_expansion_gate"]["reasons"])

    def test_historical_denials_and_tier_survive_window(self):
        now = datetime.now(timezone.utc)
        class Past(datetime):
            @classmethod
            def now(cls, tz):
                return now - timedelta(days=15)

        self.matched()
        for verdict in ("SAFETY_REFUSAL", "FAIL", "UNKNOWN", "PASS"):
            with self.subTest(verdict=verdict):
                head = OTHER if verdict == "PASS" else HEAD
                peer = self.peer(head)
                with patch.object(fixtures.gate, "datetime", Past):
                    peer.quota.write_text(json.dumps(dict(fixtures.pool(80, 80, 80),
                                                         observed_utc=Past.now(timezone.utc).isoformat())))
                    peer.review(verdict, head_sha=head,
                                tree_sha="1" * 40 if verdict == "PASS" else fixtures.TREE)
                # Prove the historical receipt alone binds even without marker copies.
                for name in ("negative.json", "safety_refusal.json"):
                    for marker in peer.state.rglob(name):
                        marker.unlink()
                r = self.read(state_dirs=[peer.state, self.state])
                self.assertEqual(r["review_health"]["total_reviews"], 1)
                self.assertEqual(r["integrity_errors"], 1 if verdict == "PASS" else 0)
                self.compromised(r)

    def test_denial_aliases_across_roots(self):
        self.matched()
        for verdict in fixtures.gate.NEGATIVE:
            for same_work, same_tree in ((True, True), (True, False), (False, True)):
                with self.subTest(verdict=verdict, work=same_work, tree=same_tree):
                    peer = self.peer("e" * 40)
                    peer.review(verdict, head_sha="e" * 40,
                                work_key="mk-9.1" if same_work else "different",
                                tree_sha=fixtures.TREE if same_tree else "1" * 40)
                    for roots in ([peer.state, self.state], [self.state, peer.state]):
                        r = self.read(state_dirs=roots)
                        self.assertEqual(r["integrity_errors"], 0)
                        if same_tree or verdict == "SAFETY_REFUSAL":
                            self.compromised(r)
                        else:
                            self.assertEqual(r["signal_maturity"], "S2")

    def test_crash_residual_markers(self):
        self.matched()
        for group, verdict in (("commits", "SAFETY_REFUSAL"), ("trees", "SAFETY_REFUSAL"),
                               ("work_keys", "SAFETY_REFUSAL"), ("pending", "SAFETY_REFUSAL"),
                               ("trees", "FAIL"), ("trees", "UNKNOWN")):
            with self.subTest(group=group, verdict=verdict):
                peer = self.peer("e" * 40)
                aid = peer.consumed(head_sha="e" * 40)
                save = fixtures.gate.save

                def interrupt(path, data):
                    if path.parent.name == "receipts":
                        raise OSError("interrupted")
                    save(path, data)
                    if group == "pending" and path.parent.name == ".pending-refusals":
                        raise OSError("interrupted")

                with patch.object(fixtures.gate, "save", interrupt):
                    peer.run_gate("record-receipt", denied=True, head_sha="e" * 40,
                                  verdict=verdict, admission_id=aid)
                for path in peer.state.rglob("safety_refusal.json"):
                    if path.relative_to(peer.state).parts[0] != group:
                        path.unlink()
                self.assertFalse(list(peer.state.glob("commits/*/*/receipts/*.json")))
                r = self.read(state_dirs=[self.state, peer.state])
                self.compromised(r)
                self.assertGreater(r["integrity_errors"], 0)
                self.assertIn("unverified_acceptances", r["tier_2_code_expansion_gate"]["reasons"])
                self.assertEqual(r["review_health"]["verdict_counts"][verdict], 1)

    def test_residual_marker_copies_count_once_and_preserve_dangling(self):
        aid = self.fixture.consumed()
        save = fixtures.gate.save

        def interrupt(path, data):
            if path.parent.name == "receipts":
                raise OSError("interrupted")
            save(path, data)

        with patch.object(fixtures.gate, "save", interrupt):
            self.fixture.run_gate("record-receipt", denied=True, verdict="SAFETY_REFUSAL",
                                  admission_id=aid)
        r = self.read()
        self.compromised(r)
        self.assertEqual(r["review_health"]["verdict_counts"]["SAFETY_REFUSAL"], 1)
        self.assertEqual(r["review_health"]["active_dangling_admissions"], 1)
        self.assertEqual(r["integrity_errors"], 1)

    def test_marker_seal_and_location(self):
        self.sealed("SAFETY_REFUSAL")
        marker = self.fixture.commit / "safety_refusal.json"
        other = self.state / "work_keys" / "123" / "wrong"
        other.mkdir()
        marker.rename(other / marker.name)
        self.assertGreater(self.read()["integrity_errors"], 0)
        (other / marker.name).rename(marker)
        marker.write_text(marker.read_text().replace("SAFETY_REFUSAL", "FAIL"))
        self.assertGreater(self.read()["integrity_errors"], 0)

    def test_latest_verify_failure_survives_queue_acceptance(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        for extra in (dict(verdict="FAIL", reviewer_family="openai"), {}):
            rows = [base, dict(candidate, observed_utc=fixtures.observed(7200)),
                    dict(candidate, observed_utc=fixtures.observed(3600), outcome="failed",
                         verdict="FAIL"), dict(candidate, stage="queue", **extra)]
            for ordered in (rows, rows[::-1]):
                self.events.write_text(json.dumps(ordered))
                self.compromised(self.read())

    def test_nonverify_failure_invalidates_earlier_verification(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        for stage in ("rework", "build", "preflight", "human_wait", "queue"):
            for outcome, verdict in (("failed", "FAIL"), ("unresolved", "PASS")):
                with self.subTest(stage=stage, outcome=outcome):
                    rows = [base, dict(candidate, observed_utc=fixtures.observed(7200)),
                            event(T2, stage=stage, outcome=outcome, verdict=verdict,
                                  observed_utc=fixtures.observed(3600)),
                            dict(candidate, stage="queue", observed_utc=fixtures.observed(60))]
                    self.events.write_text(json.dumps(rows))
                    r = self.read()
                    self.compromised(r)
                    self.assertIn("unverified_acceptances", r["tier_2_code_expansion_gate"]["reasons"])

    def test_rework_failure_tied_with_verification_fails_closed(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        failed = dict(candidate, stage="rework", outcome="failed", verdict="FAIL")
        for rows in ([base, candidate, failed], [base, failed, candidate]):
            self.events.write_text(json.dumps(rows))
            self.compromised(self.read())

    def test_fresh_verification_after_rework_restores_acceptance(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        rows = [base, dict(candidate, observed_utc=fixtures.observed(7200)),
                event(T2, stage="rework", outcome="failed", verdict="FAIL",
                      observed_utc=fixtures.observed(3600)),
                dict(candidate, observed_utc=fixtures.observed(60))]
        self.events.write_text(json.dumps(rows[::-1]))
        self.assertTrue(self.read()["tier_2_code_expansion_gate"]["eligible"])
        self.escapes.write_text(json.dumps(escape(discovered_utc=fixtures.observed(120))))
        r = self.read()
        self.compromised(r)
        self.assertIn("unmatched_escapes", r["tier_2_code_expansion_gate"]["reasons"])

    def test_queue_acceptance_cannot_predate_receipt(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        self.events.write_text(json.dumps([dict(base, stage="queue",
                                               observed_utc=fixtures.observed(7200)), candidate]))
        self.escapes.write_text(json.dumps(escape(T1, discovered_utc=fixtures.observed(3600))))
        r = self.read()
        self.compromised(r)
        self.assertIn("unmatched_escapes", r["tier_2_code_expansion_gate"]["reasons"])

    def test_nonverify_acceptance_requires_independent_pass(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        for change in (dict(verdict="FAIL"), dict(reviewer_family="openai")):
            self.events.write_text(json.dumps([dict(base, stage="queue", **change), candidate]))
            self.compromised(self.read())

    def test_unverified_acceptances_null_comparison(self):
        self.matched()
        base, candidate = json.loads(self.events.read_text())
        self.events.write_text(json.dumps([base, dict(candidate, stage="queue")]))
        r = self.read()
        self.assertIn("unverified_acceptances", r["tier_2_code_expansion_gate"]["reasons"])
        self.compromised(r)

    def test_unrelated_review_cannot_qualify_baseline(self):
        self.matched()
        self.events.write_text(self.events.read_text().replace("mk-9.1", "mk-9.3"))
        self.blocked(self.read())

    def test_negative_receipt_contradicts_acceptance(self):
        self.sealed("UNKNOWN")
        self.blocked(self.read())

    def test_candidate_failed_verification(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        rows[1]["verdict"] = "FAIL"
        self.events.write_text(json.dumps(rows))
        self.blocked(self.read())

    def test_queue_alone_cannot_attest_candidate_verification(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        rows[1]["stage"] = "queue"
        self.events.write_text(json.dumps(rows))
        self.blocked(self.read())

    def test_out_of_window_escapes_do_not_affect_current_observations(self):
        self.matched()
        self.escapes.write_text(json.dumps(escape(discovered_utc=fixtures.observed(15 * 86400))))
        self.assertTrue(self.read()["tier_2_code_expansion_gate"]["eligible"])

    def test_discovery_before_verification_invalidates_comparison(self):
        self.matched()
        self.escapes.write_text(json.dumps(escape(discovered_utc=fixtures.observed(3600))))
        self.blocked(self.read())

    def test_matched_regression_cannot_hide_in_larger_cohort(self):
        baseline = ("123", "a", HEAD, T1)
        candidate = ("123", "b", OTHER, T2)
        extra = ("124", "a", HEAD, T1)
        more = ("124", "b", OTHER, T2)
        reasons = []
        pairs = metrics.comparison({baseline: "1", candidate: "1", extra: None, more: None},
                                   {(extra, True), (candidate, True)}, 1, reasons)
        self.assertEqual(pairs, 1)
        self.assertEqual(reasons, ["matched_p0_p1_regression", "matched_total_regression"])

    def test_conflicting_outcomes_are_order_independent(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        rows.append(dict(rows[0], outcome="failed"))
        rows.append(dict(rows[0], observed_utc=fixtures.observed()))
        for ordered in (rows, rows[::-1]):
            self.events.write_text(json.dumps(ordered))
            self.blocked(self.read())

    def test_disagreement_across_revisions_scoped_by_repo(self):
        first = event()
        second = event(head_sha=OTHER, reviewer_family="google", verdict="FAIL")
        rows = metrics.review_matrix([first, second, dict(first, repo_id="124")])
        self.assertEqual([row["comparisons"] for row in rows], [1, 1])
        self.assertEqual([row["disagreements"] for row in rows], [1, 1])

    def test_replaying_stage_cannot_add_prospective_samples(self):
        self.matched()
        rows = json.loads(self.events.read_text())
        self.events.write_text(json.dumps(rows + [dict(row, stage="build") for row in rows]))
        r = self.read(min_prospective_samples=2)
        self.blocked(r)
        self.assertEqual(r["matched_prospective_pairs"], 1)

    def test_severe_regression(self):
        self.matched()
        for severity in ("P0", "P1"):
            self.escapes.write_text(json.dumps([escape(severity=severity)]))
            r = self.read()
            self.assertEqual(r["signal_maturity"], "S1")
            self.assertFalse(r["tier_2_code_expansion_gate"]["eligible"])
            self.assertEqual(r["defect_escape_rate_by_tier"][T2]["p0_p1_rate"], 1)

    def test_minor_escapes_separate_and_deduplicated(self):
        self.matched()
        rows = [escape(severity=s) for s in ("P2", "P3")]
        self.escapes.write_text("\n".join(map(json.dumps, rows + rows)))
        r = self.read()
        self.assertEqual(r["defect_escape_rate_by_tier"][T2]["p2_p3_rate"], 1)
        self.assertEqual(r["defect_escape_rate_by_tier"][T2]["p0_p1_rate"], 0)
        self.assertFalse(r["tier_2_code_expansion_gate"]["eligible"])
        self.assertEqual(r["signal_maturity"], "S1")
        for reason in ("p2_p3_regression", "matched_p2_p3_regression"):
            self.assertIn(reason, r["tier_2_code_expansion_gate"]["reasons"])

    def test_minor_nonregression(self):
        self.matched()
        for rows in ([escape(T1, severity="P2")],
                     [escape(T1, severity="P2"), escape(T2, severity="P3")]):
            self.escapes.write_text(json.dumps(rows))
            self.assertTrue(self.read()["tier_2_code_expansion_gate"]["eligible"])

    def test_matched_minor_and_total_regressions(self):
        a, b = ("123", "a", HEAD, T1), ("123", "b", OTHER, T2)
        c, d = ("124", "a", HEAD, T1), ("124", "b", OTHER, T2)
        reasons = []
        metrics.comparison({a: "1", b: "1", c: None, d: None},
                           {(c, False), (b, False)}, 1, reasons)
        self.assertIn("matched_p2_p3_regression", reasons)
        self.assertNotIn("p2_p3_regression", reasons)
        # Both bands tie but more distinct candidate outcomes are affected.
        reasons = []
        metrics.comparison({a: "1", b: "1", c: "2", d: "2"},
                           {(a, False), (a, True), (b, False), (d, True)}, 1, reasons)
        self.assertCountEqual(reasons, ["total_regression", "matched_total_regression"])

    def test_equal_nonzero_rates(self):
        self.matched()
        self.escapes.write_text(json.dumps([escape(T1), escape(T2)]))
        self.assertTrue(self.read()["tier_2_code_expansion_gate"]["eligible"])

    def test_unmatched_escape_cannot_silently_disappear(self):
        self.matched()
        self.escapes.write_text(json.dumps(escape(merged_head_sha="9" * 40)))
        self.blocked(self.read())

    def test_missing_state(self):
        self.blocked(self.read())

    def test_missing_state_suppresses_tier_two_only_comparison(self):
        self.events.write_text(json.dumps([event(T2)]))
        r = self.read(state_dirs=())
        self.assertEqual(r["streams"]["state"], "missing")
        self.assertEqual(r["accepted_outcomes"], 1)
        self.compromised(r)

    def test_partial_state(self):
        self.matched()
        for bad in (self.state.parent / "missing", self.events):
            r = self.read(state_dirs=[bad, self.state])
            self.blocked(r)
            self.assertEqual(r["streams"]["state"], "partial")
            self.assertGreater(r["integrity_errors"], 0)

    def test_naive_now_rejected(self):
        with self.assertRaises(ValueError):
            self.read(now=datetime(2026, 12, 18))

    def test_negative_zero_percentiles(self):
        self.events.write_text(json.dumps(event(duration_seconds=-0.0)))
        stats = self.read()["stage_cycle_times"]["T_verify"]
        for field in ("p50_seconds", "p95_seconds"):
            self.assertEqual(json.dumps(stats[field]), "0.0")

    def test_bounded_stream_and_gate_files(self):
        receipt = self.sealed("UNKNOWN")
        marker = self.state / "trees" / "123" / fixtures.TREE / "negative.json"
        for path in (self.events, self.escapes, receipt, marker,
                     self.fixture.commit / "admissions" / receipt.name):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                limit = (16 if path in (self.events, self.escapes) else 1) * 1024**2
                path.write_bytes(original.ljust(limit + 1))
                r = self.read()
                path.write_bytes(original)
                self.assertGreater(r["integrity_errors"], 0)

    def test_fifo_and_symlink_inputs(self):
        receipt = self.sealed("SAFETY_REFUSAL")
        for path in (self.events, receipt, self.fixture.commit / "safety_refusal.json",
                     self.fixture.commit / "admissions" / receipt.name):
            backup = path.with_suffix(".bak")
            path.rename(backup)
            for kind in ("symlink", "fifo"):
                with self.subTest(kind=kind, path=path.name):
                    if kind == "fifo":
                        os.mkfifo(path)
                    else:
                        path.symlink_to(backup)
                    result = subprocess.run([CLI, "report", "--state-dir", self.state,
                                             "--events-json", self.events, "--escapes-json",
                                             self.escapes], check=True, capture_output=True, timeout=5)
                    path.unlink()
                    r = json.loads(result.stdout)
                    if path == self.events:
                        self.assertNotEqual(r["streams"]["events"], "observed")
                    else:
                        self.assertGreater(r["integrity_errors"], 0)
            backup.rename(path)

    def test_no_mutations_or_leaks(self):
        aid = self.fixture.consumed()
        self.fixture.run_gate("record-receipt", admission_id=aid, notes=SECRET)
        self.events.write_text(json.dumps([event(diff=SECRET, prospective_match_id="private-match"),
                                           event(T2, prospective_match_id="private-match"),
                                           event(T2, work_key="private-alias", tree_sha="1" * 40,
                                                 outcome="failed", verdict="SAFETY_REFUSAL",
                                                 observed_utc=fixtures.observed(15 * 86400))]))
        root = self.state.parent
        for path in [root, *root.rglob("*")]:
            path.chmod(0o555 if path.is_dir() else 0o444)
            self.addCleanup(path.chmod, 0o700 if path.is_dir() else 0o600)

        def snapshot():
            return {p: (p.stat().st_mode, p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                    for p in [root, *root.rglob("*")]}

        before = snapshot()
        for flag in ("--markdown", "--json"):
            args = ["report", "--state-dir", self.state, "--events-json", self.events,
                    "--escapes-json", self.escapes, flag]
            result = subprocess.run([CLI, *args], check=True, capture_output=True, timeout=10)
            shim = subprocess.run([CLI.with_name("alephspect_metrics.py"), *args],
                                  check=True, capture_output=True, timeout=10)
            self.assertEqual(shim.stdout, result.stdout)
            self.assertEqual(shim.stderr, b"")
            for token in (SECRET, "mk-9.1", "mk-9.2", "private-match", "private-alias", "1" * 40, str(root), aid,
                          HEAD, OTHER, fixtures.TREE, fixtures.MODEL, '"123"', "repo_id"):
                self.assertNotIn(token.encode(), result.stdout + result.stderr)
            self.assertEqual(result.stderr, b"")
            if flag == "--json":
                self.assertEqual(json.loads(result.stdout)["signal_maturity"], "S0")
            else:
                self.assertIn(b"T_queue", result.stdout)
                self.assertIn(b"ratified policy PR", result.stdout)
        self.assertEqual(snapshot(), before)

    def test_cli_bounds_and_redacted_errors(self):
        for args in (["--window-days", "366"], ["--window-days", "0"],
                     ["--min-prospective-samples", "0"], ["--window-days", SECRET],
                     ["--json", "--markdown"], ["--" + SECRET]):
            p = subprocess.run([CLI, "report", *args], capture_output=True, timeout=10)
            self.assertEqual(p.returncode, 2)
            self.assertNotIn(SECRET.encode(), p.stderr + p.stdout)

    def test_alephspect_metrics_shim_cli_and_import(self):
        import alephspect_metrics as shim
        self.assertIs(shim.main, metrics.main)
        shim_cli = CLI.parent / "alephspect_metrics.py"
        p_new = subprocess.run([CLI, "report", "--state-dir", self.state, "--events-json",
                                self.events, "--escapes-json", self.escapes, "--json"],
                               check=True, capture_output=True, text=True, timeout=10)
        p_shim = subprocess.run([shim_cli, "report", "--state-dir", self.state, "--events-json",
                                 self.events, "--escapes-json", self.escapes, "--json"],
                                check=True, capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(p_shim.stdout), json.loads(p_new.stdout))
