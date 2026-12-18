#!/usr/bin/env -S python3 -I
"""Validate ratified fleet-policy.yaml v1.3 against all three deterministic enforcers."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import clavain_review_gate as gate
import clavain_verify_tier as verify

POLICY_V13 = ROOT / "config/fleet-policy.yaml"
RUNNER_CLI = SCRIPTS_DIR / "clavain_run_review.py"


class FleetPolicyV13Tests(unittest.TestCase):
    def test_verify_tier_loader_accepts_v1_3(self):
        policy, digest = verify.load_ratified_policy(POLICY_V13)
        self.assertEqual(policy["schema_version"], "1.3")
        self.assertEqual(policy["status"], "ratified")
        self.assertEqual(policy["supersedes"], "policy-v1.2")
        self.assertEqual(digest, "1e11f9a43eb18f47e44fa70150bc016608518179a3be66272c9a4288619ef185")
        self.assertEqual(len(policy["hard_invariants"]), 7)

    def test_review_gate_loader_accepts_v1_3(self):
        policy = gate.load_policy(POLICY_V13)
        self.assertEqual(policy["schema_version"], "1.3")
        self.assertEqual(policy["status"], "ratified")
        custody = policy["governance_custody"]
        self.assertTrue(custody["ruler_thread_frozen"])
        self.assertFalse(custody["ruler_history_count_required"])
        self.assertTrue(custody["ruler_unarchive_forbidden"])
        self.assertEqual(custody["attempt_history_source"], "gate_receipts_and_beads")
        self.assertFalse(custody["prelaunch_no_call_hold_spends_admission"])
        self.assertFalse(custody["prelaunch_capacity_hold_spends_admission"])
        self.assertIn("explicit_guard_denial", custody["forbid_retry_on"])
        self.assertIn("uncertain_start", custody["forbid_retry_on"])

    def test_wave_a_standing_grants_present(self):
        policy, _ = verify.load_ratified_policy(POLICY_V13)
        forbidden = ["gpt-6.2-astra", "gpt-6.2-sol"]
        self.assertEqual(policy["execution_routing"]["forbidden_models_primary_and_fallback"], forbidden)
        self.assertEqual(policy["private_builds"]["forbidden_primary_models"], forbidden)
        self.assertTrue(policy["review_reserves"]["dual_lab_neon_review_allowed"])
        self.assertEqual(policy["review_reserves"]["providers"]["google_neon"]["weekly_floor_points"], 10)
        self.assertTrue(policy["private_builds"]["t3_owner_persistent_diagnostics_allowed"])
        self.assertEqual(policy["execution_routing"]["bb_neon_max_concurrency_per_coordinator"], 6)
        self.assertFalse(policy["governance_custody"]["prelaunch_capacity_hold_requires_reprompt"])
        stopgap_ids = {item["id"] for item in policy["temporary_stopgaps"]}
        self.assertEqual(stopgap_ids, {"Q15886", "Q15896"})

    def test_no_call_and_hold_management_fields(self):
        policy, _ = verify.load_ratified_policy(POLICY_V13)
        routing = policy["execution_routing"]
        self.assertEqual(routing["local_cpu_protection_scope"], "local_compute_only")
        self.assertFalse(routing["local_cpu_pressure_blocks_remote_only_inference"])
        self.assertEqual(routing["remote_only_inference_classification"], "trusted_launcher_no_tool_only")
        self.assertTrue(routing["preserve_local_cpu_protection_for_unknown_or_mixed"])
        holds = policy["hold_management"]
        self.assertEqual(holds["registry_owner"], "Alephcore")
        self.assertEqual(holds["task_tracker_owner"], "Beads")
        self.assertEqual(holds["hold_wire_schema"], "alephcore.hold.v1")
        self.assertEqual(holds["exception_wire_schema"], "alephcom.hold_exception.v1")
        self.assertFalse(holds["age_grants_permission"])
        self.assertTrue(holds["unknown_operation_fails_closed"])
        self.assertEqual(len(holds["allowed_operations"]), 11)
        self.assertIn("test", holds["allowed_operations"])
        self.assertIn("research", holds["allowed_operations"])

    def test_public_repo_hygiene(self):
        raw = POLICY_V13.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"thr[_][a-z0-9]+|/home/[^/\s]+/|t3-thread:", raw))

    def test_run_review_dry_run_accepts_v1_3(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True,
                    env={"PATH": "/usr/bin:/bin", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
                         "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"},
                ).strip()
            git("init", "-q")
            (repo / "README.md").write_text("hi\n", encoding="utf-8")
            git("add", "README.md")
            git("commit", "-qm", "init")
            base = git("rev-parse", "HEAD")
            (repo / "docs").mkdir()
            (repo / "docs/note.md").write_text("pure doc\n", encoding="utf-8")
            git("add", "docs/note.md")
            git("commit", "-qm", "doc")
            head = git("rev-parse", "HEAD")
            quota = root / "quota.json"
            quota.write_text(json.dumps({
                "governor_level": 0,
                "providers": {
                    "anthropic": {"observed_utc": "2026-12-18T05:54:00Z", "extra_usage": "rejected",
                                  "accounts": [{"remaining_points": 80, "plan_tier": "max", "extra_usage": "rejected"}] * 3,
                                  "inflight_count": 0},
                },
            }), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-IB", str(RUNNER_CLI), "run", "--json", "--dry-run",
                 "--repo-dir", str(repo), "--repo-id", "123", "--base", base, "--head", head,
                 "--work-key", "mk-v13-smoke", "--policy", str(POLICY_V13),
                 "--state-dir", str(root / "state"), "--producer-family", "openai",
                 "--quota-json", str(quota), "--ci-passed"],
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            out = json.loads(proc.stdout)
            self.assertEqual(out["tier"], "TIER_2")
            self.assertEqual(out["policy_sha256"], verify.load_ratified_policy(POLICY_V13)[1])


if __name__ == "__main__":
    unittest.main()
