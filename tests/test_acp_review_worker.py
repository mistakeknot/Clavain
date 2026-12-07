"""Offline unit tests for scripts/acp-review-worker.py (engine "acp", crosslab-neon).

No network, model, bb thread or agy process: the worker's decision functions are
imported directly, and the one subprocess used is a throwaway fake `bb`.
"""
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "acp-review-worker.py"
spec = importlib.util.spec_from_file_location("acp_review_worker", SCRIPT)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)

PROJECT = "/work/repo"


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


if __name__ == "__main__":
    unittest.main()
