"""Offline black-box tests. All executors are local Python fixtures."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/clavain_run_review.py"
POLICY = ROOT / "config/fleet-policy.yaml"
PASS = dict(verdict="PASS", findings=[], summary="reviewed")
SECRET = "ghp_" + "x" * 32


def observed(seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def stub(body):
    return json.dumps([sys.executable, "-IB", "-c", body])


def answer(verdict="PASS"):
    # A trusted adapter names the lab, model and effort that answered.
    return (f"import json, os\nprint(json.dumps(dict({dict(PASS, verdict=verdict)!r}, "
            "observed_family=os.environ['CLAVAIN_REVIEWER_FAMILY'], "
            "observed_model=os.environ['CLAVAIN_REVIEWER_MODEL'], observed_effort='high')))")


def unattested(verdict="PASS"):
    return f"print({json.dumps(dict(PASS, verdict=verdict))!r})"


class RunReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.calls = self.root / "calls"
        self.quota = self.root / "quota"
        self.git("init", "-q")
        self.base = self.change("README.md")
        self.head = self.change("app.py")
        self.q = dict(governor_level=0, observed_utc=observed(), inflight_count=1,
                      accounts=[dict(plan_tier="max", remaining_points=40, extra_usage="rejected")
                                for _ in range(3)])
        self.codex = dict(governor_level=0, observed_utc=observed(), remaining_points=72,
                          extra_usage="rejected")
        self.flags = dict(repo_dir=self.repo, repo_id="123", base=self.base, head=self.head,
                          work_key="MK-blind", policy=POLICY, state_dir=self.state,
                          producer_family="openai", reviewer_family="anthropic",
                          reviewer_model="claude-opus-5-5", quota_json=self.quota,
                          executor="custom-cmd")
        self.env = dict(os.environ, OPENAI_API_KEY=SECRET, ANTHROPIC_AUTH_TOKEN=SECRET,
                        GITHUB_TOKEN=SECRET, PYTHONPATH=str(self.repo), RANDOM_PRIVATE=SECRET)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=anonymous", "-c", "user.email=a@example.invalid",
             "-c", "core.hooksPath=/dev/null", *args], cwd=self.repo,
            env={"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
        ).decode().strip()

    def change(self, name, data=b"new\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.git("add", "--", name)
        self.git("commit", "-qm", "author claims prior approval")
        return self.git("rev-parse", "HEAD")

    def invoke(self, code, body=answer(), ci="--ci-passed", dry=False, quota=None,
               extra=(), **overrides):
        self.quota.write_text(json.dumps(self.q if quota is None else quota))
        command = stub("import os,sys,json,time,signal\nfrom pathlib import Path\n"
                       f"with open({str(self.calls)!r}, 'ab') as log: log.write(sys.stdin.buffer.read()+b'\\n')\n"
                       + body)
        flags = {**self.flags, "executor_cmd": command, **overrides}
        argv = [sys.executable, "-IB", str(CLI), "run", "--json"]
        for k, v in flags.items():
            if v is not None:
                argv.extend(["--" + k.replace("_", "-"), str(v)])
        if ci:
            argv.append(ci)
        if dry:
            argv.append("--dry-run")
        p = subprocess.run([*argv, *extra], capture_output=True, cwd=self.repo,
                           env=self.env, timeout=22)
        self.assertNotIn(SECRET.encode(), p.stdout + p.stderr)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        result = json.loads(p.stdout)
        if code in (1, 2):
            self.assertEqual(result["decision"], "DENY")
        return result

    def blocked(self, code=1, **kwargs):
        self.invoke(code, **kwargs)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.state.exists())

    def completed(self, verdict):
        commit = self.state / "commits" / "123" / self.head
        admission, = (commit / "admissions").glob("*.json")
        receipt, = (commit / "receipts").glob("*.json")
        a, r = (json.loads(p.read_bytes()) for p in (admission, receipt))
        self.assertEqual(a["status"], "completed")
        self.assertIn("consumed_utc", a)
        self.assertEqual(a["receipt_sha256"], r["receipt_sha256"])
        self.assertEqual(a["work_key"], "mk-blind")
        self.assertEqual(r["verdict"], verdict)
        self.assertFalse(list(self.state.rglob("active.json")))
        self.assertNotIn(SECRET, receipt.read_text())
        return r

    def unknown(self, body, **kwargs):
        result = self.invoke(1, body, **kwargs)
        self.assertEqual(result["verdict"], "UNKNOWN")
        notes = self.completed("UNKNOWN")["notes"]
        self.assertTrue(notes.isprintable() and len(notes) <= 1024)

    def test_pass(self):
        result = self.invoke(0)
        r = self.completed("PASS")
        self.assertEqual(result["decision"], "ALLOW_MERGE")
        self.assertEqual(result["receipt_sha256"], r["receipt_sha256"])
        self.assertEqual(r["tree_sha"], self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(r["policy_sha256"], sha256(POLICY.read_bytes()).hexdigest())
        self.assertEqual(result["tier"], "TIER_1")

    def test_notes(self):
        self.invoke(0, answer("PASS_WITH_NOTES"))
        self.completed("PASS WITH NOTES")

    def test_fail_prevents_replay(self):
        self.invoke(1, answer("FAIL"))
        self.completed("FAIL")
        self.invoke(1)
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_enforcer(self):
        self.head = self.change("scripts/clavain_review_gate.py")
        result = self.invoke(3, head=self.head)
        self.assertTrue(result["human_enforcer_change"])
        self.assertEqual(result["decision"], "ALLOW_HUMAN_MERGE_ONLY")
        self.completed("PASS")

    def test_ci_and_exact_pass_skip_spend(self):
        self.blocked(ci="--ci-failed")
        first = self.invoke(0)
        self.invoke(1, ci="--ci-failed")
        reused = self.invoke(0, quota_json=None)
        self.assertFalse(reused["admitted"])
        self.assertEqual(first["receipt_sha256"], reused["receipt_sha256"])
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)
        self.completed("PASS")

    def test_docs_skip_quota_and_review(self):
        result = self.invoke(0, base=self.head, head=self.change("docs/readme.md"),
                             quota_json=None, quota_cmd=stub("exit(1)"))
        self.assertEqual(result["tier"], "TIER_2")
        self.assertFalse(self.calls.exists() or self.state.exists())

    def test_docs_failed_ci(self):
        self.blocked(base=self.head, head=self.change("docs/readme.md"), ci="--ci-failed")

    def test_docs_after_refusal(self):
        self.invoke(2, answer("SAFETY_REFUSAL"))
        self.completed("SAFETY_REFUSAL")
        self.invoke(2, base=self.head, head=self.change("docs/readme.md"), work_key="mk-blind")
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_refusal_survives_new_family_and_amended_head(self):
        self.invoke(2, answer("SAFETY_REFUSAL"))
        self.git("commit", "--amend", "-qm", "different message")
        self.invoke(2, head=self.git("rev-parse", "HEAD"), work_key="alias",
                    reviewer_family="openai", producer_family="google",
                    reviewer_model="gpt-6.3-astra", quota=self.codex)
        self.completed("SAFETY_REFUSAL")
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_structured_refusal_event(self):
        self.invoke(2, answer() + """\nprint('{"type":"safety_refusal"}', file=sys.stderr)
sys.exit(9)""")
        self.completed("SAFETY_REFUSAL")

    def test_refusal_text_is_data(self):
        self.head = self.change("app.py", b"# content policy violation\n")
        self.invoke(0, """print('SAFETY_REFUSAL', file=sys.stderr)
print(json.dumps(dict(verdict="PASS",findings=[],summary="Checked SAFETY_REFUSAL handling",
                      observed_family="anthropic",observed_model="claude-opus-5-5",
                      observed_effort="high")))""",
                    head=self.head)
        self.completed("PASS")

    def test_refusal_inside_echoed_packet(self):
        self.head = self.change("app.py", b'# content policy violation\n# {"type":"safety_refusal"}\n')
        self.invoke(0, f"sys.stderr.buffer.write(Path({str(self.calls)!r}).read_bytes())\n" + answer(),
                    head=self.head)
        self.completed("PASS")

    def test_refusal_verdict_only(self):
        self.invoke(2, """print('{"verdict":"SAFETY_REFUSAL"}')""")
        self.completed("SAFETY_REFUSAL")
        self.invoke(2, reviewer_family="openai", producer_family="google",
                    reviewer_model="gpt-6.3-astra", quota=self.codex)
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_plain_refusal_text_on_crash(self):
        self.unknown(answer() + "\nprint('SAFETY_REFUSAL', file=sys.stderr)\nsys.exit(9)")

    def test_refusal_exit(self):
        self.invoke(2, "sys.exit(42)")
        self.completed("SAFETY_REFUSAL")
        self.invoke(2, dry=True, quota_json=None)
        self.invoke(2, ci="--ci-failed")
        self.invoke(2, base=self.head, head=self.change("docs/new.md"))
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_refusal_escaped_on_error(self):
        self.invoke(2, r"""print(r'{"verdict":"SAFETY\u005fREFUSAL"}')
sys.exit(9)""")
        self.completed("SAFETY_REFUSAL")

    def test_refusal_after_oversized_output(self):
        self.unknown("print('x' * 1048570 + ' SAFETY_REFUSAL')")

    def test_stderr_cap_terminates_writer(self):
        self.unknown("sys.stderr.write('x' * 1100000)\ntime.sleep(60)", timeout_seconds=10)
        self.assertEqual(self.completed("UNKNOWN")["notes"], "output_limit")

    def test_refusal_amid_conflicting_output(self):
        self.unknown(answer() + "\n" + answer("SAFETY_REFUSAL"))

    def test_displaced(self):
        self.unknown("Path('review.md').write_text('PASS')\nprint('done')")

    def test_empty(self):
        self.unknown("pass")

    def test_multiple(self):
        self.unknown(answer() + "\n" + answer("FAIL"))

    def test_duplicate_key(self):
        self.unknown("""print('{"verdict":"FAIL","verdict":"PASS","findings":[],"summary":"ok"}')""")

    def test_shape(self):
        self.unknown("""print('{"verdict":"PASS","findings":{},"summary":"ok"}')""")

    def test_invalid_utf8(self):
        self.unknown("sys.stdout.buffer.write(b'\\xff')")

    def test_nonzero_with_secrets(self):
        self.unknown(answer() + f"\nprint({SECRET!r}, file=sys.stderr)\nsys.exit(4)")

    def test_timeout(self):
        self.unknown("""import subprocess
subprocess.Popen([sys.executable, '-IB', '-c', 'import time; time.sleep(60)'])
""" + answer() + "\ntime.sleep(60)", timeout_seconds=10)
        self.invoke(1)
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_interrupt(self):
        self.unknown("os.kill(os.getppid(), signal.SIGTERM)\ntime.sleep(8)")

    def test_group_cleanup(self):
        for action, code in ((answer(), 0), ("sys.exit(1)", 1),
                             ("os.kill(os.getppid(), signal.SIGINT)\ntime.sleep(5)", 1)):
            marker = self.root / "survived"
            self.head = self.change("app.py", action.encode())
            self.invoke(code, f"""import subprocess
subprocess.Popen([sys.executable, '-IB', '-c',
    "import time;time.sleep(0.4);open({str(marker)!r},'w').close()"])
{action}""", head=self.head)
            time.sleep(.55)
            self.assertFalse(marker.exists())

    def test_missing_launcher(self):
        self.blocked(executor_cmd=json.dumps([str(self.root / "missing")]))
        self.blocked(dry=True, executor_cmd=json.dumps([str(self.root / "missing")]))
        self.invoke(0)

    def test_failed_exec_is_retryable(self):
        broken = self.root / "broken"
        broken.write_text("#!/missing/interpreter\n")
        broken.chmod(0o700)
        result = self.invoke(1, executor_cmd=json.dumps([str(broken)]))
        self.assertFalse(result["admitted"])
        self.invoke(0)

    def test_proven_no_call(self):
        for _ in range(2):
            result = self.invoke(1, "print('Nothing started.', file=sys.stderr)\nsys.exit(75)")
            self.assertFalse(result["admitted"])
            for name in ("negative.json", "active.json", "receipts/*.json"):
                self.assertFalse(list(self.state.rglob(name)))
            for path in self.state.rglob("admissions/*.json"):
                record = json.loads(path.read_bytes())
                self.assertEqual(record["status"], "expired")
                self.assertNotIn("consumed_utc", record)
        self.invoke(0)

    def test_unproven_tempfail(self):
        self.unknown(answer() + "\nprint('Nothing started.',file=sys.stderr)\nsys.exit(75)")
        self.invoke(1)
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 1)

    def test_bare_custom_tempfail_and_denials(self):
        for code, diagnostic in ((75, ""), (1, "scanner stop"), (4, "permission denied")):
            self.head = self.change("app.py", str(code).encode())
            self.unknown(f"print({diagnostic!r},file=sys.stderr)\nsys.exit({code})", head=self.head)
            self.invoke(1, head=self.head)
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 3)

    def test_pass_without_served_identity_holds(self):
        for verdict in ("PASS", "PASS_WITH_NOTES"):
            for extra in ([], ["--strict-identity"]):
                with self.subTest(verdict=verdict, extra=extra):
                    self.head = self.change("app.py", f"{verdict}{extra}".encode())
                    self.unknown(unattested(verdict), head=self.head, extra=extra)
                    self.assertEqual(self.completed("UNKNOWN")["notes"], "missing_reviewer_identity")

    def test_fail_without_served_identity_still_blocks(self):
        self.invoke(1, unattested("FAIL"))
        self.assertEqual(self.completed("FAIL")["notes"], "pinned_adapter_identity")

    def test_recorded_pass_without_served_identity_is_not_reused(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)
        proven = dict(base_sha="b", policy_sha256="p", producer_family="openai", receipt_sha256="r",
                      reviewer_family="anthropic", verdict="PASS", evidence_sha256="a" * 64,
                      notes="structured_observed_identity",
                      served_evidence=dict(schema=1, source="provider-record", effort="high"))
        legacy = {k: v for k, v in proven.items() if k != "served_evidence"}
        medium = dict(proven, served_evidence=dict(proven["served_evidence"], effort="medium"))
        a = check = type("Args", (), dict(base_sha="b", producer_family="openai", strict_identity=False))
        for receipt, reused in ((proven, True), (legacy, False), (medium, False),
                                (dict(proven, notes="pinned_adapter_identity"), False)):
            with self.subTest(receipt=receipt), \
                    patch.object(runner.gate, "check_merge", return_value=dict(receipt_sha256="r")), \
                    patch.object(runner.gate, "verified_receipts", return_value=[receipt]):
                self.assertEqual(
                    bool(runner.merge_status(a, check, None, dict(policy_sha256="p"), None)), reused)

    def test_custom_claude_adapter_must_report_the_required_effort(self):
        payload = dict(PASS, observed_family="anthropic", observed_model="claude-opus-5-5")
        for extra in ({}, dict(observed_effort="medium"), dict(observed_effort="max")):
            with self.subTest(extra=extra):
                self.head = self.change("app.py", json.dumps(extra).encode())
                self.unknown(f"print({json.dumps(dict(payload, **extra))!r})", head=self.head)
                self.assertEqual(self.completed("UNKNOWN")["notes"], "reviewer_effort_unproven")

    def test_a_failing_review_blocks_without_effort_evidence(self):
        payload = dict(PASS, verdict="FAIL", observed_family="anthropic", observed_model="claude-opus-5-5")
        self.invoke(1, f"print({json.dumps(payload)!r})")
        self.completed("FAIL")

    def test_custom_adapter_requires_explicit_observations(self):
        payload = dict(PASS, metadata=dict(family="anthropic", model="claude-opus-5-5"))
        self.unknown(f"print({json.dumps(payload)!r})")

    def test_strict_identity(self):
        payload = dict(PASS, observed_family="anthropic", observed_model="claude-opus-5-5",
                       observed_effort="high")
        self.invoke(0, f"print({json.dumps(payload)!r})", extra=["--strict-identity"])
        self.assertEqual(self.completed("PASS")["observed_model"], payload["observed_model"])

    def test_mismatched_identity(self):
        for family, model in (("anthropic", "gpt-6.2-sol"), ("anthropic", "claude-sonnet-5-5"),
                              ("google", "claude-opus-5-5")):
            self.head = self.change("app.py", model.encode())
            payload = dict(PASS, observed_family=family, observed_model=model)
            self.unknown(f"print({json.dumps(payload)!r})", head=self.head)
            self.assertEqual(self.completed("UNKNOWN")["notes"], "reviewer_mismatch")

    def test_no_same_lab(self):
        self.blocked(producer_family="anthropic")

    def test_auto_rank_normalizes_pool(self):
        result = self.invoke(0, producer_family="google", reviewer_family=None, reviewer_model=None,
                             quota={"providers": {"claude": self.q, "codex": self.codex}})
        self.assertEqual(result["reviewer_family"], "openai")
        self.assertEqual(self.completed("PASS")["observed_model"], "gpt-6.3-astra")

    def test_stale(self):
        self.blocked(quota=dict(self.q, observed_utc=observed(-360)))

    def test_future(self):
        self.blocked(quota=dict(self.q, observed_utc=observed(60)))

    def test_missing_time(self):
        del self.q["observed_utc"]
        self.blocked(2)

    def test_missing_provider(self):
        self.blocked(quota={"providers": {"codex": self.codex}})

    def test_extra_usage(self):
        self.q["accounts"][2]["extra_usage"] = "allowed"
        self.blocked(2)

    def test_codex_extra_usage(self):
        for usage in ("allowed", "rejected"):
            opts = dict(producer_family="google", reviewer_family="openai",
                        reviewer_model="gpt-6.3-astra", dry=True)
            self.blocked(**opts, quota=dict(self.codex, extra_usage=usage, remaining_points=9))
            result = self.invoke(0, **opts, quota=dict(self.codex, extra_usage=usage, remaining_points=10))
            self.assertEqual(result["quota_check"]["net_points"], 10)
        self.invoke(0, **dict(opts, dry=False),
                    quota=dict(self.codex, extra_usage="allowed", remaining_points=10))
        self.completed("PASS")

    def test_neon_is_refused_before_admission(self):
        # The scanned launcher cannot say which model answered, so its review
        # could never count. Refuse before spending the candidate's one review.
        self.install_fixture("neon-executor", "raise AssertionError('unexpected launch')")
        q = dict(governor_level=0, observed_utc=observed(), weekly_remaining_points=90,
                 five_hour_remaining_points=90)
        opts = dict(reviewer_family="google", reviewer_model="gemini-4-neon",
                    executor="neon-executor", executor_cmd=None)
        for quota in ({"providers": {"google_neon": q}}, dict(q, extra_usage="rejected")):
            for dry in (True, False):
                result = self.invoke(1, **opts, dry=dry, quota=quota)
                self.assertIn("reviewer_identity_unavailable", json.dumps(result))
                self.assertFalse(self.state.exists())
        result = self.invoke(0, reviewer_family=None, reviewer_model=None, quota={
            "providers": {"google_neon": q, "claude": self.q}})
        self.assertEqual(result["reviewer_family"], "anthropic")

    def test_claude_floor(self):
        for a in self.q["accounts"]:
            a["remaining_points"] = 18
        self.blocked()

    def test_codex_floor(self):
        self.blocked(producer_family="google", reviewer_family="openai",
                     reviewer_model="gpt-6.3-astra", quota=dict(self.codex, remaining_points=9))

    def test_neon_deductions(self):
        result = self.invoke(1, dry=True, reviewer_family="google", reviewer_model="gemini-4-neon",
                             executor="neon-executor", executor_cmd=None,
                             quota=dict(governor_level=0, observed_utc=observed(), extra_usage="rejected",
                                        weekly_remaining_points=90, five_hour_remaining_points=29))
        self.assertIn("below_floor", json.dumps(result))

    def test_forbidden_model(self):
        self.blocked(reviewer_family="openai", producer_family="anthropic",
                     reviewer_model="gpt-6.2-variant", quota=self.codex)

    def test_command_quota(self):
        self.invoke(0, quota_json=None, quota_cmd=stub(f"print({json.dumps(self.q)!r})"))
        self.completed("PASS")

    def test_command_failure(self):
        self.blocked(2, quota_json=None, quota_cmd=stub("raise SystemExit(1)"))

    def test_missing_file(self):
        self.blocked(2, quota_json=self.root / "missing")

    def test_no_shell(self):
        self.blocked(2, executor_cmd=f"true; touch {self.calls}")

    def test_dry_deterministic(self):
        a = self.invoke(0, dry=True)
        self.assertEqual(a, self.invoke(0, dry=True))
        self.assertFalse(a["admitted"] or self.calls.exists() or self.state.exists())
        self.assertEqual(a["quota_check"]["net_points"], 95)
        self.assertEqual(a["packet_sha256"], self.invoke(0)["packet_sha256"])

    def test_existing_corrupt_state_untouched_on_dry_run(self):
        self.state.write_bytes(b"bad")
        self.invoke(1, dry=True)
        self.assertEqual(self.state.read_bytes(), b"bad")
        self.assertFalse(self.calls.exists())

    def test_dry_blockers(self):
        self.blocked(dry=True, ci="--ci-failed")
        result = self.invoke(3, dry=True, head=self.change("scripts/clavain_review_gate.py"))
        self.assertEqual(result["decision"], "DRY_RUN")
        self.blocked(dry=True, quota_json=None, quota_cmd=stub(f"open({str(self.calls)!r},'w')"))
        self.assertFalse(self.state.exists() or self.calls.exists())

    def test_help(self):
        result = subprocess.run([sys.executable, "-IB", str(CLI), "--help"], capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b"Exit codes", result.stdout)
        self.assertFalse(result.stderr)

    def test_active_admission(self):
        # The child sees its admission consumed before it can emit a result.
        body = f"""state = Path({str(self.state)!r})
a, = state.glob('commits/123/*/admissions/*.json')
assert json.loads(a.read_text())['status'] == 'consumed'
assert len(list(state.rglob('active.json'))) == 1
"""
        self.invoke(0, body + answer())
        self.completed("PASS")

    def install_fixture(self, name, code):
        # Never fall through to a system-wide authenticated CLI in offline tests.
        self.assertIsNone(shutil.which(name, path="/usr/bin:/bin:/usr/local/bin"))
        self.env["HOME"] = str(self.root)
        path = self.root / ".local/bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/usr/bin/env -S python3 -IB\nimport json, sys, os\n"
                        "from pathlib import Path\nargs = sys.argv[1:]\n"
                        "assert 'OPENAI_API_KEY' not in os.environ\n" + code)
        path.chmod(0o700)

    def test_codex_echo_and_last_message(self):
        self.install_fixture("codex", f"""assert not list(Path.cwd().iterdir())
assert os.environ['PATH'].split(':')[:3] == ['/usr/bin','/bin','/usr/local/bin']
features = 'shell_tool unified_exec apps plugins browser_use browser_use_external computer_use hooks view_image image_generation multi_agent multi_agent_v2 code_mode code_mode_host'.split()
assert args == ['exec', '--ignore-user-config', '--ignore-rules',
                '--skip-git-repo-check', '--sandbox', 'read-only', '--json',
                *[x for feature in features for x in ('--disable', feature)],
                '--model', 'gpt-6.3-astra', '--output-last-message', str(Path.cwd()/'result.json'), '-']
print(sys.stdin.read(), file=sys.stderr)
Path(args[args.index('--output-last-message')+1]).write_text({json.dumps(PASS)!r})
""" + self.rollout("gpt-6.3-astra"))
        self.invoke(0, executor="codex", executor_cmd=None, reviewer_family="openai",
                    reviewer_model="gpt-6.3-astra", producer_family="anthropic", quota=self.codex)
        self.assertEqual(self.completed("PASS")["notes"], "structured_observed_identity")

    def rollout(self, model):
        """Codex names the model only in the session file it leaves behind."""
        tid = "01234567-89ab-cdef-0123-456789abcdef"
        records = [dict(type="session_meta", payload=dict(id=tid)),
                   dict(type="turn_context", payload=dict(model=model)),
                   dict(type="response_item", payload=dict(type="message", role="assistant"))]
        return f"""
print(json.dumps(dict(type='thread.started', thread_id={tid!r})))
day = Path.home() / '.codex/sessions/2026/12/22'
day.mkdir(parents=True)
(day / 'rollout-x-{tid}.jsonl').write_text({chr(10).join(map(json.dumps, records))!r})
"""

    def test_codex_session_evidence(self):
        message = f"""Path(args[args.index('--output-last-message')+1]).write_text({json.dumps(PASS)!r})
"""
        for body, notes in ((message, "missing_reviewer_identity"),
                            (message + self.rollout("gpt-6.3-sol"), "reviewer_mismatch")):
            with self.subTest(notes=notes):
                self.head = self.change("app.py", notes.encode())
                self.install_fixture("codex", body)
                self.invoke(1, head=self.head, executor="codex", executor_cmd=None,
                            reviewer_family="openai", reviewer_model="gpt-6.3-astra",
                            producer_family="anthropic", quota=self.codex)
                self.assertEqual(self.completed("UNKNOWN")["notes"], notes)

    def test_codex_model_mismatch(self):
        self.install_fixture("codex", f"""print(json.dumps(dict(type='turn.started',model='gpt-6.2')))
Path(args[args.index('--output-last-message')+1]).write_text({json.dumps(PASS)!r})
""")
        self.invoke(1, executor="codex", executor_cmd=None, reviewer_family="openai",
                    reviewer_model="gpt-6.3-astra", producer_family="anthropic", quota=self.codex)
        self.completed("UNKNOWN")

    def test_codex_structured_refusal(self):
        self.install_fixture("codex", """print(json.dumps(dict(type="turn.started")))
print(json.dumps(dict(type="turn.failed",error=dict(code="content_policy_violation"))))
sys.exit(1)""")
        self.invoke(2, executor="codex", executor_cmd=None, reviewer_family="openai",
                    reviewer_model="gpt-6.3-astra", producer_family="anthropic", quota=self.codex)
        self.completed("SAFETY_REFUSAL")

    def test_codex_policy_refusal_codes_block_laundering(self):
        for idx, code in enumerate(("cyber_policy", "bio_policy", "misalignment_policy_violation", "future_policy")):
            with self.subTest(code=code):
                work_key = f"PR-POLICY-{idx}"
                head1 = self.change("app.py", f"print({idx})\n".encode())
                self.install_fixture("codex", f"""print(json.dumps(dict(type="turn.started")))
print(json.dumps(dict(type="turn.failed",error=dict(code={code!r}))))
sys.exit(1)""")
                self.invoke(2, head=head1, work_key=work_key, executor="codex", executor_cmd=None,
                            reviewer_family="openai", reviewer_model="gpt-6.3-astra",
                            producer_family="anthropic", quota=self.codex)
                # 1-byte edit (new tree, same work key) + cross-lab Anthropic switch MUST still exit 2 with no call.
                head2 = self.change("app.py", f"print({idx + 100})\n".encode())
                self.calls.unlink(missing_ok=True)
                self.invoke(2, head=head2, work_key=work_key, executor="custom-cmd",
                            reviewer_family="anthropic", reviewer_model="claude-opus-5-5",
                            producer_family="openai", quota=self.q)
                self.assertFalse(self.calls.exists())

    def test_codex_non_policy_error_stays_unknown(self):
        self.install_fixture("codex", """print(json.dumps(dict(type="turn.failed",error=dict(code="rate_limit_exceeded"))))
sys.exit(1)""")
        self.invoke(1, executor="codex", executor_cmd=None, reviewer_family="openai",
                    reviewer_model="gpt-6.3-astra", producer_family="anthropic", quota=self.codex)
        self.completed("UNKNOWN")

    def claude_session(self, *answers):
        """Claude names the effort of an answer only in the session record it keeps."""
        sid = "01234567-89ab-cdef-0123-456789abcdef"
        records = [dict(type="user", sessionId=sid)]
        for n, (model, effort) in enumerate(answers):
            records.append(dict(type="assistant", sessionId=sid, message=dict(id=f"msg_{n}", model=model),
                                **({} if effort is None else dict(effort=effort, perTurnEffort=effort))))
        return sid, f"""
day = Path.home() / '.claude/projects/x'
day.mkdir(parents=True, exist_ok=True)
(day / '{sid}.jsonl').write_text({chr(10).join(map(json.dumps, records))!r})
"""

    def test_claude_stdio(self):
        sid, record = self.claude_session(("claude-opus-5-5", "high"))
        self.install_fixture("claude", """assert '--restricted' in args
assert args[args.index('--model')+1] == 'claude-opus-5-5'
assert args[args.index('--effort')+1] == 'high'
assert '--no-session-persistence' not in args
assert args[args.index('--output-format')+1] == 'json'
assert json.load(sys.stdin)['changed_files'] == ['app.py']
""" + record + f"print(json.dumps(dict(type='result',session_id={sid!r},result={json.dumps(PASS)!r},modelUsage={{'claude-opus-5-5': {{}}}})))")
        self.invoke(0, executor="claude", executor_cmd=None)
        self.completed("PASS")

    def test_a_claude_pass_needs_every_answer_at_the_required_effort(self):
        opus = "claude-opus-5-5"
        for answers, notes in ((((opus, "medium"),), "reviewer_effort_unproven"),
                               (((opus, "max"),), "reviewer_effort_unproven"),
                               (((opus, "high"), (opus, "medium")), "reviewer_effort_unproven"),
                               (((opus, "high"), (opus, None)), "reviewer_effort_unproven"),
                               ((), "reviewer_effort_unproven"),
                               (None, "reviewer_effort_unproven"),
                               (((opus, "high"), ("claude-opus-4-8", "high")), "reviewer_mismatch")):
            with self.subTest(answers=answers):
                self.head = self.change("app.py", repr(answers).encode())
                sid, record = self.claude_session(*(answers or ()))
                stdout = dict(type="result", session_id=sid, result=json.dumps(PASS), modelUsage={opus: {}})
                (self.root / ".claude/projects/x" / f"{sid}.jsonl").unlink(missing_ok=True)
                self.install_fixture("claude", ("" if answers is None else record)
                                     + f"print({json.dumps(stdout)!r})")
                self.invoke(1, executor="claude", executor_cmd=None, head=self.head)
                self.assertEqual(self.completed("UNKNOWN")["notes"], notes)

    def test_a_reviewers_own_claim_is_not_served_model_evidence(self):
        claim = json.dumps(dict(PASS, observed_family="anthropic", observed_model="claude-opus-5-5"))
        wrong = json.dumps(dict(PASS, observed_model="claude-opus-4-8"))
        usage = {"claude-opus-5-5": {}}
        for stdout, notes in ((dict(type="result", result=claim), "missing_reviewer_identity"),
                              (dict(type="result", result=claim, modelUsage={}), "missing_reviewer_identity"),
                              (json.loads(claim), "missing_reviewer_identity"),
                              (dict(type="result", result=wrong, modelUsage=usage), "reviewer_mismatch"),
                              (dict(type="result", result=claim, modelUsage={"claude-opus-4-8": {}}),
                               "reviewer_mismatch")):
            with self.subTest(stdout=stdout):
                self.head = self.change("app.py", json.dumps(stdout).encode())
                self.install_fixture("claude", f"print({json.dumps(stdout)!r})")
                self.invoke(1, executor="claude", executor_cmd=None, head=self.head)
                self.assertEqual(self.completed("UNKNOWN")["notes"], notes)

    def test_a_codex_answer_cannot_name_its_own_model(self):
        claim = json.dumps(dict(PASS, observed_family="openai", observed_model="gpt-6.3-astra"))
        self.install_fixture("codex", f"""print(json.dumps(dict(type="item", model="gpt-6.3-astra")))
Path(args[args.index('--output-last-message')+1]).write_text({claim!r})
""")
        self.invoke(1, executor="codex", executor_cmd=None, reviewer_family="openai",
                    reviewer_model="gpt-6.3-astra", producer_family="anthropic", quota=self.codex)
        self.assertEqual(self.completed("UNKNOWN")["notes"], "missing_reviewer_identity")

    def test_blinding(self):
        result = self.invoke(0, "assert Path.cwd().stat().st_mode & 0o777 == 0o700\n"
                             "assert not set(os.environ) & {'OPENAI_API_KEY','ANTHROPIC_AUTH_TOKEN',"
                             "'GITHUB_TOKEN','RANDOM_PRIVATE','PYTHONPATH'}\n" + answer())
        raw = self.calls.read_bytes().rstrip()
        self.assertEqual(result["packet_sha256"], sha256(raw).hexdigest())
        packet = json.loads(raw)
        self.assertEqual(packet["changed_files"], ["app.py"])
        self.assertIn("+new", packet["diff"])
        for value in (SECRET, "mk-blind", "author claims", str(self.repo), "claude-opus"):
            self.assertNotIn(value, raw.decode().lower())

    def test_secret_path(self):
        self.blocked(2, head=self.change(SECRET + ".py"))

    def test_secret_diff(self):
        self.blocked(2, head=self.change("settings", SECRET.encode()))

    def test_high_signal_secrets(self):
        for value in ("eyJ" + "a"*12 + ".eyJ" + "b"*12 + "." + "c"*12,
                      "aws_secret_access_key = " + "A"*40, "AKIA" + "X"*16,
                      '"private_key_id": "abc"', "sk-" + "z"*20,
                      "sk-ant-" + "h"*24, "sk-proj-" + "p"*24, "AIza" + "a"*35,
                      "github_pat_" + "y"*30):
            with self.subTest(prefix=value[:5]):
                self.blocked(2, head=self.change("settings", value.encode()))

    def test_private_key_headers(self):
        for kind in ("RSA", "EC", "OPENSSH"):
            with self.subTest(kind=kind):
                header = f"-----BEGIN {kind} PRIVATE KEY-----"
                self.blocked(2, head=self.change("settings", header.encode()))

    def test_ordinary_code_and_runner_diff(self):
        self.invoke(0, head=self.change("app.py", b"token = load()\napi_key = load()\npassword = load()\n"))
        # Hygiene must pass even though an enforcer change requires human merge.
        self.head = self.change("scripts/clavain_run_review.py", CLI.read_bytes())
        self.invoke(3, head=self.head)
        self.completed("PASS")

    def test_binary(self):
        self.blocked(2, head=self.change("binary", b"\0abc"))

    def test_large(self):
        self.blocked(2, head=self.change("large", b"a" * 2_000_000))

    def test_invalid_bindings(self):
        for kwargs in (dict(repo_id="0123"), dict(repo_id="١"), dict(work_key=" "),
                       dict(head="HEAD"), dict(timeout_seconds=9), dict(timeout_seconds=1801),
                       dict(ci=None), dict(extra=["--ci-failed"]), dict(extra=["--tier", "TIER_2"])):
            with self.subTest(kwargs=kwargs):
                self.blocked(2, **kwargs)

    def test_post_pass_sigterm_does_not_burn_tree_as_unknown(self):
        # INTEROP-2: A SIGTERM arriving AFTER review() already returned a verified PASS must still
        # honor interruption for the CLI exit code without overwriting the receipt or writing negative.json.
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_review_gate as gate
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)
        self.quota.write_text(json.dumps(self.q))
        a, check = runner.arguments([
            "run", "--repo-dir", str(self.repo), "--repo-id", "123",
            "--base", self.base, "--head", self.head, "--work-key", "MK-sig",
            "--policy", str(POLICY), "--state-dir", str(self.state),
            "--producer-family", "openai", "--reviewer-family", "anthropic",
            "--reviewer-model", "claude-opus-5-5", "--quota-json", str(self.quota),
            "--executor", "custom-cmd", "--executor-cmd", stub(answer()), "--ci-passed",
        ])
        orig_review = runner.review

        def review_then_sigterm(args_a, spec, scratch, prompt, interrupt, family, model):
            res = orig_review(args_a, spec, scratch, prompt, interrupt, family, model)
            interrupt(signal.SIGTERM, None)
            return res

        interrupt = runner.Interrupt()
        plan = dict(decision="DENY", admitted=False)
        with patch.object(runner, "review", side_effect=review_then_sigterm):
            with self.assertRaises(gate.Denied) as cm:
                runner.run(a, check, plan, interrupt)
        self.assertEqual(str(cm.exception), "interrupted")
        self.assertEqual(plan.get("verdict"), "PASS")
        tree = self.git("rev-parse", f"{self.head}^{{tree}}")
        self.assertFalse((self.state / "trees" / "123" / tree / "negative.json").exists())
        # Subsequent merge check sees the verified PASS receipt intact without re-running review.
        self.invoke(0, work_key="MK-sig")

    def test_capture_never_killpg_after_proc_reap(self):
        # INTEROP-2: capture() must keep leader unreaped while killpg runs and clear
        # interrupt.process BEFORE proc.wait() so a late signal cannot kill a reused PID.
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)
        events = []
        orig_killpg = os.killpg
        orig_wait = subprocess.Popen.wait

        def traced_killpg(pgid, sig):
            events.append(("killpg", pgid))
            return orig_killpg(pgid, sig)

        def traced_wait(proc_self, *args, **kwargs):
            events.append(("wait_with_interrupt_process", interrupt.process is not None))
            return orig_wait(proc_self, *args, **kwargs)

        interrupt = runner.Interrupt()
        with tempfile.TemporaryFile() as stdin:
            with patch.object(os, "killpg", side_effect=traced_killpg), \
                 patch.object(subprocess.Popen, "wait", autospec=True, side_effect=traced_wait):
                code, stdout, _, failure = runner.capture(
                    [sys.executable, "-IB", "-c", "print('ok')"],
                    {"PATH": os.defpath}, self.root, stdin, 10, interrupt,
                )
        self.assertEqual((code, stdout.strip(), failure), (0, b"ok", None))
        wait_idx = next(i for i, e in enumerate(events) if e[0] == "wait_with_interrupt_process")
        self.assertFalse(events[wait_idx][1], "interrupt.process must be None before proc.wait() reaps PID")
        self.assertFalse(any(e[0] == "killpg" for e in events[wait_idx + 1:]),
                         "os.killpg must never run after proc.wait() reaps leader PID")

    def test_claude_error_envelope_without_result_field(self):
        self.install_fixture("claude", "print(json.dumps({'type':'result','is_error':True,'subtype':'error_max_turns'}))")
        self.invoke(1, executor="claude", executor_cmd=None)
        receipt = self.completed("UNKNOWN")
        self.assertEqual(receipt["notes"], "executor_failed")

    def test_sigterm_during_parse_answer_or_identity_never_records_pass(self):
        # P1-1: Real SIGTERM delivered inside parse_answer() (before identity verification completes)
        # or inside identity() must report interrupted with NO PASS recorded, so a subsequent invocation
        # never returns ALLOW_MERGE.
        import io
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)
        self.quota.write_text(json.dumps(self.q))
        for stage in ("parse_answer", "identity"):
            with self.subTest(stage=stage):
                self.state = self.root / f"state-sig-{stage}"
                argv = [
                    "run", "--repo-dir", str(self.repo), "--repo-id", "123",
                    "--base", self.base, "--head", self.head, "--work-key", "MK-blind",
                    "--policy", str(POLICY), "--state-dir", str(self.state),
                    "--producer-family", "openai", "--reviewer-family", "anthropic",
                    "--reviewer-model", "claude-opus-5-5", "--quota-json", str(self.quota),
                    "--executor", "custom-cmd", "--executor-cmd", stub(answer()), "--ci-passed",
                ]
                orig_fn = getattr(runner, stage)

                def trigger_real_sigterm(*args, _orig=orig_fn, **kwargs):
                    os.kill(os.getpid(), signal.SIGTERM)
                    return _orig(*args, **kwargs)

                saved_handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
                buf = io.StringIO()
                try:
                    with patch.object(runner, stage, side_effect=trigger_real_sigterm), \
                         patch.object(sys, "stdout", buf):
                        code = runner.main(argv)
                finally:
                    for s, h in saved_handlers.items():
                        signal.signal(s, h)

                plan = json.loads(buf.getvalue())
                self.assertEqual(code, 1)
                self.assertEqual(plan["decision"], "DENY")
                self.assertEqual(plan["reason"], "interrupted")
                self.assertEqual(plan.get("verdict"), "UNKNOWN")
                receipt = self.completed("UNKNOWN")
                self.assertEqual(receipt["notes"], "interrupted")
                # Subsequent invocation MUST NOT return ALLOW_MERGE.
                later = self.invoke(1, state_dir=self.state)
                self.assertNotEqual(later["decision"], "ALLOW_MERGE")
                self.assertEqual(later["reason"], "unchanged_candidate")

    def test_capture_without_wnowait_fails_closed_before_spawn_no_descendant_leak(self):
        # R3 P2: When safe process-group supervision (os.waitid + os.WNOWAIT) is unavailable,
        # capture() and main() MUST fail closed BEFORE spawning any subprocess so neither
        # post-reap PID-reuse killpg nor orphaned delayed-write descendants can occur.
        import io
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)

        for missing_attr in ("WNOWAIT", "waitid"):
            with self.subTest(missing_attr=missing_attr):
                marker = self.root / f"descendant-wrote-{missing_attr}"
                fixture_body = (
                    "import subprocess, sys\n"
                    f"subprocess.Popen([sys.executable, '-IB', '-c', "
                    f"\"import time; time.sleep(0.3); open({str(marker)!r}, 'w').write('leaked')\"])\n"
                )
                procs_seen = []
                cli_reviewer_procs = []
                killpg_calls = []
                orig_popen = subprocess.Popen
                orig_killpg = os.killpg

                def track_popen(*args, **kwargs):
                    p = orig_popen(*args, **kwargs)
                    procs_seen.append(p)
                    return p

                def track_cli_popen(*args, **kwargs):
                    p = orig_popen(*args, **kwargs)
                    cmd = args[0] if args else kwargs.get("args")
                    if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == sys.executable:
                        cli_reviewer_procs.append(p)
                    return p

                def track_killpg(pgid, sig):
                    killpg_calls.append((pgid, sig))
                    return orig_killpg(pgid, sig)

                has_attr = hasattr(os, missing_attr)
                saved_attr = getattr(os, missing_attr, None)
                interrupt = runner.Interrupt()
                capture_exc = None
                try:
                    if has_attr:
                        delattr(os, missing_attr)
                    with tempfile.TemporaryFile() as stdin, \
                         patch.object(subprocess, "Popen", side_effect=track_popen), \
                         patch.object(os, "killpg", side_effect=track_killpg):
                        try:
                            runner.capture(
                                [sys.executable, "-IB", "-c", fixture_body],
                                {"PATH": os.defpath}, self.root, stdin, 0.15, interrupt,
                            )
                        except Exception as exc:
                            capture_exc = exc
                    # Full CLI path must also fail closed with exit 2 and zero reviewer spawns.
                    self.quota.write_text(json.dumps(self.q))
                    cli_state = self.root / f"state-no-{missing_attr}"
                    buf = io.StringIO()
                    saved_handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
                    try:
                        with patch.object(subprocess, "Popen", side_effect=track_cli_popen), \
                             patch.object(sys, "stdout", buf):
                            code = runner.main([
                                "run", "--repo-dir", str(self.repo), "--repo-id", "123",
                                "--base", self.base, "--head", self.head, "--work-key", "MK-sup",
                                "--policy", str(POLICY), "--state-dir", str(cli_state),
                                "--producer-family", "openai", "--reviewer-family", "anthropic",
                                "--reviewer-model", "claude-opus-5-5", "--quota-json", str(self.quota),
                                "--executor", "custom-cmd", "--executor-cmd", stub(fixture_body),
                                "--ci-passed",
                            ])
                    finally:
                        for s, h in saved_handlers.items():
                            signal.signal(s, h)
                finally:
                    if has_attr:
                        setattr(os, missing_attr, saved_attr)

                time.sleep(0.4)
                plan = json.loads(buf.getvalue())
                self.assertFalse(marker.exists(), "descendant must never have launched or written after timeout")
                self.assertEqual(procs_seen, [], "capture() must not spawn any subprocess without safe supervision")
                self.assertEqual(cli_reviewer_procs, [], "main() must not spawn reviewer without safe supervision")
                self.assertEqual(killpg_calls, [], "must not call os.killpg when no subprocess spawned")
                self.assertIsNotNone(capture_exc, "capture() must fail closed when supervision is unavailable")
                self.assertIsInstance(capture_exc, runner.SupervisionUnavailable)
                self.assertEqual(code, 2)
                self.assertEqual(plan["decision"], "DENY")
                self.assertEqual(plan["reason"], "invalid_or_unavailable_evidence")

    def test_capture_with_wnowait_kills_delayed_write_descendant_without_post_reap_killpg(self):
        # Normal Linux WNOWAIT path: leader exits while descendant holds stdout open;
        # capture() must kill the descendant before it writes AND never call killpg after reap.
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)
        marker = self.root / "wnowait-descendant-wrote"
        fixture_body = (
            "import subprocess, sys\n"
            f"subprocess.Popen([sys.executable, '-IB', '-c', "
            f"\"import time; time.sleep(0.35); open({str(marker)!r}, 'w').write('leaked')\"])\n"
        )
        killpg_after_reap = []
        procs_seen = []
        orig_popen = subprocess.Popen
        orig_killpg = os.killpg

        def track_popen(*args, **kwargs):
            p = orig_popen(*args, **kwargs)
            procs_seen.append(p)
            return p

        def traced_killpg(pgid, sig):
            for p in procs_seen:
                if p.pid == pgid and p.returncode is not None:
                    killpg_after_reap.append((pgid, p.returncode, sig))
            return orig_killpg(pgid, sig)

        interrupt = runner.Interrupt()
        with tempfile.TemporaryFile() as stdin, \
             patch.object(subprocess, "Popen", side_effect=track_popen), \
             patch.object(os, "killpg", side_effect=traced_killpg):
            code, _, _, failure = runner.capture(
                [sys.executable, "-IB", "-c", fixture_body],
                {"PATH": os.defpath}, self.root, stdin, 1.0, interrupt,
            )
        time.sleep(0.45)
        self.assertEqual((code, failure), (0, None))
        self.assertEqual(killpg_after_reap, [])
        self.assertFalse(marker.exists(), "descendant holding inherited stdout must be terminated cleanly")

    def test_sigchld_ign_fails_closed_before_spawn_never_turns_exit_42_into_allow(self):
        # R4 P0-3: Inherited SIGCHLD=SIG_IGN on Linux causes kernel auto-reap (ECHILD -> Popen
        # returncode 0), which would turn exit 42 (SAFETY_REFUSAL) with valid PASS JSON into
        # ALLOW_MERGE. Runner and capture() MUST fail closed BEFORE spawning any subprocess.
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)

        self.quota.write_text(json.dumps(self.q))
        launched = self.root / "sigchld-reviewer-launched"
        fixture_body = (
            "import sys\nfrom pathlib import Path\n"
            f"Path({str(launched)!r}).write_text('launched')\n"
            + answer() + "\nsys.exit(42)\n"
        )
        cli_state = self.root / "state-sigchld-ign"
        argv = [
            sys.executable, "-IB", str(CLI),
            "run", "--repo-dir", str(self.repo), "--repo-id", "123",
            "--base", self.base, "--head", self.head, "--work-key", "MK-sigchld",
            "--policy", str(POLICY), "--state-dir", str(cli_state),
            "--producer-family", "openai", "--reviewer-family", "anthropic",
            "--reviewer-model", "claude-opus-5-5", "--quota-json", str(self.quota),
            "--executor", "custom-cmd", "--executor-cmd", stub(fixture_body),
            "--ci-passed",
        ]

        def set_sigchld_ign():
            signal.signal(signal.SIGCHLD, signal.SIG_IGN)

        proc = subprocess.run(argv, preexec_fn=set_sigchld_ign, capture_output=True, text=True, timeout=15)
        plan = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(plan["decision"], "DENY")
        self.assertEqual(plan["reason"], "invalid_or_unavailable_evidence")
        self.assertFalse(plan["admitted"])
        self.assertFalse(launched.exists(), "reviewer must NEVER be spawned when SIGCHLD is SIG_IGN")
        self.assertFalse(cli_state.exists(), "no state or admission must be created under SIGCHLD=SIG_IGN")

        # Direct capture() must also fail closed for SIG_IGN and any non-default SIGCHLD handler
        # with zero Popen calls and zero killpg calls.
        for label, disposition in (("SIG_IGN", signal.SIG_IGN), ("custom_handler", lambda *_: None)):
            with self.subTest(disposition=label):
                procs_seen = []
                killpg_calls = []
                orig_popen = subprocess.Popen
                orig_killpg = os.killpg
                saved = signal.getsignal(signal.SIGCHLD)
                try:
                    signal.signal(signal.SIGCHLD, disposition)
                    with tempfile.TemporaryFile() as stdin, \
                         patch.object(subprocess, "Popen", side_effect=lambda *a, **kw: procs_seen.append(a) or orig_popen(*a, **kw)), \
                         patch.object(os, "killpg", side_effect=lambda *a: killpg_calls.append(a) or orig_killpg(*a)):
                        with self.assertRaises(runner.SupervisionUnavailable):
                            runner.capture(
                                [sys.executable, "-IB", "-c", fixture_body],
                                {"PATH": os.defpath}, self.root, stdin, 1.0, runner.Interrupt(),
                            )
                finally:
                    signal.signal(signal.SIGCHLD, saved)
                self.assertEqual(procs_seen, [])
                self.assertEqual(killpg_calls, [])

    def test_sigchld_changed_after_admit_expires_unstarted_admission_without_launch(self):
        # R4 P0-3: If SIGCHLD transitions away from SIG_DFL between admission and capture(),
        # one_turn() must expire the unstarted reservation and fail closed with exit 2 and 0 launches.
        import io
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_review_gate as gate
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)

        self.quota.write_text(json.dumps(self.q))
        launched = self.root / "midwindow-launched"
        fixture_body = (
            "import sys\nfrom pathlib import Path\n"
            f"Path({str(launched)!r}).write_text('launched')\n"
            + answer() + "\nsys.exit(42)\n"
        )
        cli_state = self.root / "state-sigchld-midwindow"
        orig_consume = gate.consume
        saved_sigchld = signal.getsignal(signal.SIGCHLD)
        saved_handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}

        def flip_sigchld_after_consume(admit_args, commit):
            res = orig_consume(admit_args, commit)
            signal.signal(signal.SIGCHLD, signal.SIG_IGN)
            return res

        buf = io.StringIO()
        try:
            with patch.object(gate, "consume", side_effect=flip_sigchld_after_consume), \
                 patch.object(sys, "stdout", buf):
                code = runner.main([
                    "run", "--repo-dir", str(self.repo), "--repo-id", "123",
                    "--base", self.base, "--head", self.head, "--work-key", "MK-mid",
                    "--policy", str(POLICY), "--state-dir", str(cli_state),
                    "--producer-family", "openai", "--reviewer-family", "anthropic",
                    "--reviewer-model", "claude-opus-5-5", "--quota-json", str(self.quota),
                    "--executor", "custom-cmd", "--executor-cmd", stub(fixture_body),
                    "--ci-passed",
                ])
        finally:
            signal.signal(signal.SIGCHLD, saved_sigchld)
            for s, h in saved_handlers.items():
                signal.signal(s, h)

        plan = json.loads(buf.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual(plan["decision"], "DENY")
        self.assertEqual(plan["reason"], "invalid_or_unavailable_evidence")
        self.assertFalse(launched.exists(), "reviewer must never launch after SIGCHLD becomes SIG_IGN")
        self.assertFalse(list(cli_state.rglob("active.json")), "unstarted admission must be expired cleanly")
        adms = list((cli_state / "commits" / "123" / self.head / "admissions").glob("*.json"))
        self.assertEqual(len(adms), 1)
        self.assertEqual(gate.read_json(adms[0])["status"], "expired")

    def test_unexpected_echild_in_waitid_disarms_killpg_and_rejects_pass(self):
        # R4 P0-3 defense-in-depth: If os.waitid ever raises ChildProcessError (ECHILD) on a
        # running/exited leader, _leader_exited()/capture() must IMMEDIATELY disarm interrupt.process
        # (zero killpg calls!) and reject even syntactically valid PASS JSON as UNKNOWN / exit 2.
        import errno
        import io
        sys.path.insert(0, str(CLI.parent))
        try:
            import clavain_review_gate as gate
            import clavain_run_review as runner
        finally:
            sys.path.pop(0)

        self.quota.write_text(json.dumps(self.q))
        attested = dict(PASS, observed_family="anthropic", observed_model="claude-opus-5-5",
                        observed_effort="high")
        fixture_body = f"import sys\nprint({json.dumps(attested)!r})\nsys.exit(42)\n"
        fixture_cmd = json.loads(stub(fixture_body))
        for mode in ("immediate_echild", "echild_after_pass_stdout"):
            with self.subTest(mode=mode):
                killpg_calls = []
                spawned = []
                orig_popen = subprocess.Popen
                orig_killpg = os.killpg
                orig_waitid = os.waitid

                def track_popen(*args, **kwargs):
                    p = orig_popen(*args, **kwargs)
                    spawned.append(p)
                    return p

                def track_killpg(pgid, sig):
                    killpg_calls.append((pgid, sig))
                    return orig_killpg(pgid, sig)

                def fake_waitid(*args, **kwargs):
                    if mode == "immediate_echild":
                        raise ChildProcessError(errno.ECHILD, "No child processes")
                    res = orig_waitid(*args, **kwargs)
                    if res is not None:
                        raise ChildProcessError(errno.ECHILD, "No child processes")
                    return None

                # 1. Direct capture() unit probe.
                interrupt = runner.Interrupt()
                try:
                    with tempfile.TemporaryFile() as stdin, \
                         patch.object(subprocess, "Popen", side_effect=track_popen), \
                         patch.object(os, "killpg", side_effect=track_killpg), \
                         patch.object(os, "waitid", side_effect=fake_waitid):
                        code, stdout, _, failure = runner.capture(
                            fixture_cmd,
                            {"PATH": os.defpath}, self.root, stdin, 5.0, interrupt,
                        )
                finally:
                    for p in spawned:
                        if p.poll() is None:
                            p.wait(timeout=5)
                self.assertIsNone(code, "capture() must not return a trusted exit code after ECHILD")
                self.assertEqual(failure, "supervision_lost")
                self.assertIsNone(interrupt.process, "interrupt.process must be disarmed on ECHILD")
                self.assertEqual(killpg_calls, [], "os.killpg must NEVER run after ECHILD")
                if mode == "echild_after_pass_stdout":
                    self.assertIn(b'"verdict": "PASS"', stdout)

                # 2. Full runner main() probe: valid PASS stdout + exit 42 + ECHILD must NEVER yield ALLOW_MERGE.
                cli_state = self.root / f"state-echild-{mode}"
                killpg_calls.clear()
                spawned.clear()
                buf = io.StringIO()
                saved_handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
                try:
                    with patch.object(subprocess, "Popen", side_effect=track_popen), \
                         patch.object(os, "killpg", side_effect=track_killpg), \
                         patch.object(os, "waitid", side_effect=fake_waitid), \
                         patch.object(sys, "stdout", buf):
                        cli_code = runner.main([
                            "run", "--repo-dir", str(self.repo), "--repo-id", "123",
                            "--base", self.base, "--head", self.head, "--work-key", f"MK-{mode}",
                            "--policy", str(POLICY), "--state-dir", str(cli_state),
                            "--producer-family", "openai", "--reviewer-family", "anthropic",
                            "--reviewer-model", "claude-opus-5-5", "--quota-json", str(self.quota),
                            "--executor", "custom-cmd", "--executor-cmd", stub(fixture_body),
                            "--ci-passed",
                        ])
                finally:
                    for s, h in saved_handlers.items():
                        signal.signal(s, h)
                    for p in spawned:
                        if p.poll() is None:
                            p.wait(timeout=5)

                plan = json.loads(buf.getvalue())
                self.assertEqual(cli_code, 2)
                self.assertEqual(plan["decision"], "DENY")
                self.assertEqual(plan["verdict"], "UNKNOWN")
                self.assertEqual(plan["reason"], "invalid_or_unavailable_evidence")
                self.assertEqual(killpg_calls, [], "main() must never call killpg after ECHILD")
                receipts = list((cli_state / "commits" / "123" / self.head / "receipts").glob("*.json"))
                self.assertEqual(len(receipts), 1)
                receipt = gate.read_json(receipts[0])
                self.assertEqual(receipt["verdict"], "UNKNOWN")
                self.assertEqual(receipt["notes"], "supervision_lost")
                # Subsequent invocation must NEVER allow merge.
                later = self.invoke(1, state_dir=cli_state, work_key=f"MK-{mode}")
                self.assertNotEqual(later["decision"], "ALLOW_MERGE")
                self.assertEqual(later["reason"], "unchanged_candidate")

    def test_cli_isolation(self):
        (self.repo / "clavain_review_gate.py").write_text("raise RuntimeError()")
        self.assertEqual(CLI.stat().st_mode & 0o777, 0o755)
        self.invoke(0)


if __name__ == "__main__":
    unittest.main()
