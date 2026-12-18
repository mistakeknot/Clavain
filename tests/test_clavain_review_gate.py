"""Offline acceptance tests for the per-commit review gate."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import clavain_review_gate as gate


CLI = SCRIPTS / "clavain_review_gate.py"
POLICY = ROOT / "config/fleet-policy.yaml"
BASE, HEAD, TREE = "a" * 40, "b" * 40, "c" * 40
REPO = "123"
MODEL = "claude-opus-5-5"


def observed(seconds_ago=0):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()


def pool(*points, inflight=0):
    return dict(observed_utc=observed(), governor_level=0, inflight_count=inflight, accounts=[
        dict(remaining_points=n, plan_tier="max", extra_usage="rejected") for n in points
    ])


class ReserveTests(unittest.TestCase):
    def setUp(self):
        self.policy = gate.load_policy(POLICY)

    def check(self, snapshot, provider="claude"):
        return gate.check_reserves(self.policy, provider, snapshot)

    def test_ratification_and_digest(self):
        self.assertEqual(self.policy["policy_sha256"], hashlib.sha256(POLICY.read_bytes()).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy"
            with self.assertRaises((ValueError, OSError)):
                gate.load_policy(path)
            text = POLICY.read_text()
            for bad in (text.replace("ratified", "draft"), text.replace('"1.2"', '"1.0"'),
                        text + "\nstatus: ratified", text.replace("pool_floor_points: 30", ""),
                        text.replace("extra_credit_counted: false", "extra_credit_counted: true"),
                        "status: ratified\nschema_version: '1.1'", "bad: ["):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    gate.load_policy(path)

    def test_pool_29_vs_30_including_inflight_and_empty_account(self):
        with self.assertRaises(ValueError):
            self.check(pool(0, 29, 30, inflight=2))
        self.assertEqual(self.check(pool(0, 30, 30, inflight=2))["net_points"], 30)
        self.assertEqual(self.check(pool(100, 100, 100))["net_points"], 280)

    def test_pool_size_tier_and_overage(self):
        for key, value in (("plan_tier", "pro"), ("plan_tier", ""), ("extra_usage", "allowed"),
                           ("extra_credit_counted", True)):
            q = pool(80, 80, 80)
            q["accounts"][2][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(q)
        for q in (pool(80, 80), pool(80, 80, 80, 80), pool(101, 80, 80),
                  pool(-1, 80, 80), pool(True, 80, 80), pool(90, 90, 90, inflight=-1)):
            with self.assertRaises(ValueError):
                self.check(q)

    def test_governor_and_missing_fields(self):
        for level in (1, -1, False, "0", None):
            with self.assertRaises(ValueError):
                self.check(dict(pool(50, 50, 50), governor_level=level))
        for field in ("inflight_count", "governor_level", "accounts"):
            q = pool(60, 60, 60)
            del q[field]
            with self.assertRaises(ValueError):
                self.check(q)

    def test_codex_floor_and_unused_credit(self):
        for usage in ("allowed", "rejected"):
            q = dict(observed_utc=observed(), governor_level=0, remaining_points=10, extra_usage=usage)
            self.check(q, "codex")
            with self.assertRaises(ValueError):
                self.check(dict(q, remaining_points=9, extra_credit_points=100), "codex")
            for key, value in (("extra_credit_counted", True), ("extra_usage", "unknown"),
                               ("reviewer_model", "gpt-6.2-sol"), ("stale", True)):
                with self.assertRaises(ValueError):
                    self.check(dict(q, **{key: value}), "codex")

    def test_google_dual_windows_freshness_and_configured_floor(self):
        now = datetime.now(timezone.utc)
        q = dict(governor_level=0, weekly_remaining_points=10, five_hour_remaining_points=10,
                 observed_utc=now.isoformat())
        for provider in ("neon", "google"):
            self.check(q, provider)
            for key in ("weekly_remaining_points", "five_hour_remaining_points", "observed_utc"):
                with self.assertRaises(ValueError):
                    self.check({k: v for k, v in q.items() if k != key}, provider)
            for patch in (dict(weekly_remaining_points=9), dict(five_hour_remaining_points=9),
                          dict(stale=True), dict(observed_utc=(now - timedelta(days=1)).isoformat())):
                with self.assertRaises(ValueError):
                    self.check(dict(q, **patch), provider)
        self.policy["review_reserves"]["providers"]["google"] = {"floor_points": 11}
        with self.assertRaises(ValueError):
            self.check(q, "neon")

    def test_snapshot_from_different_provider(self):
        with self.assertRaises(ValueError):
            self.check(dict(pool(90, 90, 90), provider="codex"))

    def test_all_providers_require_fresh_utc(self):
        google = dict(governor_level=0, weekly_remaining_points=40, five_hour_remaining_points=50)
        codex = dict(governor_level=0, remaining_points=40, extra_usage="allowed")
        for provider, q in (("claude", pool(30, 30, 30)), ("codex", codex),
                            ("neon", google), ("google", google)):
            q.pop("observed_utc", None)
            self.check(dict(q, observed_utc=observed(290)), provider)
            for stamp in (None, observed(301), observed(-60), observed()[:-6],
                          "２０２６-12-18T00:00:00Z", observed().replace("T", " ")):
                snapshot = q if stamp is None else dict(q, observed_utc=stamp)
                with self.subTest(provider=provider, stamp=stamp), self.assertRaises(ValueError):
                    self.check(snapshot, provider)
        self.policy["review_reserves"]["max_quota_age_seconds"] = 20
        with self.assertRaises(ValueError):
            self.check(dict(codex, observed_utc=observed(21)), "codex")

    def test_ascii_version_and_utc(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy"
            path.write_text(POLICY.read_text().replace('"1.2"', '"１.１"'))
            with self.assertRaises(ValueError):
                gate.load_policy(path)
        with self.assertRaises(ValueError):
            gate.utc("2026-01-01T00:00:00.１Z")

    def test_forbidden_prefixes_from_both_policy_sections(self):
        self.policy["private_builds"]["forbidden_primary_models"].append("GPT-6.3-ASTRA")
        self.policy["execution_routing"] = {"forbidden_models_primary_and_fallback": ["Claude-Opus"]}
        for provider, model in (("codex", "gpt-6.3-astra2"), ("claude", "claude-opus-5-5"),
                                ("codex", "GpT-6.2-Nova"), ("codex", "gpt-6.2-astra.1")):
            with self.subTest(model=model), self.assertRaisesRegex(gate.Denied, "forbidden_model"):
                gate.model_check(provider, model, self.policy)

    def test_forbidden_model_version_aliases(self):
        for model in ("gpt-6-2-astra", "gpt-06.2-sol", "GPT-006_002", "gpt-6.02"):
            with self.subTest(model=model), self.assertRaisesRegex(gate.Denied, "forbidden_model"):
                gate.model_check("codex", model, self.policy)
        self.assertEqual(gate.model_check("codex", "gpt-6.3-astra", self.policy), "openai")


class GateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.state, self.tier, self.quota = root / "state", root / "tier", root / "quota"
        self.commit = self.state / "commits" / REPO / HEAD
        self.quota.write_text(json.dumps(pool(0, 20, 30)))
        self.classify()

    def classify(self, tier="TIER_1", **changes):
        docs = tier == "TIER_2"
        data = dict(schema_version="1.0", policy_version="1.2", tier=tier,
                    policy_sha256=hashlib.sha256(POLICY.read_bytes()).hexdigest(),
                    base_sha=BASE, head_sha=HEAD, human_enforcer_change=False,
                    prod_hashes_unchanged=docs, files_inspected=1, tier_2_eligible_files=int(docs),
                    tier_1_trigger_files=[] if docs else ["src.py"], reasons=["classified"])
        data.update(changes)
        self.tier.write_text(json.dumps(data))

    def args(self, command, **changes):
        opts = dict(state_dir=self.state, repo_id=REPO, head_sha=HEAD)
        if command in ("admit", "check-merge"):
            opts.update(policy=POLICY, base_sha=BASE, work_key="mk-9.1")
            if "repo_dir" not in changes:
                opts.update(tree_sha=TREE, tier_json=self.tier, allow_external_tier_json=True)
        if command == "admit":
            opts.update(producer_family="openai", reviewer_family="anthropic",
                        reviewer_model=MODEL, reviewer_provider="claude", quota_json=self.quota)
        elif command == "record-receipt":
            opts.update(observed_model=MODEL, observed_family="anthropic", verdict="PASS")
        opts.update(changes)
        args = [command]
        for key, value in opts.items():
            if value is not None and value is not False:
                args.append("--" + key.replace("_", "-"))
                if value is not True:
                    args.append(str(value))
        return args

    def hook_env(self, args, enable=True):
        env = os.environ.copy()
        env.pop("CLAVAIN_ALLOW_TEST_HOOKS", None)
        if enable and ("--allow-external-tier-json" in args or "--now-utc" in args):
            env["CLAVAIN_ALLOW_TEST_HOOKS"] = "1"
        return env

    def run_gate(self, command, denied=False, **changes):
        out = io.StringIO()
        args = self.args(command, **changes)
        with redirect_stdout(out), patch.dict(os.environ, self.hook_env(args), clear=True):
            code = gate.main(args)
        result = json.loads(out.getvalue())
        if not denied:
            self.assertEqual(code, 3 if result.get("decision") == "ALLOW_HUMAN_MERGE_ONLY" else 0, result)
        if denied:
            self.assertIn(code, (1, 2), result)
            self.assertEqual(result["decision"], "DENY")
        return result

    def cli(self, command, hooks=True, **changes):
        args = self.args(command, **changes)
        result = subprocess.run([sys.executable, "-I", CLI, *args], env=self.hook_env(args, hooks),
                                capture_output=True, timeout=5)
        self.assertEqual(result.stderr, b"")
        return result.returncode, json.loads(result.stdout)

    def consumed(self, **changes):
        aid = self.run_gate("admit", **changes)["admission_id"]
        self.run_gate("consume", admission_id=aid, head_sha=changes.get("head_sha", HEAD))
        return aid

    def review(self, verdict, **changes):
        aid = self.consumed(**changes)
        self.run_gate("record-receipt", admission_id=aid, verdict=verdict,
                      head_sha=changes.get("head_sha", HEAD))
        return aid

    def test_same_lab_unknown_and_disguised_models(self):
        for patch in (dict(producer_family="anthropic"), dict(producer_family="claude"),
                      dict(reviewer_family="google"), dict(producer_family="unknown"),
                      dict(reviewer_provider="codex"), dict(reviewer_model="gpt-6.3-astra"),
                      dict(reviewer_model="unknown")):
            self.run_gate("admit", denied=True, **patch)

    def test_forbidden_openai_models_despite_headroom(self):
        self.quota.write_text(json.dumps(dict(governor_level=0, remaining_points=100,
                                              extra_usage="allowed", observed_utc=observed())))
        for model in ("gpt-6.2", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.2-astra.1",
                      "gpt-6.2-astra2", "gpt-6.2-nova", "gpt-6.2-codex", "gpt-6.3-astra"):
            self.run_gate("admit", producer_family="anthropic", reviewer_family="openai",
                          reviewer_provider="codex", reviewer_model=model, denied="6.2" in model)

    def test_tier_binding_and_shape(self):
        for patch in (dict(base_sha=HEAD), dict(head_sha=BASE), dict(policy_sha256="0"*64),
                      dict(human_enforcer_change=0), dict(prod_hashes_unchanged=False),
                      dict(tier_1_trigger_files=["AGENTS.md"]), dict(files_inspected=0),
                      dict(human_enforcer_change=True), dict(policy_version="1.0")):
            self.classify("TIER_2", **patch)
            self.run_gate("admit", denied=True)
            self.run_gate("check-merge", ci_passed="true", denied=True)
        self.tier.write_text(self.tier.read_text()[:-1] + ', "human_enforcer_change": false}')
        self.run_gate("check-merge", ci_passed="true", denied=True)

    def test_expiry_at_exact_deadline(self):
        a = self.run_gate("admit", ttl_minutes=1)
        self.run_gate("consume", admission_id=a["admission_id"], now_utc=a["expires_utc"], denied=True)
        self.run_gate("admit", ttl_minutes=0, denied=True)

    def test_expired_issued_recovered_on_same_or_amended_head(self):
        for head in (HEAD, "d"*40):
            with self.subTest(head=head):
                self.state = self.state.parent / head
                self.classify()
                a = self.run_gate("admit", ttl_minutes=1)
                self.classify(head_sha=head)
                deadline = gate.utc(a["expires_utc"])
                with patch.object(gate, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = deadline
                    self.assertEqual(self.run_gate("admit", head_sha=head, denied=True)["reason"],
                                     "active_admission")
                    clock.now.return_value += timedelta(microseconds=1)
                    fresh = self.run_gate("admit", head_sha=head)
                old = self.state / "commits" / REPO / HEAD / "admissions" / (a["admission_id"] + ".json")
                saved = gate.read_json(old)
                gate.verify(saved, "state_sha256")
                self.assertEqual(saved["status"], "expired")
                self.assertEqual(saved["admission_sha256"], a["admission_sha256"])
                self.assertNotEqual(fresh["admission_id"], a["admission_id"])
                self.run_gate("consume", admission_id=a["admission_id"], denied=True)

    def test_expired_consumed_blocks_reissue_until_negative_closure(self):
        for verdict in ("UNKNOWN", "FAIL", "SAFETY_REFUSAL"):
            with self.subTest(verdict=verdict):
                self.state = self.state.parent / verdict
                self.classify()
                aid = self.consumed(ttl_minutes=1)
                with patch.object(gate, "datetime", wraps=datetime) as clock:
                    clock.now.return_value = datetime.now(timezone.utc) + timedelta(minutes=2)
                    for head in (HEAD, "d"*40):
                        self.classify(head_sha=head)
                        self.assertEqual(self.run_gate("admit", head_sha=head, denied=True)["reason"],
                                         "active_admission")
                    for positive in ("PASS", "PASS WITH NOTES"):
                        r = self.run_gate("record-receipt", admission_id=aid, verdict=positive, denied=True)
                        self.assertEqual(r["reason"], "admission_expired")
                    r = self.run_gate("record-receipt", admission_id=aid, verdict=verdict)
                self.assertIs(r["expired_before_receipt"], True)
                gate.verify(r, "receipt_sha256")
                commit = self.state / "commits" / REPO / HEAD
                self.assertEqual(gate.read_json(commit / "receipts" / (aid + ".json")), r)
                self.assertEqual(gate.read_json(commit / "admissions" / (aid + ".json"))["status"],
                                 "completed")
                self.run_gate("admit", head_sha="d"*40, denied=True)

    def test_ttl_bounds_and_default(self):
        for ttl in ("0", "-1", "1.5", "two", "１", "1_0", "121", "10000000"):
            with self.subTest(ttl=ttl):
                self.run_gate("admit", ttl_minutes=ttl, denied=True)
        for ttl in (None, 1, 120):
            a = self.run_gate("admit", ttl_minutes=ttl, repo_id=str(ttl or 60))
            self.assertEqual(gate.utc(a["expires_utc"]) - gate.utc(a["issued_utc"]),
                             timedelta(minutes=ttl or 60))

    def test_expired_receipt_rejected(self):
        aid = self.consumed()
        deadline = gate.utc(json.loads((self.commit / "admissions" / (aid + ".json")).read_bytes())["expires_utc"])

        class AtExpiry(datetime):
            @classmethod
            def now(cls, tz):
                return deadline

        with patch.object(gate, "datetime", AtExpiry):
            result = self.run_gate("record-receipt", admission_id=aid, denied=True)
            self.assertEqual(result["reason"], "admission_expired")
        self.assertFalse(list((self.commit / "receipts").iterdir()))

    def test_notes_bound_and_secret_rejection(self):
        aid = self.consumed()
        for notes in ("x"*1025, "prefix sk-" + "a"*16, "ghp_example", "Bearer example",
                      "AKIA" + "A"*16, "xoxb-test-value", "AIza" + "a"*20,
                      "PaSsWoRd =test", "authorization: Basic example",
                      "anthropic_auth_token=example", "evil\nline", "token\x1b"):
            with self.subTest(notes=notes[:10]):
                result = self.run_gate("record-receipt", admission_id=aid, notes=notes, denied=True)
                self.assertNotIn(notes, json.dumps(result))
        self.run_gate("record-receipt", admission_id=aid, notes="x"*1024)

    def test_notes_allow_harmless_sk_substrings(self):
        notes = "low-risk-fix task-runner task-" + "a"*16 + " sk-example"
        r = self.run_gate("record-receipt", admission_id=self.consumed(), notes=notes)
        self.assertEqual(r["notes"], notes)

    def test_unknown_wrong_commit_and_replay(self):
        aid = self.run_gate("admit")["admission_id"]
        for patch in (dict(repo_id="456"), dict(head_sha=BASE), dict(admission_id="../bad"),
                      dict(admission_id="c"*64)):
            self.run_gate("consume", denied=True, **dict({"admission_id": aid}, **patch))
        self.run_gate("record-receipt", admission_id=aid, denied=True)
        self.run_gate("consume", admission_id=aid)
        self.run_gate("consume", admission_id=aid, denied=True)
        self.run_gate("record-receipt", admission_id=aid)
        self.run_gate("record-receipt", admission_id=aid, denied=True)

    def test_admission_tamper(self):
        a = self.run_gate("admit")
        aid = a["admission_id"]
        path = self.commit / "admissions" / (aid + ".json")
        for patch in (dict(admission_sha256="0"*64), dict(producer_family="anthropic"),
                      dict(head_sha=BASE), dict(expires_utc="2099-01-01T00:00:00Z")):
            path.write_text(json.dumps(dict(a, **patch)))
            self.run_gate("consume", admission_id=aid, denied=True)

    def test_receipt_identity_and_evidence(self):
        aid = self.consumed()
        for patch in (dict(observed_family="openai"), dict(observed_family="google"),
                      dict(observed_model="gpt-6.3-astra"), dict(observed_model="claude-sonnet-5-5"),
                      dict(evidence_sha256="bad")):
            self.run_gate("record-receipt", admission_id=aid, denied=True, **patch)

    def test_refusal_blocks_existing_and_new_grants_and_otherwise_valid_pass(self):
        self.review("PASS")
        self.review("SAFETY_REFUSAL", work_key="mk-123.5")
        marker = self.commit / "safety_refusal.json"
        self.assertTrue(marker.is_file())
        for group, key in (("trees", TREE), ("work_keys", "mk-123.5")):
            self.assertEqual((self.state / group / REPO / key / marker.name).read_bytes(),
                             marker.read_bytes())
        self.assertEqual(self.run_gate("admit", denied=True)["reason"], "safety_refusal_active")
        self.assertEqual(self.run_gate("check-merge", ci_passed="true", denied=True)["reason"],
                         "safety_refusal_active")
        self.classify("TIER_2")
        self.run_gate("check-merge", ci_passed="true", denied=True)
        self.classify("TIER_2", head_sha="d"*40)
        for extra in ({}, dict(tree_sha="e"*40, work_key="mk-123.5")):
            self.run_gate("admit", head_sha="d"*40, denied=True, **extra)
            self.run_gate("check-merge", head_sha="d"*40, ci_passed="true", denied=True, **extra)
        self.run_gate("admit", head_sha="d"*40, tree_sha="e"*40, work_key="mk-124")
        marker.unlink()
        self.classify()
        self.run_gate("admit", denied=True)

    def test_cross_head_refusal_blocks_pending_consume_and_prior_pass(self):
        for index, key in enumerate(("mk-9.1", "PR-88")):
            with self.subTest(key=key):
                self.state = self.state.parent / f"case{index}"
                self.classify()
                self.review("PASS", work_key=key)
                pending = self.run_gate("admit", work_key=key)["admission_id"]
                self.classify(head_sha="d"*40)
                self.review("SAFETY_REFUSAL", head_sha="d"*40,
                            tree_sha="e"*40, work_key=key.swapcase())
                self.classify()
                for command, opts in (("consume", dict(admission_id=pending)),
                                      ("check-merge", dict(ci_passed="true"))):
                    result = self.run_gate(command, denied=True, **opts)
                    self.assertEqual(result["reason"], "safety_refusal_active")

    def test_ascii_ids_and_tree_binding(self):
        for repo in ("repo", "Repo", "１２３", "0123", "123\n", "12.3", "org/repo"):
            self.run_gate("admit", repo_id=repo, denied=True)
        for key in (None, "", "  ", ".", "..", "../x", "wk/1", "pr-２", "x\ny", "K", "x"*129):
            with self.subTest(key=key):
                self.assertEqual(self.cli("admit", work_key=key)[0], 2)
        for tree in (None, "a"*39, "z"*40, "０"*40):
            self.run_gate("admit", tree_sha=tree, denied=True)
        self.assertEqual(self.run_gate("admit", work_key=" PR-8\n")["work_key"], "pr-8")
        self.run_gate("check-merge", tree_sha="d"*40, ci_passed="true", denied=True)

    def test_work_key_canonical_refusal_on_new_revision(self):
        aid = self.review("SAFETY_REFUSAL", work_key=" MK-9.1 ")
        receipt = gate.read_json(self.commit / "receipts" / (aid + ".json"))
        self.assertEqual(receipt["work_key"], "mk-9.1")
        self.classify("TIER_2", head_sha="d"*40)
        opts = dict(head_sha="d"*40, tree_sha="e"*40, work_key="mK-9.1")
        for command in ("admit", "check-merge"):
            extra = {} if command == "admit" else dict(ci_passed="true")
            code, result = self.cli(command, **opts, **extra)
            self.assertEqual((code, result["reason"]), (1, "safety_refusal_active"))

    def test_interrupted_refusal_remains_binding(self):
        aid = self.consumed()
        save = gate.save

        def interrupt(path, data):
            if path.parent.name == "receipts":
                raise OSError("disk full")
            save(path, data)

        with patch.object(gate, "save", interrupt):
            self.run_gate("record-receipt", admission_id=aid, verdict="SAFETY_REFUSAL", denied=True)
        self.run_gate("admit", denied=True)
        self.run_gate("check-merge", ci_passed="true", denied=True)
        self.run_gate("record-receipt", admission_id=aid, verdict="PASS", denied=True)
        self.run_gate("record-receipt", admission_id=aid, verdict="SAFETY_REFUSAL")

    def test_interrupted_marker_write_blocks_only_related_candidates(self):
        aid = self.consumed(work_key="PR-10")
        save = gate.save

        def interrupt(path, data):
            if self.state / "trees" in path.parents:
                raise OSError("disk full")
            save(path, data)

        with patch.object(gate, "save", interrupt):
            self.run_gate("record-receipt", admission_id=aid, verdict="SAFETY_REFUSAL", denied=True)
        new_head = "d"*40
        self.classify("TIER_2", head_sha=new_head)
        self.run_gate("check-merge", head_sha=new_head, ci_passed="true", denied=True)
        self.run_gate("admit", head_sha=new_head, tree_sha="e"*40, work_key="PR-10", denied=True)
        self.run_gate("check-merge", head_sha=new_head, tree_sha="e"*40, ci_passed="true")
        self.run_gate("record-receipt", admission_id=aid, verdict="SAFETY_REFUSAL")
        self.assertTrue((self.state / "work_keys" / REPO / "pr-10" / "safety_refusal.json").is_file())

    def test_record_and_consume_cannot_replace_bound_identifiers(self):
        aid = self.run_gate("admit", work_key="PR-7")["admission_id"]
        for command in ("consume", "record-receipt"):
            for mismatch in (dict(tree_sha="d"*40), dict(work_key="PR-8")):
                self.run_gate(command, admission_id=aid, denied=True, **mismatch)
            self.run_gate(command, admission_id=aid, tree_sha=TREE, work_key="PR-7")
        self.run_gate("check-merge", ci_passed="true", tree_sha="d"*40, denied=True)
        self.run_gate("check-merge", ci_passed="true")

    def test_interrupted_pass_cannot_be_used(self):
        aid = self.consumed()
        with patch.object(gate, "transition", side_effect=OSError("write failed")):
            self.run_gate("record-receipt", admission_id=aid, denied=True)
        self.run_gate("check-merge", ci_passed="true", denied=True)
        self.run_gate("record-receipt", admission_id=aid, denied=True)

    def test_interrupted_negative_denies_amend_and_preserves_retry(self):
        aid = self.consumed()
        save = gate.save

        def interrupt(path, data):
            if path.parent.name == "receipts":
                raise OSError("disk full")
            save(path, data)

        with patch.object(gate, "save", interrupt):
            self.run_gate("record-receipt", admission_id=aid, verdict="UNKNOWN", denied=True)
        self.classify("TIER_2", head_sha="d"*40)
        self.run_gate("check-merge", head_sha="d"*40, ci_passed="true", denied=True)
        self.run_gate("record-receipt", admission_id=aid, verdict="PASS", denied=True)
        self.run_gate("record-receipt", admission_id=aid, verdict="FAIL", denied=True)
        marker = gate.read_json(self.state / "trees" / REPO / TREE / "negative.json")
        self.assertEqual(self.run_gate("record-receipt", admission_id=aid, verdict="UNKNOWN"), marker)

    def test_symlink_state_and_repo_id_isolation(self):
        self.run_gate("admit", repo_id="../repo", denied=True)
        self.run_gate("admit", repo_id="456")
        self.run_gate("admit", repo_id="789")
        self.assertEqual(len(list((self.state / "commits").iterdir())), 2)
        (self.state / "commits" / REPO).symlink_to("456")
        self.run_gate("admit", denied=True)
        self.classify("TIER_2")
        self.run_gate("check-merge", ci_passed="true", denied=True)

    def test_concurrent_consume_and_receipt_only_one_winner(self):
        aid = self.run_gate("admit")["admission_id"]
        with ThreadPoolExecutor(2) as workers:
            for command in ("consume", "record-receipt"):
                results = list(workers.map(lambda _: self.cli(command, admission_id=aid), range(2)))
                self.assertEqual(sorted(code for code, _ in results), [0, 1])

    def test_unrelated_commits_do_not_wait_for_lock(self):
        self.run_gate("admit")
        with (self.commit / ".lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.cli("admit", repo_id="456")[0], 0)
            self.classify(head_sha="c"*40)
            self.assertEqual(self.cli("admit", head_sha="c"*40, tree_sha="d"*40)[0], 0)

    def test_tier_two_read_only_and_ci_required(self):
        self.classify("TIER_2")
        self.run_gate("check-merge", denied=True)
        self.assertEqual(self.run_gate("check-merge", ci_passed="true")["decision"], "ALLOW")
        self.assertFalse(self.state.exists())
        self.assertEqual(self.run_gate("admit")["status"], "issued")

    def test_nonpassing_verdict_never_grants_merge(self):
        self.run_gate("check-merge", ci_passed="true", denied=True)
        for verdict in ("FAIL", "UNKNOWN"):
            self.state = self.state.parent / verdict
            self.classify()
            self.review(verdict)
            self.run_gate("admit", denied=True)
            self.run_gate("check-merge", ci_passed="true", denied=True)
            self.classify("TIER_2", base_sha="e"*40)
            self.run_gate("check-merge", ci_passed="true", base_sha="e"*40, denied=True)
            self.classify(head_sha="d"*40)
            self.run_gate("admit", head_sha="d"*40, tree_sha="e"*40)

    def test_later_pass_cannot_override_negative_receipt(self):
        for verdict in ("FAIL", "UNKNOWN", "SAFETY_REFUSAL"):
            with self.subTest(verdict=verdict):
                self.state = self.state.parent / verdict
                commit = self.state / "commits" / REPO / HEAD
                # Recreate a historical pair of valid receipts from before the retry ban.
                aid = self.review(verdict)
                archive = self.state.parent / ("old-" + verdict)
                self.state.rename(archive)
                self.review("PASS")
                for folder in ("admissions", "receipts"):
                    rel = Path("commits") / REPO / HEAD / folder / (aid + ".json")
                    (archive / rel).rename(commit / folder / rel.name)
                self.run_gate("check-merge", ci_passed="true", denied=True)

    def test_concurrent_admit_and_consumed_block_reissue(self):
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lambda _: self.cli("admit"), range(2)))
        self.assertEqual(sorted(code for code, _ in results), [0, 1])
        aid = next(data["admission_id"] for code, data in results if code == 0)
        self.run_gate("admit", denied=True)
        self.run_gate("consume", admission_id=aid)
        self.run_gate("admit", denied=True)

    def test_concurrent_same_tree_heads_only_one_winner(self):
        other = "d"*40
        second = self.tier.with_name("second")
        second.write_text(json.dumps(dict(gate.read_json(self.tier), head_sha=other)))
        candidates = [dict(head_sha=HEAD), dict(head_sha=other, tier_json=second, work_key="mk-2")]
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lambda opts: self.cli("admit", **opts), candidates))
        self.assertEqual(sorted(code for code, _ in results), [0, 1])
        loser = next(i for i, (code, _) in enumerate(results) if code == 1)
        self.assertEqual(results[loser][1]["reason"], "active_admission")
        winner = results[1-loser][1]
        self.run_gate("consume", admission_id=winner["admission_id"], head_sha=winner["head_sha"])
        self.assertEqual(self.cli("admit", **candidates[loser])[0], 1)

    def test_same_tree_negative_blocks_amend_and_tier_two(self):
        for verdict in ("FAIL", "UNKNOWN", "SAFETY_REFUSAL"):
            with self.subTest(verdict=verdict):
                self.state = self.state.parent / verdict
                self.classify()
                self.review(verdict)
                self.classify("TIER_2", head_sha="d"*40)
                for command in ("admit", "check-merge"):
                    extra = {} if command == "admit" else dict(ci_passed="true")
                    code, result = self.cli(command, head_sha="d"*40, work_key="other", **extra)
                    reason = "safety_refusal_active" if verdict == "SAFETY_REFUSAL" else "unchanged_candidate"
                    self.assertEqual((code, result.get("reason")), (1, reason))

    def test_enforcer_requires_review_ci_and_human_merge(self):
        self.classify(human_enforcer_change=True)
        self.run_gate("check-merge", ci_passed="true", denied=True)
        self.review("PASS WITH NOTES")
        self.run_gate("check-merge", denied=True)
        self.assertEqual(self.run_gate("check-merge", ci_passed="true")["decision"],
                         "ALLOW_HUMAN_MERGE_ONLY")
        self.assertEqual(self.cli("check-merge", ci_passed="true")[0], 3)

    def test_reclassified_enforcer_cannot_use_earlier_receipt(self):
        self.classify(human_enforcer_change=True)
        self.review("PASS")
        for tier in ("TIER_1", "TIER_2"):
            self.classify(tier)
            self.run_gate("check-merge", ci_passed="true", denied=True)

    def test_receipt_tamper_base_and_policy_drift(self):
        aid = self.review("PASS")
        self.classify(base_sha="c"*40)
        self.run_gate("check-merge", ci_passed="true", base_sha="c"*40, denied=True)
        other = self.state.parent / "policy"
        other.write_bytes(POLICY.read_bytes() + b"\n")
        self.classify(policy_sha256=hashlib.sha256(other.read_bytes()).hexdigest())
        self.run_gate("check-merge", ci_passed="true", policy=other, denied=True)
        self.classify()
        path = self.commit / "receipts" / (aid + ".json")
        receipt = json.loads(path.read_bytes())
        path.write_text(json.dumps(dict(receipt, observed_family="openai")))
        self.run_gate("check-merge", ci_passed="true", denied=True)

    def test_cli_round_trip(self):
        code, issued = self.cli("admit")
        self.assertEqual(code, 0)
        aid = issued["admission_id"]
        self.assertEqual(self.cli("consume", admission_id=aid)[1]["status"], "consumed")
        code, receipt = self.cli("record-receipt", admission_id=aid, evidence_sha256="a"*64,
                                 notes="verified")
        self.assertEqual((code, receipt["verdict"]), (0, "PASS"))
        self.assertEqual(self.cli("check-merge", ci_passed="true")[1]["decision"], "ALLOW")
        self.assertEqual(self.cli("check-merge", ci_passed="yes")[0], 2)

    def test_cli_test_hooks_require_explicit_environment(self):
        self.classify("TIER_2")
        self.assertEqual(self.cli("check-merge", hooks=False, ci_passed="true")[0], 2)
        self.assertFalse(self.state.exists())
        a = self.run_gate("admit")
        opts = dict(admission_id=a["admission_id"], now_utc=a["issued_utc"])
        self.assertEqual(self.cli("consume", hooks=False, **opts)[0], 2)
        self.assertEqual(self.cli("consume", **opts)[0], 0)

    def test_invalid_inputs_and_classifier_error_exit_two(self):
        for opts in (dict(head_sha="bad"), dict(base_sha=HEAD), dict(repo_id="01"),
                     dict(reviewer_family="unknown"), dict(reviewer_model=""),
                     dict(tree_sha="bad"), dict(ttl_minutes=121), dict(quota_json=None)):
            with self.subTest(opts=opts):
                self.assertEqual(self.cli("admit", **opts)[0], 2)
        self.assertEqual(self.cli("consume", admission_id="../invalid")[0], 2)
        for opts in (dict(notes="bad\ninput"), dict(evidence_sha256="bad"), dict(observed_model="")):
            with self.subTest(opts=opts):
                self.assertEqual(self.cli("record-receipt", admission_id="a"*64, **opts)[0], 2)
        for command in ("admit", "check-merge"):
            self.classify(reasons=["error: missing object"])
            code, result = self.cli(command)
            self.assertEqual((code, result["reason"]), (2, "classifier_error"))
            self.classify(files_inspected="one")
            self.assertEqual(self.cli(command)[0], 2)
            self.tier.write_text("[]")
            self.assertEqual(self.cli(command)[0], 2)

    def test_external_tier_requires_opt_in_and_no_errors(self):
        for command in ("admit", "check-merge"):
            opts = {} if command == "admit" else dict(ci_passed="true")
            self.classify("TIER_2")
            self.run_gate(command, allow_external_tier_json=False, denied=True, **opts)
            self.run_gate(command, tier_json=None, denied=True, **opts)
            for tier in ("TIER_1", "TIER_2"):
                self.classify(tier, reasons=["classified", "error: missing object"])
                result = self.run_gate(command, denied=True, **opts)
                self.assertEqual(result["reason"], "classifier_error")

    def test_repo_dir_recomputes_tier_tree_and_blocks_amend(self):
        repo = self.state.parent / "repo"
        repo.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
                cwd=repo, env=env, text=True).strip()

        git("init", "-q")
        git("commit", "-qm", "base", "--allow-empty")
        base = git("rev-parse", "HEAD")
        (repo / "src.py").write_text("print(1)\n")
        git("add", "src.py")
        git("commit", "-qm", "code")
        head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
        self.classify("TIER_2", base_sha=base, head_sha=head)
        opts = dict(repo_dir=repo, base_sha=base, head_sha=head, tier_json=self.tier,
                    allow_external_tier_json=True)
        self.assertEqual(self.cli("check-merge", ci_passed="true", **opts)[0], 1)
        self.run_gate("admit", tree_sha="a"*40, denied=True, **opts)
        code, a = self.cli("admit", **opts)
        self.assertEqual(code, 0, a)
        self.assertEqual((a["tier"], a["tree_sha"]), ("TIER_1", tree))
        ref = dict(head_sha=head, admission_id=a["admission_id"])
        self.run_gate("consume", **ref)
        self.run_gate("record-receipt", verdict="SAFETY_REFUSAL", **ref)
        git("commit", "-q", "--amend", "-m", "same tree")
        amended = git("rev-parse", "HEAD")
        self.assertNotEqual(head, amended)
        self.assertEqual(git("rev-parse", "HEAD^{tree}"), tree)
        refusal_state = self.state
        for verdict in ("SAFETY_REFUSAL", "FAIL", "UNKNOWN"):
            with self.subTest(verdict=verdict):
                if verdict != "SAFETY_REFUSAL":
                    self.state = self.state.parent / verdict
                    self.review(verdict, repo_dir=repo, base_sha=base, head_sha=head)
                for command in ("admit", "check-merge"):
                    extra = {} if command == "admit" else dict(ci_passed="true")
                    result = self.run_gate(command, denied=True, head_sha=amended, base_sha=base,
                                           repo_dir=repo, **extra)
                    reason = "safety_refusal_active" if verdict == "SAFETY_REFUSAL" else "unchanged_candidate"
                    self.assertEqual(result["reason"], reason)
        self.state = refusal_state
        (repo / "README.md").write_text("Docs\n")
        git("add", "README.md")
        git("commit", "-qm", "docs")
        docs_head = git("rev-parse", "HEAD")
        # Same work_key under active SAFETY_REFUSAL blocks even TIER_2 docs;
        # a distinct unrelated work_key passes TIER_2, and omitting --work-key exits 2.
        self.assertEqual(self.cli("check-merge", ci_passed="true", repo_dir=repo,
                                  base_sha=amended, head_sha=docs_head, work_key="mk-9.1")[0], 1)
        self.assertEqual(self.cli("check-merge", ci_passed="true", repo_dir=repo,
                                  base_sha=amended, head_sha=docs_head, work_key=None)[0], 2)
        self.assertEqual(self.cli("check-merge", ci_passed="true", repo_dir=repo,
                                  base_sha=amended, head_sha=docs_head, work_key="mk-9.2")[0], 0)

    def test_tier_two_work_key_safety_refusal_cannot_be_bypassed(self):
        # Reproduces Opus R3 P2: SAFETY_REFUSAL on a TIER_2 change under mk-9.1
        # stays blocked on a new 1-char edit commit and cannot omit --work-key.
        self.classify("TIER_2")
        self.review("SAFETY_REFUSAL", work_key="mk-9.1")
        new_head, new_tree = "f" * 40, "e" * 40
        self.classify("TIER_2", head_sha=new_head)
        self.assertEqual(self.cli("check-merge", ci_passed="true", head_sha=new_head,
                                  tree_sha=new_tree, work_key=None)[0], 2)
        denied = self.run_gate("check-merge", ci_passed="true", head_sha=new_head,
                               tree_sha=new_tree, work_key="MK-9.1", denied=True)
        self.assertEqual(denied["reason"], "safety_refusal_active")

    def test_isolated_shebang(self):
        self.assertEqual(CLI.read_text().splitlines()[0], "#!/usr/bin/env -S python3 -I")
        subprocess.run([CLI, "--help"], capture_output=True, check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
