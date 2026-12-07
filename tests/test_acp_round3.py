"""Offline checks for the final ACP fix round."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1] / 'scripts'
def module(name, file):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result
w = module('worker3', 'acp-review-worker.py')
r = module('route3', 'acp-route.py')

class FinalRound(unittest.TestCase):
    def test_output_operand_and_terminated_option_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            os.symlink('/tmp/outside', d+'/-link')
            self.assertEqual(w.command_allowed('cat -- -link', d), (False,'symlink-absolute'))
            self.assertEqual(w.command_allowed('uniq input 42', d), (False,'uniq-output'))

    def test_wrong_session_ack_never_prompts(self):
        session = w.Session.__new__(w.Session)
        calls = []
        def request(method, *a, **kw):
            calls.append(method)
            return {'sessionId':'wrong', 'currentModelId':w.MODEL}
        session.request = request
        with self.assertRaises(w.Refusal):
            session.select_model({'models':{'availableModels':[{'modelId':w.MODEL}]}}, 'expected')
        self.assertEqual(calls, ['session/set_model'])

    def test_pins_alone_do_not_approve_network(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {}
            for name in ('agy','bb','bwrap'):
                p = Path(d)/name
                p.write_text(name)
                paths[name] = w.binary_identity(str(p))
            info = {key:value for name in ('agy','bwrap') for key,value in ((name,paths[name]['path']),(name+'_sha256',paths[name]['sha256']))}
            evidence = {'bb':paths['bb'], 'confinement_binaries':info, 'session_binaries':info}
            pins = Path(d)/'pins.json'
            values = {'schema_version':1,'binaries':paths}
            with patch.dict(os.environ, {'CLAVAIN_ACP_RUNTIME_PINS':str(pins)}):
                pins.write_text(json.dumps(values))
                self.assertFalse(w.runtime_recognized(evidence))
                values['network_scope_ruling'] = {'ruling_id':'fixture-only','scope':'host-shared-network'}
                pins.write_text(json.dumps(values))
                self.assertTrue(w.runtime_recognized(evidence))

    def test_route_requires_resolver_fields_and_exhaustion(self):
        neon = {'profile_ref':'crosslab-neon','profile':{'backend':'acp','model':'gemini-4-neon'}}
        sol = {'profile_ref':'crosslab-sol','profile':{'backend':'codex','model':'sol'}}
        route = {'decision_context':{'reasons':[],'rationale':'fixture'},'profile_ref':sol['profile_ref'],'profile':sol['profile'],'fallback_chain':[neon]}
        done = subprocess.CompletedProcess([],0,json.dumps(route).encode(),b'')
        data = {'route':route,'candidate':neon,'selected':'crosslab-neon','walk':[]}
        with patch.object(r.subprocess,'run',return_value=done):
            self.assertFalse(r.verify(data,'policy','producer'))
            data['walk'] = [{'profile_ref':'crosslab-sol','failure_class':'quota_exhausted'}]
            self.assertTrue(r.verify(data,'policy','producer'))
            data['route'] = {'policy_hash':'f'*64}
            with self.assertRaises(KeyError):
                r.verify(data,'policy','producer')

    def test_stalled_stdout_is_bounded(self):
        readfd, writefd = os.pipe()
        try:
            started = time.monotonic()
            with self.assertRaises(w.Refusal) as error:
                w.emit_review('x'*1048576, started+0.1, writefd)
            self.assertEqual(error.exception.status,124)
            self.assertLess(time.monotonic()-started,1)
        finally:
            os.close(readfd)
            os.close(writefd)

    def test_worker_cleanup_survives_close_failure(self):
        # Run through the real worker lifecycle with an offline fake session;
        # a failed close cannot skip staging or failure evidence.
        import argparse
        with tempfile.TemporaryDirectory() as d:
            launcher = Path(d)/'launcher'
            launcher.write_text('fixture')
            launcher.chmod(0o700)
            evidence = Path(d)/'evidence.json'
            args = argparse.Namespace(timeout=2, model=w.MODEL, launcher=str(launcher), project=d,
                attempt_id='fixture', diff_sha256='0'*64,evidence=str(evidence))
            class Session:
                model_selection = {}; prompt_session_id='s'; approved=denied=0
                closes=0
                def __init__(self,*a): pass
                def review(self,prompt): return 'Findings: none\n\nVERDICT: PASS\n','end_turn'
                def close(self):
                    Session.closes += 1
                    raise w.Refusal(73,'teardown_failed','fixture close failed')
            stage = w.Staging()
            with patch.dict(os.environ,{'BB_THREAD_ID':'fixture'}), \
                 patch.object(w,'Staging',return_value=stage), \
                 patch.object(w,'read_prompt',return_value=b'fixture'), \
                 patch.object(w,'verify_diff_block',return_value=1), \
                 patch.object(w,'push_counts',return_value={}), \
                 patch.object(w,'require_quiet'), patch.object(w,'credential_env_names',return_value=[]), \
                 patch.object(w,'probe_confinement',return_value={}), patch.object(w,'Session',Session), \
                 patch.object(w,'pinned_runtime_path',return_value='/bin/true'):
                status,_ = w.run(args)
            self.assertEqual(status,73)
            self.assertEqual(Session.closes,1)
            self.assertFalse(Path(stage.root).exists())
            self.assertEqual(json.loads(evidence.read_text())['failure_class'],'teardown_failed')

class WorkerOutputDeadline(unittest.TestCase):
    def test_stalled_consumer_times_out_real_worker_with_failure_evidence(self):
        spec = importlib.util.spec_from_file_location('offline_worker_helper', Path(__file__).with_name('test_acp_review_worker.py'))
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        def stalled(command, **kwargs):
            proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=kwargs['env'])
            try:
                proc.stdin.write(kwargs['input'])
                proc.stdin.close()
                proc.wait(timeout=6)
                out, err = proc.stdout.read(), proc.stderr.read()
                return subprocess.CompletedProcess(command, proc.returncode, out, err)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                proc.stderr.close()
        with patch.object(helper.subprocess, 'run', side_effect=stalled):
            run = helper.WorkerRun(self, mode='large-review', timeout='2')
        self.assertEqual(run.proc.returncode,124)
        self.assertGreater(len(run.proc.stdout),0)
        self.assertEqual(run.evidence()['failure_class'],'timeout')
        self.assertFalse(list(run.tmp.glob('clavain-acp-stage.*')))

    def test_stderr_capture_is_capped(self):
        spec = importlib.util.spec_from_file_location('stderr_worker_helper', Path(__file__).with_name('test_acp_review_worker.py'))
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        run = helper.WorkerRun(self, mode='stderr-flood', timeout='3')
        self.assertEqual(run.proc.returncode,73)
        self.assertEqual(run.evidence()['failure_class'],'stderr_too_large')
        self.assertLess(len(run.proc.stderr),4096)

    def test_evidence_fsync_is_under_main_deadline(self):
        with tempfile.TemporaryDirectory() as d:
            def fake_run(args):
                w.write_evidence(str(Path(d)/'evidence'), {'outcome':'ok'})
                return 0,None
            started = time.monotonic()
            with patch.object(w, 'run', side_effect=fake_run), patch.object(w.os, 'fsync', side_effect=lambda fd: time.sleep(3)):
                status = w.main(['--project',d,'--launcher','fixture','--evidence',str(Path(d)/'evidence'),
                                 '--attempt-id','fixture','--diff-sha256','0'*64,'--timeout','0.1'])
            self.assertEqual(status,124)
            self.assertLess(time.monotonic()-started,1)

if __name__ == '__main__': unittest.main()
