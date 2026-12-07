"""Offline unit tests for scripts/acp-review-worker.py (engine "acp", crosslab-neon).

No network, model, bb thread or agy process: the worker's decision functions are
imported directly, and the one subprocess used is a throwaway fake `bb`.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "acp-review-worker.py"
spec = importlib.util.spec_from_file_location("acp_review_worker", SCRIPT)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)

PROJECT = "/work/repo"
FIXTURES = Path(__file__).resolve().parent / "shell" / "fixtures"
LAUNCHER = FIXTURES / "acp-fake-launcher.sh"


class AllowlistTests(unittest.TestCase):
    ALLOWED = [
        "grep -rn foo src",
        "grep -E 'a|b' src/x.py",
        "ls -la",
        "cat a.txt | head -20",
        "head -n 5 a.txt && tail -n 5 a.txt",
        "sed -n 10,40p a.txt",
        "find . -name '*.py'",
        "rg -n pattern src",
        "wc -l a.txt; ls",
        f"cat {PROJECT}/a.txt",
    ]
    DENIED = [
        ("", "no-command"),
        ("rm -rf .", "command:rm"),
        ("cat a.txt\nrm b.txt", "control-character"),
        ("cat a.txt\rrm b.txt", "control-character"),
        ("cat a.txt \x00", "control-character"),
        ("cat a.txt > b.txt", "bad-token"),
        ("cat < /etc/passwd", "bad-token"),
        ("cat `id`", "bad-token"),
        ("cat $(id)", "bad-token"),
        ("cat $HOME/x", "bad-token"),
        ("cat ../x", "bad-token"),
        ("cat ~/x", "bad-token"),
        ("ls & id", "bad-token"),
        ("find . -exec rm {} +", "find-action"),
        ("find . -execdir sh -c x {} +", "find-action"),
        ("find . -ok rm {} ;", "find-action"),
        ("find . -okdir rm {} ;", "find-action"),
        ("find . -delete", "find-action"),
        ("find . -fprint out", "bad-token"),
        ("find . -fls out", "bad-token"),
        ("rg --pre sh foo", "rg-preprocessor"),
        ("rg --pre=sh foo", "rg-preprocessor"),
        ("sort -o out a.txt", "sort-output"),
        ("sort --output=out a.txt", "sort-output"),
        ("sed -n '$p' a.txt", "bad-token"),
        ("sed -i s/a/b/ a.txt", "sed-script"),
        ("sed -n w\\ out a.txt", "sed-script"),
        ("sed -n 'e id' a.txt", "sed-script"),
        ("sed s/a/b/ a.txt", "sed-script"),
        ("awk '{print}' a.txt", "command:awk"),
        ("cat a.txt | sh", "command:sh"),
        ("cat a.txt || curl x", "command:curl"),
        ("cat a.txt;curl x", "command:curl"),
        ("cat a.txt|sh", "command:sh"),
        ("python3 -c pass", "command:python3"),
        ("cat /etc/passwd", "abs-path"),
        ("ls /usr", "abs-path"),
        ("cat 'unterminated", "unparseable"),
        ("(cat a.txt)", "operator"),
    ]

    def test_read_only_commands_are_allowed(self):
        for cmd in self.ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertEqual(worker.command_allowed(cmd, PROJECT), (True, "ok"))

    def test_everything_else_is_denied_with_its_reason(self):
        for cmd, reason in self.DENIED:
            with self.subTest(cmd=cmd):
                allowed, why = worker.command_allowed(cmd, PROJECT)
                self.assertFalse(allowed)
                self.assertEqual(why, reason)

    def test_non_string_commands_are_denied(self):
        for cmd in (None, 5, ["ls"], {}):
            self.assertFalse(worker.command_allowed(cmd, PROJECT)[0])


class PermissionOutcomeTests(unittest.TestCase):
    OPTIONS = [{"optionId": "always", "kind": "allow_always"},
               {"optionId": "yes", "kind": "allow_once"},
               {"optionId": "no", "kind": "reject_once"}]

    def params(self, **raw):
        return {"toolCall": {"rawInput": raw}, "options": self.OPTIONS}

    def selected(self, result):
        return result["outcome"].get("optionId")

    def test_allowed_command_selects_allow_once_never_allow_always(self):
        result, allowed, _ = worker.permission_outcome(self.params(command="ls"), PROJECT)
        self.assertTrue(allowed)
        self.assertEqual(self.selected(result), "yes")

    def test_list_form_commands_are_joined_and_checked(self):
        result, allowed, _ = worker.permission_outcome(self.params(command=["grep", "-n", "x", "a.txt"]), PROJECT)
        self.assertTrue(allowed)
        _, denied_allowed, _ = worker.permission_outcome(self.params(command=["rm", "-rf", "."]), PROJECT)
        self.assertFalse(denied_allowed)

    def test_denied_command_selects_reject_once(self):
        result, allowed, _ = worker.permission_outcome(self.params(command="rm -rf ."), PROJECT)
        self.assertFalse(allowed)
        self.assertEqual(self.selected(result), "no")

    def test_non_command_requests_are_rejected(self):
        for params in ({"toolCall": {"kind": "edit", "rawInput": {"path": "a.txt", "content": "x"}}, "options": self.OPTIONS},
                       {"toolCall": {}, "options": self.OPTIONS}, {"options": self.OPTIONS}, {}):
            result, allowed, reason = worker.permission_outcome(params, PROJECT)
            self.assertFalse(allowed)
            self.assertEqual(reason, "non-command")

    def test_without_a_matching_option_the_request_is_cancelled(self):
        only_always = {"toolCall": {"rawInput": {"command": "ls"}}, "options": [{"optionId": "a", "kind": "allow_always"}]}
        result, allowed, _ = worker.permission_outcome(only_always, PROJECT)
        self.assertFalse(allowed)
        self.assertEqual(result, {"outcome": {"outcome": "cancelled"}})
        no_options = {"toolCall": {"rawInput": {"command": "rm x"}}}
        self.assertEqual(worker.permission_outcome(no_options, PROJECT)[0], {"outcome": {"outcome": "cancelled"}})


class CredentialEnvironmentTests(unittest.TestCase):
    REFUSED = ["GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_API_KEY_BACKUP", "GOOGLE_GENAI_USE_VERTEXAI",
               "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION", "GOOGLE_APPLICATION_CREDENTIALS",
               "VERTEX_AI_PROJECT", "CLOUDSDK_CORE_PROJECT", "AISTUDIO_KEY", "AI_STUDIO_KEY",
               "MY_AI_CREDITS", "ai_credit_balance", "AGY_API_KEY", "ANTIGRAVITY_TOKEN", "agy_secret_x"]
    ACCEPTED = ["PATH", "HOME", "GEMINI", "GOOGLEFONTS", "SOME_API_THING", "AGY_ACP_FORCE_FILE_STORAGE",
                "ANTIGRAVITY_HOME", "CLAVAIN_ACP_LAUNCHER", "BB_THREAD_ID", "ANTHROPIC_API_KEY"]

    def test_metered_api_cloud_and_credit_variables_are_refused(self):
        for name in self.REFUSED:
            with self.subTest(name=name):
                self.assertEqual(worker.credential_env_names({name: ""}), [name])

    def test_ordinary_variables_pass(self):
        for name in self.ACCEPTED:
            with self.subTest(name=name):
                self.assertEqual(worker.credential_env_names({name: "x"}), [])

    def test_check_env_flag_exits_72_and_never_prints_the_value(self):
        env = dict(os.environ, GEMINI_API_KEY="sentinel-value-9876")
        for name in list(env):
            if name != "GEMINI_API_KEY" and worker.credential_env_names({name: ""}):
                del env[name]
        import subprocess
        import sys
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), "--check-env"], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, worker.EXIT_CREDENTIAL)
        self.assertIn("GEMINI_API_KEY", done.stderr)
        self.assertNotIn("sentinel-value-9876", done.stderr + done.stdout)
        env.pop("GEMINI_API_KEY")
        self.assertEqual(subprocess.run([sys.executable, "-I", str(SCRIPT), "--check-env"], env=env).returncode, 0)


class PushCountTests(unittest.TestCase):
    def fake_bb(self, body, status=0):
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, ignore_errors=True))
        path = Path(directory) / "bb"
        path.write_text(f"#!/bin/sh\necho '{body}'\nexit {status}\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    def test_well_formed_counts_are_read(self):
        bb = self.fake_bb('{"question":0,"turn-end":2,"error":0,"firstAt":null}')
        self.assertEqual(worker.push_counts(bb, "fixture-thread"), {"question": 0, "turn-end": 2, "error": 0})

    def test_unavailable_or_malformed_counts_refuse(self):
        cases = [("garbage", 0), ('{"question":0,"turn-end":0,"error":0}', 1), ("[]", 0),
                 ('{"question":0,"turn-end":0}', 0), ('{"question":"0","turn-end":0,"error":0}', 0),
                 ('{"question":true,"turn-end":0,"error":0}', 0), ('{"question":-1,"turn-end":0,"error":0}', 0),
                 ('{"question":1.5,"turn-end":0,"error":0}', 0)]
        for body, status in cases:
            with self.subTest(body=body, status=status):
                with self.assertRaises(worker.Refusal) as caught:
                    worker.push_counts(self.fake_bb(body, status), "fixture-thread")
                self.assertEqual(caught.exception.status, worker.EXIT_PUSH)
        with self.assertRaises(worker.Refusal):
            worker.push_counts("/nonexistent/bb", "fixture-thread")

    def test_any_nonzero_count_refuses(self):
        worker.require_quiet({"question": 0, "turn-end": 0, "error": 0}, "before")
        for kind in worker.PUSH_KINDS:
            counts = {"question": 0, "turn-end": 0, "error": 0, kind: 1}
            with self.assertRaises(worker.Refusal) as caught:
                worker.require_quiet(counts, "after")
            self.assertEqual(caught.exception.failure, "push_count_nonzero")


class WorkerRun:
    """The worker run as a real process against the fake launcher, agent and bb."""

    def __init__(self, case, *, mode="ok", models="ok", prompt="Review this change.\n", timeout="30",
                 bb_body='{"question":0,"turn-end":0,"error":0}', bb_sleep=0, extra_env=None,
                 stdin=None, outer_timeout=60):
        self.dir = Path(tempfile.mkdtemp())
        case.addCleanup(shutil.rmtree, self.dir, True)
        self.log = self.dir / "log"
        self.log.mkdir()
        project = self.dir / "repo"
        project.mkdir()
        bb = self.dir / "bb"
        bb.write_text(f"#!/bin/sh\nsleep {bb_sleep}\necho '{bb_body}'\n")
        bb.chmod(0o755)
        env = {"PATH": os.environ["PATH"], "HOME": str(self.dir), "BB_THREAD_ID": "fixture-thread",
               "CLAVAIN_ACP_BB_BIN": str(bb), "CLAVAIN_ACP_FAKE_LOG": str(self.log),
               "CLAVAIN_ACP_FAKE_MODE": mode, "CLAVAIN_ACP_FAKE_MODELS": models}
        env.update(extra_env or {})
        self.evidence_path = self.dir / "evidence.json"
        command = [sys.executable, "-I", str(SCRIPT), "--launcher", str(LAUNCHER), "--project", str(project),
                   "--model", "gemini-4-neon", "--evidence", str(self.evidence_path), "--timeout", timeout]
        begun = time.monotonic()
        data = prompt.encode() if stdin is None else None
        self.proc = subprocess.run(command, input=data, stdin=stdin, env=env, capture_output=True,
                                   timeout=outer_timeout)
        self.elapsed = time.monotonic() - begun
        self.status, self.stdout = self.proc.returncode, self.proc.stdout.decode()
        self.stderr = self.proc.stderr.decode()

    def evidence(self):
        return json.loads(self.evidence_path.read_text())

    def logged(self, name):
        path = self.log / name
        return path.read_text().splitlines() if path.exists() else []


class ModelSelectionTests(unittest.TestCase):
    NEON = "gemini-4-neon"

    def test_the_model_is_selected_over_the_wire_before_the_prompt(self):
        run = WorkerRun(self)
        self.assertEqual(run.status, 0, run.stderr)
        self.assertIn("VERDICT", run.stdout)
        self.assertEqual([json.loads(l) for l in run.logged("set_model")],
                         [{"modelId": self.NEON, "sessionId": "s1"}])
        events = run.logged("events")
        self.assertLess(events.index("session/set_model"), events.index("session/prompt"))
        self.assertLess(events.index("session/new"), events.index("session/set_model"))
        self.assertEqual(run.logged("model_at_prompt"), [self.NEON])

    def test_the_wire_selection_is_recorded_in_the_evidence(self):
        run = WorkerRun(self)
        self.assertEqual(run.status, 0, run.stderr)
        selection = run.evidence()["model_selection"]
        self.assertEqual(selection["method"], "session/set_model")
        self.assertEqual(selection["model_id"], self.NEON)
        self.assertEqual(selection["session_id"], "s1")
        self.assertEqual(selection["default_model_id"], "gemini-default")
        self.assertIn(self.NEON, selection["available_model_ids"])
        self.assertIs(selection["confirmed"], True)

    def test_an_unavailable_model_or_a_refused_selection_fails_closed_without_a_prompt(self):
        cases = [("missing-model", "model_unavailable", False), ("no-metadata", "model_unavailable", False),
                 ("set-error", "model_selection_failed", True), ("set-unknown", "model_selection_failed", True),
                 ("set-no-result", "model_selection_failed", True), ("set-bad-result", "model_selection_failed", True)]
        for models, failure, asked in cases:
            with self.subTest(models=models):
                run = WorkerRun(self, models=models)
                self.assertEqual(run.status, worker.EXIT_PROTOCOL, run.stderr)
                self.assertEqual(run.stdout, "")
                self.assertEqual(run.logged("prompt"), [])
                self.assertNotIn("session/prompt", run.logged("events"))
                self.assertEqual(bool(run.logged("set_model")), asked)
                evidence = run.evidence()
                self.assertEqual((evidence["outcome"], evidence["failure_class"]), ("error", failure))
                self.assertIsNone(evidence.get("model_selection"))


class DeadlineTests(unittest.TestCase):
    def assert_closed(self, run, status, failure):
        self.assertEqual(run.status, status, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertEqual(run.logged("prompt"), [])
        evidence = run.evidence()
        self.assertEqual((evidence["outcome"], evidence["failure_class"]), ("error", failure))

    def test_an_agent_that_stops_reading_cannot_hang_the_prompt_write(self):
        big = ("review " * 1_200_000)[:8 * 1024 * 1024] + "\n"
        try:
            run = WorkerRun(self, mode="no-read", prompt=big, timeout="3", outer_timeout=25)
        except subprocess.TimeoutExpired:
            self.fail("worker hung writing the prompt past its 3 s deadline")
        self.assertEqual(run.status, worker.EXIT_TIMEOUT, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertLess(run.elapsed, 20)
        self.assertEqual(run.evidence()["failure_class"], "timeout")
        for pid in run.logged("pid"):
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid), 0)

    def test_an_endless_unterminated_agent_line_is_refused_not_buffered(self):
        try:
            run = WorkerRun(self, mode="flood", timeout="20", outer_timeout=40)
        except subprocess.TimeoutExpired:
            self.fail("worker kept buffering an unterminated agent line")
        self.assertEqual(run.status, worker.EXIT_PROTOCOL, run.stderr)
        self.assertEqual(run.stdout, "")
        self.assertEqual(run.evidence()["failure_class"], "acp_message_too_large")
        self.assertLess(run.elapsed, 15)

    def test_nonfinite_and_nonpositive_timeouts_are_refused_before_anything_starts(self):
        for value in ("nan", "inf", "-inf", "NaN", "Infinity", "0", "-1", "1e999", "abc"):
            with self.subTest(timeout=value):
                run = WorkerRun(self, timeout=value)
                self.assertNotEqual(run.status, 0)
                self.assertEqual(run.stdout, "")
                self.assertEqual(run.logged("launcher-calls"), [])
                self.assertEqual(run.logged("prompt"), [])

    def test_the_deadline_covers_the_push_count_preflight(self):
        run = WorkerRun(self, timeout="2", bb_sleep=8, outer_timeout=30)
        self.assert_closed(run, worker.EXIT_TIMEOUT, "timeout")
        self.assertEqual(run.logged("launcher-calls"), [])
        self.assertLess(run.elapsed, 6)

    def test_the_deadline_covers_the_confinement_probe(self):
        run = WorkerRun(self, mode="probe-slow", timeout="2", outer_timeout=30)
        self.assert_closed(run, worker.EXIT_TIMEOUT, "timeout")
        self.assertLess(run.elapsed, 6)

    def test_the_deadline_covers_reading_the_prompt(self):
        # A stdin that is never written and never closed must not stall the worker.
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        try:
            run = WorkerRun(self, timeout="2", stdin=reader, outer_timeout=30)
        finally:
            os.close(reader)
        self.assert_closed(run, worker.EXIT_TIMEOUT, "timeout")
        self.assertLess(run.elapsed, 8)


if __name__ == "__main__":
    unittest.main()
