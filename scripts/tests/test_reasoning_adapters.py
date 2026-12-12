import importlib.util
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]

class ReasoningAdapters(unittest.TestCase):
    def test_governed_render_uses_selected_policy_receipt(self):
        import hashlib
        with tempfile.TemporaryDirectory() as td:
            policy = Path(td)/'alternate policy.yaml'
            policy.write_bytes((ROOT/'config/routing.yaml').read_bytes()+b'\n# selected override\n')
            body, metadata = self.renderer().render(ROOT, 'claude', policy_source=policy)
            self.assertIn(hashlib.sha256(policy.read_bytes()).hexdigest(), body)
            self.assertIn("--policy='"+str(policy.resolve())+"'", body)
            self.assertEqual(metadata['policy_hash'], hashlib.sha256(policy.read_bytes()).hexdigest())
            with self.assertRaisesRegex(ValueError, 'changed after resolution'):
                self.renderer().render(ROOT, 'claude', policy_source=policy, expected_policy_hash='0'*64)

    def copy_standalone(self, source):
        for relative in ('config/agent-instructions.md', 'config/codex-instructions.md',
                         'config/host-adapters.json', 'config/routing.yaml',
                         '.claude-plugin/plugin.json', 'scripts/sync-agent-instructions.py',
                         'scripts/sync-codex-instructions.py'):
            (source/relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT/relative, source/relative)
        (source/'skills').mkdir()

    def renderer(self):
        spec = importlib.util.spec_from_file_location('reasoning_renderer', ROOT/'scripts/sync-agent-instructions.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def check_report(self, target, host='codex', current=True):
        result = subprocess.run([
            'python3', '-I', '-B', str(ROOT/'scripts/sync-agent-instructions.py'),
            '--source', str(ROOT), '--host', host, '--file', str(target), '--check',
        ], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if current else 1, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertNotIn('private override text', result.stdout)
        report = json.loads(result.stdout)
        self.assertIs(report['current'], current)
        self.assertIs(report['behaviorally_verified'], False)
        return report

    def test_codex_override_is_independent_of_file_currency(self):
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td)
            target = profile/'AGENTS.md'
            override = profile/'AGENTS.override.md'
            body, _ = self.renderer().render(ROOT, 'codex')
            target.write_text(body.rstrip() + '\n')
            self.assertEqual(self.check_report(target)['codex_override_entry'], 'absent')
            for contents in (b'', b'private override text\xff'):
                override.write_bytes(contents)
                self.assertEqual(self.check_report(target)['codex_override_entry'], 'present')
                self.assertEqual(override.read_bytes(), contents)
            self.assertEqual(target.read_text(), body.rstrip() + '\n')
            target.write_text('outdated\n')
            report = self.check_report(target, current=False)
            self.assertEqual(report['codex_override_entry'], 'present')
            self.assertEqual(target.read_text(), 'outdated\n')

    def test_override_uses_named_profile_and_never_opens_the_entry(self):
        with tempfile.TemporaryDirectory() as td:
            profile = Path(td)
            actual = profile/'shared'
            actual.mkdir()
            body, _ = self.renderer().render(ROOT, 'codex')
            (actual/'instructions').write_text(body.rstrip() + '\n')
            (actual/'AGENTS.override.md').touch()
            target = profile/'AGENTS.md'
            target.symlink_to(actual/'instructions')
            self.assertEqual(self.check_report(target)['codex_override_entry'], 'absent')
            override = profile/'AGENTS.override.md'
            override.symlink_to(profile/'missing')
            self.assertEqual(self.check_report(target)['codex_override_entry'], 'present')
            override.unlink()
            override.mkdir()
            self.assertEqual(self.check_report(target)['codex_override_entry'], 'present')
            override.rmdir()
            if hasattr(os, 'mkfifo'):
                os.mkfifo(override)
                self.assertEqual(self.check_report(target)['codex_override_entry'], 'present')

    def test_override_lookup_uses_only_link_metadata(self):
        target = mock.Mock(spec_set=['with_name'])
        entry = mock.Mock(spec_set=['lstat'])
        target.with_name.return_value = entry
        self.assertEqual(self.renderer().codex_override_entry(target), 'present')
        target.with_name.assert_called_once_with('AGENTS.override.md')
        entry.lstat.assert_called_once_with()

    def test_override_lookup_error_stays_unknown(self):
        module = self.renderer()
        with tempfile.TemporaryDirectory() as td:
            target = Path(td)/'AGENTS.md'
            body, _ = module.render(ROOT, 'codex')
            args = ['sync', '--source', str(ROOT), '--host', 'codex',
                    '--check', '--file', str(target)]
            for error in (PermissionError, NotADirectoryError):
                for current in (True, False):
                    target.write_text(body.rstrip() + '\n' if current else 'old\n')
                    with self.subTest(error=error, current=current), \
                            mock.patch('sys.argv', args), mock.patch('builtins.print') as output, \
                            mock.patch.object(Path, 'lstat', autospec=True, side_effect=error) as lookup:
                        self.assertEqual(module.main(), int(not current))
                        lookup.assert_called_once_with(target.with_name('AGENTS.override.md'))
                        report = json.loads(output.call_args.args[0])
                        self.assertIs(report['current'], current)
                        self.assertEqual(report['codex_override_entry'], 'unknown')

    def test_override_report_is_scoped_to_codex_agents_file(self):
        with tempfile.TemporaryDirectory() as td:
            for host, name in [('claude', 'AGENTS.md'), ('codex', 'custom.md'),
                               ('codex', 'AGENTS.override.md')]:
                with self.subTest(host=host, name=name):
                    target = Path(td)/name
                    body, _ = self.renderer().render(ROOT, host)
                    target.write_text(body.rstrip() + '\n')
                    self.assertNotIn('codex_override_entry', self.check_report(target, host))

    def test_portable_policy_resolves_each_home_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as td:
            bodies = []
            for machine in ('mac', 'server'):
                home = Path(td)/machine
                source = home/'standalone install'
                self.copy_standalone(source)
                link = home/'.agents/skills/clavain'
                link.parent.mkdir(parents=True)
                link.symlink_to(source/'skills', target_is_directory=True)
                body, metadata = self.renderer().render(source, 'codex', portable_policy=True)
                bodies.append(body)
                self.assertEqual(metadata['policy_selection'], 'portable-managed-installation')
                self.assertIn('policy selection: portable-managed-installation', body)
                self.assertNotIn(str(source), body)
                policy_arg = body.split(' --policy=', 1)[1].split(' --role=', 1)[0]
                env = dict(os.environ, HOME=str(home))
                env.pop('CLAVAIN_ROUTING_POLICY', None)
                for override in (None, str(source/'config/routing.yaml')):
                    with self.subTest(machine=machine, override=override):
                        if override is not None:
                            env['CLAVAIN_ROUTING_POLICY'] = override
                        result = subprocess.run(['bash', '--noprofile', '--norc', '-c',
                                                 'printf "%s" '+policy_arg], env=env,
                                                capture_output=True, text=True, check=True)
                        self.assertEqual(Path(result.stdout).read_bytes(), (source/'config/routing.yaml').read_bytes())
                        if override is not None:
                            self.assertEqual(result.stdout, override)
            self.assertEqual(bodies[0], bodies[1])

    def test_portable_sync_is_idempotent_and_check_distinguishes_mode(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td)/'AGENTS.md'
            target.write_text('Preserved local content.\n')
            cmd = ['python3', str(ROOT/'scripts/sync-agent-instructions.py'), '--source', str(ROOT),
                   '--host', 'codex', '--file', str(target)]
            portable_cmd = cmd+['--portable-policy']
            subprocess.run(portable_cmd, capture_output=True, text=True, check=True)
            first = target.read_bytes()
            subprocess.run(portable_cmd, capture_output=True, text=True, check=True)
            self.assertEqual(first, target.read_bytes())
            self.assertTrue(first.startswith(b'Preserved local content.\n'))
            check = subprocess.run(portable_cmd+['--check'], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(check.stdout)['policy_selection'], 'portable-managed-installation')
            explicit_check = subprocess.run(cmd+['--check'], capture_output=True, text=True)
            self.assertEqual(explicit_check.returncode, 1)
            self.assertEqual(json.loads(explicit_check.stdout)['policy_selection'], 'explicit-installation')
            _, portable = self.renderer().render(ROOT, 'codex', portable_policy=True)
            _, explicit = self.renderer().render(ROOT, 'codex')
            self.assertNotEqual(portable['contract_hash'], explicit['contract_hash'])
            self.assertEqual(portable['policy_hash'], explicit['policy_hash'])

    def test_all_hosts_sync_idempotently_and_report_drift(self):
        for host in ('codex', 'claude', 'hermes', 'gemini', 'kimi', 'opencode', 'cursor', 'vscode', 'skaffen'):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as td:
                target = Path(td) / 'instructions.md'
                target.write_text('Local personality and user choices.\n')
                cmd = ['python3', str(ROOT/'scripts/sync-agent-instructions.py'), '--source', str(ROOT), '--host', host, '--file', str(target)]
                first = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(first.returncode, 0, first.stderr)
                before = target.read_bytes()
                self.assertTrue(before.startswith(b'Local personality and user choices.\n'))
                self.assertIn(b'frontier', before)
                self.assertIn(str(ROOT/'config/routing.yaml').encode(), before)
                self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
                self.assertEqual(before, target.read_bytes())
                doctor = subprocess.run(cmd+['--check'], capture_output=True, text=True)
                receipt = json.loads(doctor.stdout)
                self.assertEqual(doctor.returncode, 0, doctor.stderr)
                self.assertFalse(receipt['behaviorally_verified'])
                target.write_bytes(before.replace(b'frontier', b'cheap', 1))
                self.assertNotEqual(subprocess.run(cmd+['--check'], capture_output=True).returncode, 0)

    def test_hermes_blocks_parent_inheritance(self):
        spec = importlib.util.spec_from_file_location('clavain_hermes', ROOT/'adapters/hermes/__init__.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.before_tool('delegate_task', {})['action'], 'block')
        self.assertIsNone(module.before_tool('read_file', {}))
        context = module.inject_context(model='parent-personality')
        self.assertIn('does not change', context['context'])

    def test_kimi_migrates_legacy_block_without_duplicate_contract(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td)/'AGENTS.md'
            target.write_text('Personality\n<!-- BEGIN CLAVAIN KIMI TOOL MAP -->\nold agent inheritance\n<!-- END CLAVAIN KIMI TOOL MAP -->\nLocal rules\n')
            result = subprocess.run(['python3',str(ROOT/'scripts/sync-agent-instructions.py'),'--source',str(ROOT),'--host','kimi','--file',str(target)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertNotIn('old agent inheritance',target.read_text())
            self.assertTrue(target.read_text().endswith('Local rules\n'))

    def test_standalone_install_with_spaces_and_policy_drift(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td)/'standalone install'
            for relative in ('config/agent-instructions.md','config/codex-instructions.md','config/host-adapters.json','config/routing.yaml','.claude-plugin/plugin.json','scripts/sync-agent-instructions.py','scripts/sync-codex-instructions.py'):
                (source/relative).parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(ROOT/relative,source/relative)
            target = Path(td)/'AGENTS.md'
            cmd=['python3',str(source/'scripts/sync-agent-instructions.py'),'--source',str(source),'--host','codex','--file',str(target)]
            result=subprocess.run(cmd,cwd=td,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("--policy='"+str(source.resolve()),target.read_text())
            self.assertEqual(subprocess.run(cmd+['--check'],capture_output=True).returncode,0)
            policy=source/'config/routing.yaml'
            policy.write_text(policy.read_text()+'\n# new installation revision\n')
            self.assertNotEqual(subprocess.run(cmd+['--check'],capture_output=True).returncode,0)

if __name__ == '__main__': unittest.main()
