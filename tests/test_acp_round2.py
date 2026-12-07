"""Offline regressions for the second ACP review round."""
import importlib.util
from pathlib import Path
import tempfile
import os
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('acp_worker', Path(__file__).parents[1] / 'scripts/acp-review-worker.py')
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)

class RoundTwo(unittest.TestCase):
    def test_attached_file_option_checks_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            os.symlink('/tmp/private', d + '/escape')
            self.assertEqual(w.command_allowed('grep -fescape file', d), (False, 'symlink-absolute'))

    def test_permission_wrong_tool_kind(self):
        p = {'sessionId':'s', 'toolCall':{'kind':'edit','rawInput':{'command':'ls'}},
             'options':[{'kind':'allow_once','optionId':'yes'},{'kind':'reject_once','optionId':'no'}]}
        self.assertFalse(w.permission_outcome(p, '/project')[1])

    def test_model_ack_rejects_default(self):
        with self.assertRaises(w.Refusal):
            w.validate_model_state({'currentModelId':'other'})

    def test_teardown_failure_refuses_helper_success(self):
        with patch.object(w, 'teardown', return_value=False):
            with self.assertRaises(w.Refusal):
                w.run_helper(['/bin/true'], time.monotonic()+2, 2)

    def test_teardown_failure_refuses_session_success(self):
        s = w.Session.__new__(w.Session)
        class P:
            stdin = stdout = None
        s.proc = P()
        with patch.object(w, 'teardown', return_value=False):
            with self.assertRaises(w.Refusal):
                s.close()

class Additional(unittest.TestCase):
    def test_success_looking_default_ack_refused_before_prompt(self):
        session = w.Session.__new__(w.Session)
        session.request = lambda *a, **kw: {"currentModelId": "default"}
        with self.assertRaises(w.Refusal):
            session.select_model({"models":{"currentModelId":"default", "availableModels":[{"modelId":w.MODEL}]}}, "s")

    def test_model_state_update_contradiction_is_refused(self):
        session = w.Session.__new__(w.Session)
        session.selected_sid = "s"
        with self.assertRaises(w.Refusal):
            session.handle({"method":"session/update", "params":{"sessionId":"s", "update":{"sessionUpdate":"current_model_update", "currentModelId":"default"}}})

    def test_wrong_session_permission_is_cancelled(self):
        session = w.Session.__new__(w.Session)
        session.turn_sid = "s"
        session.approved = session.denied = 0
        replies = []
        session.send = replies.append
        session.handle({"method":"session/request_permission", "id":5, "params":{"sessionId":"other", "toolCall":{"kind":"execute", "rawInput":{"command":"ls"}}}})
        self.assertEqual(replies[0]["result"]["outcome"]["outcome"], "cancelled")
        self.assertEqual(session.approved, 0)

    def test_runtime_pins_require_probe_session_and_live_binary_hashes(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for name in ("agy", "bwrap", "bb"):
                p = Path(d)/name
                p.write_text(name)
                paths[name] = w.binary_identity(str(p))
            info = {key: value for name in ("agy", "bwrap") for key, value in ((name, paths[name]["path"]), (name+"_sha256", paths[name]["sha256"]))}
            evidence = {"bb":paths["bb"], "confinement_binaries":info, "session_binaries":dict(info)}
            self.assertFalse(w.runtime_recognized(evidence, []))
            self.assertTrue(w.runtime_recognized(evidence, [paths]))
            evidence["session_binaries"]["agy_sha256"] = "0"*64
            self.assertFalse(w.runtime_recognized(evidence, [paths]))

    def test_continuously_writing_orphan_does_not_extend_deadline(self):
        w.become_subreaper()
        started = time.monotonic()
        code = "import os; p=os.fork(); os._exit(0) if p else None;\nwhile True: os.write(1,b'x'*65536)"
        import sys, subprocess
        with patch.object(w, "TERM_GRACE", 0.2), patch.object(w, "KILL_GRACE", 0.2):
            try:
                w.run_helper([sys.executable, "-c", code], started+0.3, 0.3)
            except subprocess.TimeoutExpired:
                pass
        self.assertLess(time.monotonic()-started, 3)

class PinFileAndPositiveState(unittest.TestCase):
    def test_operator_pin_file_and_mismatch(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for name in ("agy", "bwrap", "bb"):
                file = Path(d)/name
                file.write_text("fixture-"+name)
                paths[name] = w.binary_identity(str(file))
            info = {key:value for name in ("agy", "bwrap") for key,value in ((name,paths[name]["path"]),(name+"_sha256",paths[name]["sha256"]))}
            evidence = {"bb":paths["bb"], "confinement_binaries":info, "session_binaries":dict(info)}
            pinfile = Path(d)/"pins.json"
            with patch.dict(os.environ, {"CLAVAIN_ACP_RUNTIME_PINS":str(pinfile)}):
                self.assertFalse(w.runtime_recognized(evidence))
                pinfile.write_text(json.dumps({"schema_version":1, "network_scope_ruling":{"ruling_id":"fixture-only","scope":"host-shared-network"}, "binaries":paths}))
                self.assertTrue(w.runtime_recognized(evidence))
                self.assertEqual(w.pinned_runtime_path("bb"), paths["bb"]["path"])
                evidence["runtime_overrides"] = ["CLAVAIN_ACP_AGY"]
                self.assertFalse(w.runtime_recognized(evidence))
                evidence["runtime_overrides"] = []
                pinfile.write_text(json.dumps({"schema_version":1, "diagnostic":True, "binaries":paths}))
                self.assertFalse(w.runtime_recognized(evidence))
                pinfile.write_text(json.dumps({"schema_version":1, "network_scope_ruling":{"ruling_id":"fixture-only","scope":"host-shared-network"}, "binaries":paths}))
                (Path(d)/"agy").write_text("changed")
                self.assertFalse(w.runtime_recognized(evidence))

    def test_empty_unparseable_or_default_ack_is_not_confirmation(self):
        models = {"models":{"currentModelId":"default", "availableModels":[{"modelId":w.MODEL}]}}
        for ack in ({}, {"model":{}}, {"modelId":None}, {"currentModelId":"default"}):
            with self.subTest(ack=ack):
                session = w.Session.__new__(w.Session)
                session.request = lambda *a, **kw: ack
                with self.assertRaises(w.Refusal):
                    session.select_model(models, "s")
        for ack in ({"currentModelId":w.MODEL}, {"modelId":w.MODEL}):
            session = w.Session.__new__(w.Session)
            session.request = lambda *a, **kw: ack
            session.select_model(models, "s")
            self.assertTrue(session.model_selection["confirmed"])

if __name__ == '__main__': unittest.main()
