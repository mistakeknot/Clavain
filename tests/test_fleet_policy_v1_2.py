#!/usr/bin/env -S python3 -I
"""Validate ratified fleet-policy.yaml v1.2 against both deterministic enforcers."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import clavain_review_gate as gate
import clavain_verify_tier as verify

POLICY_V12 = ROOT / "config/fleet-policy.yaml"


class FleetPolicyV12Tests(unittest.TestCase):
    def test_verify_tier_loader_accepts_v1_2(self):
        policy, digest = verify.load_ratified_policy(POLICY_V12)
        self.assertEqual(policy["schema_version"], "1.2")
        self.assertEqual(policy["status"], "ratified")
        self.assertEqual(policy["supersedes"], "Q15907")
        self.assertEqual(len(digest), 64)
        self.assertEqual(len(policy["hard_invariants"]), 7)

    def test_review_gate_loader_accepts_v1_2(self):
        policy = gate.load_policy(POLICY_V12)
        self.assertEqual(policy["schema_version"], "1.2")
        self.assertEqual(policy["status"], "ratified")
        self.assertTrue(policy["governance_custody"]["ruler_thread_frozen"])
        self.assertEqual(
            policy["execution_routing"]["forbidden_models_primary_and_fallback"],
            ["gpt-6.2-astra", "gpt-6.2-sol"],
        )
        self.assertEqual(
            policy["private_builds"]["forbidden_primary_models"],
            ["gpt-6.2-astra", "gpt-6.2-sol"],
        )

    def test_wave_a_standing_grants_present(self):
        policy, _ = verify.load_ratified_policy(POLICY_V12)
        self.assertTrue(policy["review_reserves"]["dual_lab_neon_review_allowed"])
        self.assertEqual(policy["review_reserves"]["providers"]["google_neon"]["weekly_floor_points"], 10)
        self.assertTrue(policy["private_builds"]["t3_owner_persistent_diagnostics_allowed"])
        self.assertEqual(policy["execution_routing"]["bb_neon_max_concurrency_per_coordinator"], 6)
        self.assertEqual(policy["governance_custody"]["max_proven_no_call_retries"], 1)
        stopgap_ids = {item["id"] for item in policy["temporary_stopgaps"]}
        self.assertEqual(stopgap_ids, {"Q15886", "Q15896"})


if __name__ == "__main__":
    unittest.main()
