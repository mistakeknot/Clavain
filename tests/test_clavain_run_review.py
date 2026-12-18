"""Offline black-box tests. All executors are local Python fixtures."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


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
print(json.dumps(dict(verdict="PASS",findings=[],summary="Checked SAFETY_REFUSAL handling")))""",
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

    def test_strict_rejects_unobserved_pass_reuse(self):
        self.invoke(0)
        self.invoke(1, extra=["--strict-identity"])
        self.assertEqual(len(self.calls.read_bytes().splitlines()), 2)

    def test_strict_custom_requires_explicit_observations(self):
        payload = dict(PASS, metadata=dict(family="anthropic", model="claude-opus-5-5"))
        self.unknown(f"print({json.dumps(payload)!r})", extra=["--strict-identity"])

    def test_strict_identity(self):
        payload = dict(PASS, observed_family="anthropic", observed_model="claude-opus-5-5")
        self.invoke(0, f"print({json.dumps(payload)!r})", extra=["--strict-identity"])
        self.assertEqual(self.completed("PASS")["observed_model"], payload["observed_model"])

    def test_missing_strict_identity(self):
        self.unknown(answer(), extra=["--strict-identity"])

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

    def test_neon_quota_schema(self):
        # Dry runs resolve the launcher but must never execute it.
        self.install_fixture("neon-executor", "raise AssertionError('unexpected launch')")
        q = dict(governor_level=0, observed_utc=observed(), weekly_remaining_points=30,
                 five_hour_remaining_points=30)
        opts = dict(dry=True, reviewer_family="google", reviewer_model="gemini-4-neon",
                    executor="neon-executor", executor_cmd=None)
        self.invoke(0, **opts, quota={"providers": {"google_neon": q}})
        self.invoke(0, **opts, quota=dict(q, extra_usage="rejected"))
        self.blocked(**opts, quota=dict(q, extra_usage="allowed"))

    def test_claude_floor(self):
        for a in self.q["accounts"]:
            a["remaining_points"] = 18
        self.blocked()

    def test_codex_floor(self):
        self.blocked(producer_family="google", reviewer_family="openai",
                     reviewer_model="gpt-6.3-astra", quota=dict(self.codex, remaining_points=9))

    def test_neon_deductions(self):
        self.blocked(dry=True, reviewer_family="google", reviewer_model="gemini-4-neon",
                     executor="neon-executor", executor_cmd=None,
                     quota=dict(governor_level=0, observed_utc=observed(), extra_usage="rejected",
                                weekly_remaining_points=90, five_hour_remaining_points=29))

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
assert args == ['exec', '--ephemeral', '--ignore-user-config', '--ignore-rules',
                '--skip-git-repo-check', '--sandbox', 'read-only', '--json',
                *[x for feature in features for x in ('--disable', feature)],
                '--model', 'gpt-6.3-astra', '--output-last-message', str(Path.cwd()/'result.json'), '-']
print(json.dumps(dict(type='turn.started', model='gpt-6.3-astra')))
print(sys.stdin.read(), file=sys.stderr)
Path(args[args.index('--output-last-message')+1]).write_text({json.dumps(PASS)!r})
""")
        self.invoke(0, executor="codex", executor_cmd=None, reviewer_family="openai",
                    reviewer_model="gpt-6.3-astra", producer_family="anthropic", quota=self.codex,
                    extra=["--strict-identity"])
        self.completed("PASS")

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

    def test_claude_stdio(self):
        self.install_fixture("claude", """assert '--restricted' in args
assert args[args.index('--model')+1] == 'claude-opus-5-5'
assert args[args.index('--output-format')+1] == 'json'
assert json.load(sys.stdin)['changed_files'] == ['app.py']
""" + f"print(json.dumps(dict(type='result',result={json.dumps(PASS)!r},modelUsage={{'claude-opus-5-5': {{}}}})))")
        self.invoke(0, executor="claude", executor_cmd=None)
        self.completed("PASS")

    def test_neon_preflight_hold(self):
        self.install_fixture("neon-executor", f"""assert args[0] == 'check'
assert not Path({str(self.state)!r}).exists()
Path({str(self.root / 'checked')!r}).touch()
print(json.dumps(dict(ready=False)))
sys.exit(1)""")
        self.blocked(executor="neon-executor", executor_cmd=None, reviewer_family="google",
                     reviewer_model="gemini-4-neon", quota=dict(governor_level=0,
                     observed_utc=observed(), weekly_remaining_points=30, five_hour_remaining_points=31))
        self.assertTrue((self.root / "checked").exists())

    def test_neon_busy_after_preflight(self):
        self.install_fixture("neon-executor", """if args[0] == 'check':
    print(json.dumps(dict(ready=True)))
    sys.exit(0)
print('neon-executor: admission_busy: run limit 1 for owner', file=sys.stderr)
sys.exit(75)""")
        result = self.invoke(1, executor="neon-executor", executor_cmd=None, reviewer_family="google",
                             reviewer_model="gemini-4-neon", quota=dict(governor_level=0,
                             observed_utc=observed(), weekly_remaining_points=30, five_hour_remaining_points=31))
        self.assertFalse(result["admitted"])
        self.invoke(0)

    def neon_fixture(self, trailer, code):
        self.install_fixture("neon-executor", f"""if args[0] == 'check':
    assert '--source' in args and '--json' in args
    print(json.dumps(dict(ready=True)))
    sys.exit(0)
assert args[0] == 'review'
source, prompt, out = map(Path, args[-3:])
assert [x.name for x in source.iterdir()] == ['.git']
assert json.loads(prompt.read_bytes())['changed_files'] == ['app.py']
out.mkdir()
(out / 'review.md').write_text({json.dumps(PASS)!r} + '\\n\\nVERDICT: {trailer}\\n')
""")
        self.invoke(code, executor="neon-executor", executor_cmd=None, reviewer_family="google",
                    reviewer_model="gemini-4-neon",
                    quota=dict(governor_level=0, observed_utc=observed(), extra_usage="rejected",
                               weekly_remaining_points=30, five_hour_remaining_points=31))

    def test_neon_scanned_adapter(self):
        self.neon_fixture("PASS", 0)
        self.completed("PASS")

    def test_neon_conflict(self):
        self.neon_fixture("FAIL", 1)
        self.completed("UNKNOWN")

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

    def test_cli_isolation(self):
        (self.repo / "clavain_review_gate.py").write_text("raise RuntimeError()")
        self.assertEqual(CLI.stat().st_mode & 0o777, 0o755)
        self.invoke(0)


if __name__ == "__main__":
    unittest.main()
