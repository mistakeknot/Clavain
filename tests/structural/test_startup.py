"""Startup is bounded evidence, never maintenance or acceptance authority."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import fcntl
import hashlib
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/startup.py'


ALLOWED_ENV = ('PATH', 'LANG', 'LC_ALL')


def scrub_environ(environ, home):
    """The only environment a test or its subprocesses may see.

    Built from an allow-list so an inherited credential can neither reach a
    subprocess nor be printed in a failure message (pytest shows env dicts).
    Tests add anything else they need explicitly.
    """
    kept = {k: environ[k] for k in ALLOWED_ENV if k in environ}
    kept.setdefault('LANG', 'C.UTF-8'); kept.setdefault('LC_ALL', 'C.UTF-8')
    kept['HOME'] = str(home); kept['TMPDIR'] = str(home)
    return kept


@pytest.fixture(autouse=True)
def _minimal_environment(tmp_path, monkeypatch):
    home = tmp_path / 'envhome'; home.mkdir()
    wanted = scrub_environ(os.environ, home)
    for key in list(os.environ):
        if key not in wanted:
            monkeypatch.delenv(key)
    for key, value in wanted.items():
        monkeypatch.setenv(key, value)


@pytest.fixture(autouse=True)
def _no_ambient_git_above_tmp(tmp_path):
    # startup.py refuses state dirs under ANY git worktree (real behavior, kept).
    # A stray `.git` in an ancestor of tmp_path (e.g. /tmp/.git left by another
    # process) turns ~20 unrelated tests red with an opaque error. Fail loudly
    # and name the cause; do not skip, so the coverage is never silently lost.
    stray = [str(p/'.git') for p in [tmp_path, *tmp_path.parents] if (p/'.git').exists()]
    assert not stray, f'environment: ambient git dir above tmp_path breaks isolation: {stray}'


def test_archive_ledger_preserves_bytes_and_hash(tmp_path):
    project = tmp_path/'project'; project.mkdir()
    state = tmp_path/'state'
    assert invoke(project, state, extra=('--telemetry',)).returncode == 0
    before = (state/'hook-health.jsonl').read_bytes()
    result = invoke(project, state, 'refresh', extra=('--archive-ledger',))
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)['ledger_archive']
    archived = state/receipt['path']
    assert archived.read_bytes() == before
    assert receipt['sha256'] == hashlib.sha256(before).hexdigest()
    assert receipt['size_bytes'] == len(before)
    assert not (state/'hook-health.jsonl').exists()
    assert invoke(project, state, extra=('--telemetry',)).returncode == 0
    assert archived.read_bytes() == before
    assert len((state/'hook-health.jsonl').read_text().splitlines()) == 1
    assert invoke(project, state, 'refresh', extra=('--archive-ledger',)).returncode == 0
    assert archived.read_bytes() == before


def test_archive_is_explicit_and_empty_state_is_safe(tmp_path):
    project = tmp_path/'project'; project.mkdir(); state = tmp_path/'state'
    assert invoke(project, state, extra=('--archive-ledger',)).returncode != 0
    result = invoke(project, state, 'refresh', extra=('--archive-ledger',))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['ledger_archive']['status'] == 'absent'


def test_archive_detects_unlocked_legacy_append(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from contextlib import contextmanager
    spec=importlib.util.spec_from_file_location('archive_startup',SCRIPT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    path=tmp_path/'hook-health.jsonl';path.write_bytes(b'original\n');path.chmod(0o600)
    @contextmanager
    def lock(*args,**kwargs):yield tmp_path
    monkeypatch.setattr(module,'ledger_lock',lock)
    fsync=module.os.fsync
    def append(fd):
        with path.open('ab') as stream:stream.write(b'legacy writer\n')
        fsync(fd)
    monkeypatch.setattr(module.os,'fsync',append)
    with pytest.raises(ValueError,match='changed during archival'):
        module.archive_ledger(SimpleNamespace())
    assert path.read_bytes()==b'original\nlegacy writer\n'
    assert not list(tmp_path.glob('hook-health-archive-*'))


def test_lock_contention_does_not_block_startup(tmp_path):
    project = tmp_path/'project'; project.mkdir(); state = tmp_path/'state'; state.mkdir(mode=0o700)
    # Interpreter start-up dominates and varies with host load, so bound what the
    # held lock adds (the supervisor waits 0.1 s for it) over an uncontended run
    # of the same command in a separate state dir, not the absolute wall time.
    quiet = tmp_path/'quiet'; quiet.mkdir(mode=0o700)
    lock = state/'hook-health.lock'
    lock.touch(mode=0o600)
    # Interleave samples and compare minima: a single sample is dominated by
    # scheduler noise on a loaded host, the minimum is not. The bound is unchanged.
    quiet_times, held_times = [], []
    for _ in range(3):
        start = time.monotonic()
        quiet_result = invoke(project, quiet, extra=('--telemetry',))
        quiet_times.append(time.monotonic()-start)
        assert quiet_result.returncode == 0
        with lock.open('rb') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            start = time.monotonic()
            result = invoke(project, state, extra=('--telemetry',))
            held_times.append(time.monotonic()-start)
        assert result.returncode == 0
    assert min(held_times) < min(quiet_times)+1
    assert 'telemetry unavailable' in result.stdout
    assert len(result.stdout.encode()) <= 10000
    assert not (state/'hook-health.jsonl').exists()


@pytest.mark.parametrize('name', ['hook-health.lock', 'hook-health.jsonl'])
def test_archive_refuses_links(tmp_path, name):
    project = tmp_path/'project'; project.mkdir(); state = tmp_path/'state'; state.mkdir(mode=0o700)
    victim = tmp_path/'victim'; victim.write_text('untouched'); victim.chmod(0o600)
    (state/name).symlink_to(victim)
    result = invoke(project, state, 'refresh', extra=('--archive-ledger',))
    assert result.returncode != 0
    assert victim.read_text() == 'untouched'


def test_archival_preserves_concurrent_successful_appends(tmp_path):
    project = tmp_path/'project'; project.mkdir(); state = tmp_path/'state'
    processes = []
    for index in range(16):
        processes.append(subprocess.Popen([sys.executable, str(SCRIPT), 'render', '--project', str(project),
            '--state-dir', str(state), '--telemetry'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        processes[-1].stdin.write(json.dumps({'session_id':str(index)})); processes[-1].stdin.close(); processes[-1].stdin = None
        if index % 4 == 0:
            result = invoke(project, state, 'refresh', extra=('--archive-ledger',))
            assert result.returncode == 0, result.stdout + result.stderr
    successful = set()
    for index, process in enumerate(processes):
        out, err = process.communicate(timeout=10)
        assert process.returncode == 0, err
        if 'telemetry unavailable' not in out:
            successful.add(str(index))
    rows = []
    for path in [*state.glob('hook-health-archive-*.jsonl'), state/'hook-health.jsonl']:
        if path.exists(): rows.extend(json.loads(line) for line in path.read_text().splitlines())
    assert successful
    assert {row['session_id'] for row in rows} == successful
    assert len(rows) == len(successful)


def invoke(project, state, operation='render', payload=None, extra=()):
    return subprocess.run([sys.executable, str(SCRIPT), operation, '--project', str(project),
                           '--state-dir', str(state), '--source', str(ROOT), *extra],
                          input=json.dumps(payload or {}), text=True, capture_output=True)


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_cold_render_is_unknown_and_does_not_write(tmp_path):
    project = tmp_path / 'project'; project.mkdir()
    state = tmp_path / 'private'
    before = tree(project)
    r = invoke(project, state)
    assert r.returncode == 0, r.stderr
    context = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
    assert 'unknown' in context
    assert tree(project) == before
    assert not state.exists(), 'render cannot initialize snapshot state'


def test_preserves_inflight_and_dirty_work(tmp_path):
    project = tmp_path / 'project'; project.mkdir()
    scratch = project / '.clavain/scratch'; scratch.mkdir(parents=True)
    (scratch / 'inflight-agents.json').write_text(json.dumps({'agents':[{'id':'agent-1','task':'review architecture'}]}))
    (project / 'dirty.txt').write_text('unrelated work')
    before = tree(project)
    r = invoke(project, tmp_path / 'state', payload={'source':'compact'})
    assert r.returncode == 0, r.stderr
    assert 'review architecture' in r.stdout
    assert tree(project) == before
    assert 'MANDATORY' not in r.stdout


def test_serialized_budget_preserves_task_blocker_and_ownership(tmp_path):
    project = tmp_path / 'project'; project.mkdir()
    (project / '.beads').mkdir()
    (project / '.beads/issues.jsonl').write_text(json.dumps({'id':'task-1','status':'in_progress','assignee':'owner-1','title':'Fix startup','notes':'blocked by review ' + '🚀"\\\n'*20000})+'\n')
    r = invoke(project, tmp_path / 'state')
    assert r.returncode == 0, r.stderr
    assert len(r.stdout.encode()) <= 10000
    assert all(s in r.stdout for s in ['task-1','owner-1','blocked by review'])


def test_refresh_then_stale_is_not_healthy(tmp_path):
    project = tmp_path / 'project'; project.mkdir()
    state = tmp_path / 'state'
    r = invoke(project, state, 'refresh')
    assert r.returncode == 0, r.stderr
    r = invoke(project, state)
    assert 'fresh' in r.stdout
    snapshot = next(state.glob('snapshot-*.json'))
    data = json.loads(snapshot.read_text()); data['created_at'] = 0
    snapshot.write_text(json.dumps(data))
    r = invoke(project, state)
    assert 'stale' in r.stdout
    assert 'healthy' not in r.stdout


@pytest.mark.parametrize('content',['{bad','[]','null','{"schema_version":999}'])
def test_malformed_snapshot_is_unknown(tmp_path, content):
    project = tmp_path / 'project'; project.mkdir(); state = tmp_path / 'state'
    assert invoke(project, state, 'refresh').returncode == 0
    next(state.glob('snapshot-*.json')).write_text(content)
    r = invoke(project, state)
    assert r.returncode == 0
    assert 'unknown' in r.stdout


def test_project_identity_prevents_cross_scope_reuse(tmp_path):
    a = tmp_path / 'a'; a.mkdir(); b = tmp_path / 'b'; b.mkdir(); state = tmp_path / 'state'
    assert invoke(a, state, 'refresh').returncode == 0
    assert 'unknown' in invoke(b, state).stdout


def test_telemetry_failure_is_visible_and_output_valid(tmp_path):
    project = tmp_path / 'project'; project.mkdir(); state = tmp_path / 'state'
    state.write_text('not a directory')
    r = invoke(project, state, extra=('--telemetry',))
    assert r.returncode == 0
    assert 'telemetry unavailable' in r.stdout
    assert len(r.stdout.encode()) <= 10000


def test_telemetry_in_worktree_is_refused(tmp_path):
    project = tmp_path / 'project'; project.mkdir()
    r = invoke(project, project / '.private', extra=('--telemetry',))
    assert r.returncode == 0
    assert 'telemetry unavailable' in r.stdout
    assert not (project / '.private').exists()


@pytest.mark.parametrize('kind',['missing','cycle','version'])
def test_doctor_rejects_broken_selected_installation(tmp_path, kind):
    root = tmp_path / 'selected'
    if kind == 'cycle':
        root.symlink_to(tmp_path/'other'); (tmp_path/'other').symlink_to(root)
    elif kind == 'version':
        (root/'.claude-plugin').mkdir(parents=True)
        (root/'.claude-plugin/plugin.json').write_text('{"version":"wrong"}')
    manifest = tmp_path / 'installed.json'
    manifest.write_text(json.dumps({'plugins':{'clavain@interagency-marketplace':[{'installPath':str(root),'version':'0.6.314'}]}}))
    r = invoke(tmp_path, tmp_path/'state', 'doctor', extra=('--installed-manifest',str(manifest)))
    assert r.returncode != 0
    data = json.loads(r.stdout)
    assert data['installation']['status'] != 'ok'


def test_hook_does_not_execute_mutating_dependencies(tmp_path):
    project = tmp_path/'project'; project.mkdir(); fake = tmp_path/'bin'; fake.mkdir()
    for tool in ['bd','ic','curl','ockham','find']:
        p = fake/tool; p.write_text('#!/bin/sh\necho invoked >> "$PROBE_LOG"\nexit 1\n'); p.chmod(0o755)
    env = dict(os.environ, PATH=str(fake)+os.pathsep+os.environ['PATH'],
               PROBE_LOG=str(tmp_path/'calls'), HOME=str(tmp_path/'home'),
               CLAVAIN_STARTUP_STATE_DIR=str(tmp_path/'private'))
    r = subprocess.run(['bash',str(ROOT/'hooks/session-start.sh')], cwd=project, env=env,
                       input='{}',text=True,capture_output=True)
    assert r.returncode == 0
    assert not (tmp_path/'calls').exists()
    assert tree(project) == {}
    assert len(r.stdout.encode()) <= 10000


def test_instruction_contract_is_never_dropped(tmp_path):
    project=tmp_path/'project'; project.mkdir(); (project/'.beads').mkdir()
    rows=[{'id':f'task-{n}','status':'blocked','title':'🚀'*180,'notes':'x'*500} for n in range(20)]
    (project/'.beads/issues.jsonl').write_text('\n'.join(map(json.dumps,rows)))
    r=invoke(project,tmp_path/'state',extra=('--instruction-file',str(tmp_path/'absent')))
    assert len(r.stdout.encode())<=10000
    context=json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
    assert 'Sylveste operating contract' in context
    assert 'task-0' in context


def test_existing_contract_not_duplicated(tmp_path):
    instruction=tmp_path/'CLAUDE.md'
    r=subprocess.run([sys.executable,str(ROOT/'scripts/sync-agent-instructions.py'),'--source',str(ROOT),'--host','claude','--portable-policy','--render'],capture_output=True,text=True,check=True)
    instruction.write_text(r.stdout)
    out=invoke(tmp_path,tmp_path/'state',extra=('--instruction-file',str(instruction)))
    assert 'Sylveste operating contract' not in out.stdout
    assert 'current' in out.stdout


def test_configuration_change_invalidates_snapshot(tmp_path):
    project=tmp_path/'project'; project.mkdir(); state=tmp_path/'state'; instruction=tmp_path/'CLAUDE.md'
    instruction.write_text('baseline')
    extra=('--instruction-file',str(instruction))
    assert invoke(project,state,'refresh',extra=extra).returncode==0
    instruction.write_text('changed')
    assert 'stale' in invoke(project,state,extra=extra).stdout


def test_explicit_audit_refresh_retains_stale_findings(tmp_path):
    project=tmp_path/'project'; project.mkdir(); state=tmp_path/'state'
    audit=tmp_path/'audit.sh'
    audit.write_text('#!/bin/sh\nprintf \'%s\\n\' \'{"findings":[{"bead_id":"blocked-1","message":"receipt missing","action":"collect fresh evidence"}]}\'\nexit 1\n')
    assert invoke(project,state,'refresh',extra=('--runtime-audit',str(audit))).returncode==0
    snap=next(state.glob('snapshot-*')); data=json.loads(snap.read_text());data['created_at']=0;snap.write_text(json.dumps(data))
    result=invoke(project,state)
    assert 'receipt missing' in result.stdout and 'stale' in result.stdout
    assert 'collect fresh evidence' in result.stdout


def test_owners_survive_many_large_tasks(tmp_path):
    project=tmp_path/'project';project.mkdir();(project/'.beads').mkdir()
    (project/'.beads/issues.jsonl').write_text('\n'.join(json.dumps({'id':f'task-{n}','status':'blocked','assignee':f'owner-{n}','notes':'🚀'*500}) for n in range(6)))
    scratch=project/'.clavain/scratch';scratch.mkdir(parents=True)
    (scratch/'inflight-agents.json').write_text(json.dumps({'agents':[{'id':f'agent-{n}','task':'x'*500} for n in range(6)]}))
    r=invoke(project,tmp_path/'state',extra=('--instruction-file',str(tmp_path/'absent')))
    assert len(r.stdout.encode())<=10000
    assert 'Sylveste operating contract' in r.stdout
    assert all(f'agent-{n}' in r.stdout and f'task-{n}' in r.stdout for n in range(6))


def test_missing_renderer_has_visible_fallback(tmp_path):
    hooks=tmp_path/'hooks';hooks.mkdir()
    hook=hooks/'session-start.sh';hook.write_bytes((ROOT/'hooks/session-start.sh').read_bytes())
    r=subprocess.run(['bash',str(hook)],input='{}',capture_output=True,text=True)
    assert r.returncode==0
    assert 'renderer unavailable' in json.loads(r.stdout)['hookSpecificOutput']['additionalContext']


def test_session_join_is_visible_without_environment_writes(tmp_path):
    r=invoke(tmp_path,tmp_path/'state',payload={'session_id':'native-123'})
    assert 'DISPATCH_SESSION_ID=native-123' in r.stdout


def test_renderer_finishes_before_first_turn():
    hooks=json.loads((ROOT/'hooks/hooks.json').read_text())['hooks']['SessionStart']
    start=next(h for group in hooks for h in group['hooks'] if h['command'].endswith('/session-start.sh'))
    assert not start.get('async',False), 'authority and task context must arrive before first turn'


def test_telemetry_failure_large_findings_never_lie_about_contract(tmp_path):
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state'
    assert invoke(project,state,'refresh').returncode==0
    snap=next(state.glob('snapshot-*'));data=json.loads(snap.read_text())
    data['runtime_audit']={'result':{'findings':[{'bead_id':'blocked','message':'🚀'*240,'action':'🚀'*240} for _ in range(3)]}}
    snap.write_text(json.dumps(data));(state/'hook-health.jsonl').write_text('');(state/'hook-health.jsonl').chmod(0o644)
    r=invoke(project,state,extra=('--telemetry','--instruction-file',str(tmp_path/'absent')))
    assert 'telemetry unavailable' in r.stdout
    assert 'Sylveste operating contract' in r.stdout
    assert len(r.stdout.encode())<=10000


def test_symlinked_state_directory_is_refused(tmp_path):
    project=tmp_path/'project';project.mkdir();target=tmp_path/'target';target.mkdir(mode=0o700)
    link=tmp_path/'link';link.symlink_to(target,target_is_directory=True)
    r=invoke(project,link,extra=('--telemetry',))
    assert 'telemetry unavailable' in r.stdout
    assert list(target.iterdir())==[]


def test_missing_task_id_does_not_match_missing_current_bead(tmp_path):
    project=tmp_path/'project';project.mkdir();(project/'.beads').mkdir()
    (project/'.beads/issues.jsonl').write_text('{"status":"closed","title":"should not appear"}\n')
    assert 'should not appear' not in invoke(project,tmp_path/'state').stdout


def test_impossible_contract_budget_reports_actual_final_selection():
    spec=importlib.util.spec_from_file_location('startup_test',SCRIPT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    sections=[('boundaries','Preserve authority'),('status','placeholder'),('contract','🚀'*10000)]
    for extra in [[],[('telemetry','telemetry unavailable')]]:
        out,dropped,status=module.finish_context(extra+sections,'fresh','injected')
        assert 'Instruction contract: injected' not in out
        assert 'NOT injected' in out
        assert 'contract' in dropped
        assert len(out.encode())<=10000


def test_native_ledger_preserves_unknown_identity(tmp_path):
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state'
    r=invoke(project,state,payload={'session_id':'session-1'},extra=('--telemetry',))
    assert r.returncode==0
    row=json.loads((state/'hook-health.jsonl').read_text())
    assert row['session_id']=='session-1'
    assert row['model'] is None and row['effort'] is None
    assert row['serialized_bytes']==len(r.stdout.encode())
    assert row['injected_bytes']==len(json.loads(r.stdout)['hookSpecificOutput']['additionalContext'].encode())


def test_doctor_requires_observation_after_refresh(tmp_path):
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state'
    assert invoke(project,state,'refresh').returncode==0
    row={'timestamp':0,'status':'ok','serialized_bytes':1,'duration_ms':1,'context_identity':{'project_scope':str(project.resolve())}}
    (state/'hook-health.jsonl').write_text(json.dumps(row)+'\n')
    r=invoke(project,state,'doctor')
    assert json.loads(r.stdout)['ledger_status']=='unknown'


def test_doctor_reads_recent_events_from_large_private_ledger(tmp_path):
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state'
    assert invoke(project,state,'refresh').returncode==0
    assert invoke(project,state,payload={'session_id':'recent'},extra=('--telemetry',)).returncode==0
    ledger=state/'hook-health.jsonl';recent=ledger.read_bytes()
    ledger.write_bytes((json.dumps({'padding':'x'*512})+'\n').encode()*35000 + recent)
    assert ledger.stat().st_size>16*1024*1024
    result=json.loads(invoke(project,state,'doctor').stdout)
    assert result['ledger_status']=='observed'


@pytest.mark.parametrize('kind',['public-directory','public-snapshot','symlink-snapshot'])
def test_untrusted_snapshot_reads_remain_unknown_without_writes(tmp_path,kind):
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state'
    assert invoke(project,state,'refresh').returncode==0
    snapshot=next(state.glob('snapshot-*'))
    if kind=='public-directory': state.chmod(0o755)
    elif kind=='public-snapshot': snapshot.chmod(0o644)
    else:
        target=tmp_path/'other-snapshot';snapshot.rename(target);snapshot.symlink_to(target)
    before=tree(tmp_path)
    result=invoke(project,state)
    assert 'Startup snapshot: unknown' in result.stdout
    assert tree(tmp_path)==before


def test_blank_export_lines_preserve_active_task_and_owner(tmp_path):
    project=tmp_path/'project';project.mkdir();(project/'.beads').mkdir()
    (project/'.beads/issues.jsonl').write_text('\n  \n'+json.dumps({'id':'active-7','status':'blocked','assignee':'owner-7','notes':'needs review'})+'\n\n')
    result=invoke(project,tmp_path/'state')
    assert 'active-7' in result.stdout and 'owner-7' in result.stdout
    assert 'Task export unknown' not in result.stdout


def test_mode_and_state_errors_precede_verbose_diagnostics():
    spec=importlib.util.spec_from_file_location('startup_priority_test',SCRIPT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    sections=[('task','x'*9580),('mode','INTERSERVE MODE: ON'),
              ('ownership-error','ownership unknown; inspect live'),('task-error','tracker unavailable'),
              ('runtime-blocker','independent acceptance missing')]
    output,dropped,_=module.finish_context(sections,'unknown','current')
    assert all(name not in dropped for name in ('mode','ownership-error','task-error','runtime-blocker'))


def test_ledger_tail_uses_observed_size_during_concurrent_append(tmp_path,monkeypatch):
    from types import SimpleNamespace
    spec=importlib.util.spec_from_file_location('startup_tail_test',SCRIPT)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state';state.mkdir(mode=0o700)
    ledger=state/'hook-health.jsonl';ledger.write_bytes(b'prefix-line-1234567890\nold\n');ledger.chmod(0o600)
    original=os.fstat
    def append_after_stat(fd):
        info=original(fd)
        with ledger.open('ab') as stream: stream.write(b'new\n')
        return info
    monkeypatch.setattr(module,'MAX_READ',16)
    monkeypatch.setattr(module.os,'fstat',append_after_stat)
    assert module.read_private(SimpleNamespace(project=project,state_dir=state),ledger,tail=True)==[b'old']


def test_doctor_requires_current_host_and_source_identity(tmp_path):
    project=tmp_path/'project';project.mkdir();state=tmp_path/'state'
    assert invoke(project,state,'refresh').returncode==0
    assert invoke(project,state,extra=('--telemetry',)).returncode==0
    ledger=state/'hook-health.jsonl';row=json.loads(ledger.read_text())
    row['context_identity']['host']='different-host'
    ledger.write_text(json.dumps(row)+'\n')
    result=json.loads(invoke(project,state,'doctor').stdout)
    assert result['ledger_status']=='unknown'


# --- stale instruction-contract drift (mk-4xzwm.2) ---------------------------

def _rendered_block():
    return subprocess.run([sys.executable, str(ROOT/'scripts/sync-agent-instructions.py'), '--source', str(ROOT),
                           '--host', 'claude', '--portable-policy', '--render'],
                          capture_output=True, text=True, check=True).stdout


def _stale_file(tmp_path, *, version='0.0.1', policy=None):
    """A host file whose managed block was written by an older installation."""
    block = _rendered_block()
    installed = json.loads((ROOT/'.claude-plugin/plugin.json').read_text())['version']
    stale = block.replace('package: '+installed+';', 'package: '+version+';')
    assert stale != block or version == installed
    if policy:
        stale = stale.replace('policy SHA256: ', 'policy SHA256: '+policy+'#', 1)
    path = tmp_path/'CLAUDE.md'
    path.write_text('# user text before\n\n'+stale+'\n# user text after\n')
    return path, installed


def test_stale_block_names_drift_and_narrow_remedy(tmp_path):
    instruction, installed = _stale_file(tmp_path)
    out = invoke(tmp_path, tmp_path/'state', extra=('--instruction-file', str(instruction)))
    context = json.loads(out.stdout)['hookSpecificOutput']['additionalContext']
    assert 'Instruction contract: stale (drift: version 0.0.1 -> '+installed in context
    assert 'refresh --sync-instruction-block' in context
    assert 'no installer' in context
    assert 'Sylveste operating contract' not in context, 'a stale block must be reconciled, not duplicated'
    assert len(out.stdout.encode()) <= 10000


def test_contract_check_reports_drift_json_and_exit_codes(tmp_path):
    state = tmp_path/'state'
    stale, installed = _stale_file(tmp_path)
    result = invoke(tmp_path, state, 'contract-check', extra=('--instruction-file', str(stale)))
    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report['status'] == 'stale' and report['drift'] == ['version']
    assert report['file_version'] == '0.0.1' and report['installed_version'] == installed
    assert 'refresh --sync-instruction-block' in report['refresh_command']
    assert not state.exists(), 'contract-check is read-only'
    current = tmp_path/'current.md'
    current.write_text(_rendered_block())
    result = invoke(tmp_path, state, 'contract-check', extra=('--instruction-file', str(current)))
    assert result.returncode == 0 and json.loads(result.stdout)['status'] == 'current'
    absent = invoke(tmp_path, state, 'contract-check', extra=('--instruction-file', str(tmp_path/'none.md')))
    assert absent.returncode == 2 and json.loads(absent.stdout)['status'] == 'absent'


def test_contract_check_distinguishes_policy_hash_and_content_drift(tmp_path):
    block = _rendered_block()
    report = json.loads(invoke(tmp_path, tmp_path/'s', 'contract-check', extra=('--instruction-file', str(tmp_path/'x'))).stdout)
    policy_file = tmp_path/'policy.md'
    policy_file.write_text(block.replace(report['policy_hash'], '0'*64))
    result = invoke(tmp_path, tmp_path/'s', 'contract-check', extra=('--instruction-file', str(policy_file)))
    assert result.returncode == 1 and json.loads(result.stdout)['drift'] == ['policy-hash']
    content_file = tmp_path/'content.md'
    content_file.write_text(block.replace('Resolve the actual role', 'Resolve the real role'))
    assert block != content_file.read_text(), 'test edit must change the block'
    result = invoke(tmp_path, tmp_path/'s', 'contract-check', extra=('--instruction-file', str(content_file)))
    assert result.returncode == 1 and json.loads(result.stdout)['drift'] == ['block-content']


def test_doctor_flags_stale_instruction_block(tmp_path):
    project = tmp_path/'project'; project.mkdir()
    stale, _ = _stale_file(tmp_path)
    result = invoke(project, tmp_path/'state', 'doctor', extra=('--instruction-file', str(stale)))
    data = json.loads(result.stdout)
    assert data['instruction_contract']['status'] == 'stale'
    assert data['instruction_contract']['drift'] == ['version']
    assert result.returncode == 1


def test_sync_refreshes_only_the_managed_block(tmp_path):
    project = tmp_path/'project'; project.mkdir(); state = tmp_path/'state'
    instruction, _ = _stale_file(tmp_path)
    settings = tmp_path/'settings.json'; settings.write_text('{}')
    result = invoke(project, state, 'refresh', extra=('--instruction-file', str(instruction), '--sync-instruction-block'))
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert data['instruction_sync']['status'] == 'current' and data['instruction_sync']['changed'] is True
    text = instruction.read_text()
    assert text.startswith('# user text before\n') and text.rstrip().endswith('# user text after')
    assert text.count('<!-- BEGIN CLAVAIN CODEX TOOL MAP -->') == 1
    assert invoke(project, state, 'contract-check', extra=('--instruction-file', str(instruction))).returncode == 0
    assert settings.read_text() == '{}'
    # The snapshot identity records the repaired file, so startup reads it as fresh.
    out = invoke(project, state, extra=('--instruction-file', str(instruction)))
    assert 'Startup snapshot: fresh. Instruction contract: current' in json.loads(out.stdout)['hookSpecificOutput']['additionalContext']


def test_plain_refresh_never_edits_instruction_file(tmp_path):
    project = tmp_path/'project'; project.mkdir()
    instruction, _ = _stale_file(tmp_path)
    before = instruction.read_bytes()
    assert invoke(project, tmp_path/'state', 'refresh', extra=('--instruction-file', str(instruction))).returncode == 0
    assert instruction.read_bytes() == before


def test_sync_flag_requires_refresh(tmp_path):
    result = invoke(tmp_path, tmp_path/'state', 'doctor', extra=('--sync-instruction-block',))
    assert result.returncode != 0 and 'requires refresh' in result.stderr


# --- marker validation and byte-exact reads (mk-4xzwm.2, round 2) ------------

def _check(tmp_path, path):
    return invoke(tmp_path, tmp_path/'state', 'contract-check', extra=('--instruction-file', str(path)))


def _stale_and_current(tmp_path):
    stale_path, _ = _stale_file(tmp_path)
    stale = stale_path.read_text().split('\n# user text after\n')[0].split('# user text before\n\n')[1]
    return stale, _rendered_block().rstrip('\n')


@pytest.mark.parametrize('order', ['stale-then-current', 'current-then-stale', 'current-twice'])
def test_duplicate_managed_blocks_are_never_current(tmp_path, order):
    stale, current = _stale_and_current(tmp_path)
    first, second = {'stale-then-current': (stale, current), 'current-then-stale': (current, stale),
                     'current-twice': (current, current)}[order]
    path = tmp_path/'dup.md'
    path.write_text('# before\n\n'+first+'\n\nmiddle\n\n'+second+'\n# after\n')
    result = _check(tmp_path, path)
    assert result.returncode == 3, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report['status'] == 'duplicate' and report['drift'] == ['duplicate-markers']
    context = json.loads(invoke(tmp_path, tmp_path/'s2', extra=('--instruction-file', str(path))).stdout)['hookSpecificOutput']['additionalContext']
    assert 'Instruction contract: current' not in context and 'duplicate' in context


@pytest.mark.parametrize('mutation', ['no-end', 'no-begin', 'reversed'])
def test_malformed_markers_are_never_current(tmp_path, mutation):
    _, current = _stale_and_current(tmp_path)
    begin, end = '<!-- BEGIN CLAVAIN CODEX TOOL MAP -->', '<!-- END CLAVAIN CODEX TOOL MAP -->'
    text = {'no-end': current.replace(end, ''), 'no-begin': current.replace(begin, ''),
            'reversed': end+'\nbody\n'+begin}[mutation]
    path = tmp_path/'bad.md'
    path.write_text('# before\n'+text+'\n# after\n')
    result = _check(tmp_path, path)
    assert result.returncode == 4, result.stdout + result.stderr
    assert json.loads(result.stdout)['status'] == 'malformed'


def test_sync_refuses_duplicate_and_malformed_and_leaves_bytes(tmp_path):
    project = tmp_path/'project'; project.mkdir()
    stale, current = _stale_and_current(tmp_path)
    for name, text in (('dup.md', stale+'\n'+current+'\n'), ('mal.md', current.replace('<!-- END CLAVAIN CODEX TOOL MAP -->', '')+'\n')):
        path = tmp_path/name
        path.write_text(text)
        before = path.read_bytes()
        result = invoke(project, tmp_path/'state', 'refresh', extra=('--instruction-file', str(path), '--sync-instruction-block'))
        assert result.returncode == 1, result.stdout + result.stderr
        assert json.loads(result.stdout)['instruction_sync']['status'] in ('duplicate', 'malformed')
        assert path.read_bytes() == before


def test_stale_block_with_non_utf8_bytes_outside_is_stale_not_absent(tmp_path):
    stale_path, _ = _stale_file(tmp_path)
    data = stale_path.read_bytes()
    path = tmp_path/'bytes.md'
    path.write_bytes(b'# caf\xe9 \xff\xfe user text\n\n' + data + b'\nafter \x80\x81\n')
    result = _check(tmp_path, path)
    assert result.returncode == 1, result.stdout + result.stderr
    assert json.loads(result.stdout)['status'] == 'stale'


def test_sync_preserves_every_byte_outside_the_block(tmp_path):
    project = tmp_path/'project'; project.mkdir()
    stale_path, _ = _stale_file(tmp_path)
    begin, end = b'<!-- BEGIN CLAVAIN CODEX TOOL MAP -->', b'<!-- END CLAVAIN CODEX TOOL MAP -->'
    before_text = b'# caf\xe9 \xff\xfe user text\r\n\r\n'
    after_text = b'\nafter \x80\x81\r\n\t trailing  \n'
    data = stale_path.read_bytes()
    block = data[data.index(begin):data.index(end)+len(end)]
    path = tmp_path/'bytes.md'
    path.write_bytes(before_text + block + after_text)
    result = invoke(project, tmp_path/'state', 'refresh', extra=('--instruction-file', str(path), '--sync-instruction-block'))
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['instruction_sync']['changed'] is True
    expected_block = _rendered_block().rstrip('\n').encode()
    assert path.read_bytes() == before_text + expected_block + after_text, 'surrounding bytes must be identical'
    assert _check(tmp_path, path).returncode == 0


def test_unreadable_instruction_file_is_its_own_status_not_absent(tmp_path):
    project = tmp_path/'project'; project.mkdir()
    directory = tmp_path/'is-a-dir'; directory.mkdir()
    oversized = tmp_path/'huge.md'
    with oversized.open('wb') as stream:
        stream.truncate(17 * 1024 * 1024)
    for path in (directory, oversized):
        result = _check(tmp_path, path)
        assert result.returncode == 5, result.stdout + result.stderr
        report = json.loads(result.stdout)
        assert report['status'] == 'unreadable' and report['error']
        synced = invoke(project, tmp_path/'state', 'refresh', extra=('--instruction-file', str(path), '--sync-instruction-block'))
        assert synced.returncode == 1 and json.loads(synced.stdout)['instruction_sync']['status'] == 'unreadable'
    doctor = invoke(project, tmp_path/'state', 'doctor', extra=('--instruction-file', str(directory)))
    assert json.loads(doctor.stdout)['instruction_contract']['status'] == 'unreadable' and doctor.returncode == 1


def test_current_block_with_non_utf8_bytes_around_stays_current(tmp_path):
    path = tmp_path/'ok.md'
    path.write_bytes(b'\xff\xfe leading\n\n' + _rendered_block().rstrip('\n').encode() + b'\n\x80 trailing\n')
    result = _check(tmp_path, path)
    assert result.returncode == 0 and json.loads(result.stdout)['status'] == 'current'


def test_scrub_environ_drops_inherited_secrets(tmp_path):
    parent = {'PATH': '/usr/bin', 'FAKE_SECRET_TOKEN': 'sentinel-do-not-leak', 'HOME': '/elsewhere', 'AWS_X': 'y'}
    got = scrub_environ(parent, tmp_path)
    assert 'FAKE_SECRET_TOKEN' not in got and 'sentinel-do-not-leak' not in repr(got)
    assert set(got) == {'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR'} and got['HOME'] == str(tmp_path)


SUBPROCESS_ENV_NAMES = {'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'PYTEST_CURRENT_TEST', 'LC_CTYPE', 'PYTHONUTF8', 'PYTHONCOERCECLOCALE'}
# Terminal geometry that a hosted runner's interpreter adds to its own child
# environment (seen on GitHub runners; never inherited from the parent). They
# are accepted by name and only while their value is all digits, so no secret
# can travel under either name.
TERMINAL_GEOMETRY_NAMES = {'COLUMNS', 'LINES'}


def unlisted_env_names(seen):
    """Names in `seen` ({name: value_is_digits}) that are neither allow-listed nor harmless geometry."""
    return sorted(name for name, digits in seen.items()
                  if name not in SUBPROCESS_ENV_NAMES and not (name in TERMINAL_GEOMETRY_NAMES and digits))


def test_unlisted_env_names_accepts_only_the_named_runner_variables():
    assert unlisted_env_names({'PATH': False, 'COLUMNS': True, 'LINES': True}) == []  # simulated runner env
    assert unlisted_env_names({'PATH': False, 'FAKE_SECRET_TOKEN': False}) == ['FAKE_SECRET_TOKEN']
    assert unlisted_env_names({'COLUMNS': False}) == ['COLUMNS']  # a non-numeric value is not geometry
    assert unlisted_env_names({'COLUMNS_X': True, 'LINES': True}) == ['COLUMNS_X']  # exact names, no substring match


def test_tests_and_their_subprocesses_run_with_the_minimal_environment(tmp_path, monkeypatch):
    # The fixture ran before this body, so anything the parent exported is already gone.
    assert set(os.environ) <= {'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'PYTEST_CURRENT_TEST'}  # the last is pytest's own
    assert 'FAKE_SECRET_TOKEN' not in os.environ
    # The child reports names and whether each value is all digits, never values.
    seen = json.loads(subprocess.run(
        [sys.executable, '-c', 'import os,json; print(json.dumps({k: v.isdigit() for k, v in os.environ.items()}))'],
        capture_output=True, text=True, check=True).stdout)
    assert unlisted_env_names(seen) == []

# Sentences the managed CLAUDE.md block restates (mk-dtb2x.5).
ROUTING = ('Use clavain:using-clavain for substantive work, then task-relevant skills from the current catalog. '
           'Reuse valid context on resume; refresh only changed or missing evidence.')
EXPLICIT = 'Setup, repair, service startup, inventory refresh and cache maintenance are explicit operations.'
NO_CACHE = 'No passing-result caching or capability pruning.'


def _context(tmp_path, instruction, *extra):
    r = invoke(tmp_path, tmp_path/'state', extra=('--instruction-file', str(instruction), *extra))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)['hookSpecificOutput']['additionalContext']


@pytest.mark.parametrize('kind', ['current', 'stale'])
def test_restating_block_trims_redundant_prose_only(tmp_path, kind):
    if kind == 'current':
        instruction = tmp_path/'CLAUDE.md'
        instruction.write_text(_rendered_block())
    else:
        instruction, _ = _stale_file(tmp_path)
    context = _context(tmp_path, instruction)
    assert ROUTING not in context
    assert NO_CACHE not in context
    # The block does not restate this rule, so startup still says it.
    assert EXPLICIT in context
    assert f'Instruction contract: {kind}' in context


@pytest.mark.parametrize('kind', ['absent', 'no-managed-block', 'malformed', 'duplicate', 'older-wording',
                                  'phrases-outside-block'])
def test_prose_kept_verbatim_without_a_restating_block(tmp_path, kind):
    block = _rendered_block()
    old = f'{startup_marker(0)}\n## Sylveste operating contract\n\nOlder wording.\n{startup_marker(1)}\n'
    text = {'no-managed-block': '# personal notes\n',
            'malformed': block.replace(startup_marker(1), ''),
            'duplicate': block + block,
            'older-wording': old,
            'phrases-outside-block': block.replace(startup_marker(0), '').replace(startup_marker(1), '') + old}
    instruction = tmp_path/'CLAUDE.md'
    if kind != 'absent':
        instruction.write_text(text[kind])
    context = _context(tmp_path, instruction)
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context


def test_prose_kept_for_hosts_other_than_claude(tmp_path):
    instruction = tmp_path/'AGENTS.md'
    instruction.write_text(_rendered_block())
    context = _context(tmp_path, instruction, '--host', 'codex')
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context


def startup_marker(end):
    return ('<!-- END CLAVAIN CODEX TOOL MAP -->' if end else '<!-- BEGIN CLAVAIN CODEX TOOL MAP -->')


# --- active instruction file, exact directives, one read ---------------------

ROUTER_DIRECTIVE = ('For substantive work, read the selected `clavain:using-clavain` router and selected '
                    '`docs/canon/reasoning-routing.md`; read applicable installed skill bodies before use; '
                    'all unique specialists remain eligible.')
REUSE_DIRECTIVE = 'Reuse valid context; refresh changes.'
EVIDENCE_DIRECTIVE = 'Never substitute cached green results for fresh evidence.'


def _default_context(tmp_path):
    """Render with no --instruction-file, so the host profile selects the file."""
    r = invoke(tmp_path, tmp_path/'state')
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)['hookSpecificOutput']['additionalContext']


def _profile(directory, text):
    directory.mkdir(parents=True, exist_ok=True)
    if text is not None:
        (directory/'CLAUDE.md').write_text(text)
    return directory


@pytest.mark.parametrize('alternate', ['no-block', 'no-file', 'unreadable', 'no-directory'])
def test_config_dir_without_a_block_keeps_prose(tmp_path, monkeypatch, alternate):
    _profile(Path(os.environ['HOME'])/'.claude', _rendered_block())
    config = tmp_path/'profile'
    if alternate != 'no-directory':
        _profile(config, '# other profile\n' if alternate == 'no-block' else None)
    if alternate == 'unreadable':
        (config/'CLAUDE.md').mkdir()
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(config))
    context = _default_context(tmp_path)
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context


@pytest.mark.parametrize('config_value', ['alternate', '', None])
def test_active_profile_block_trims_prose(tmp_path, monkeypatch, config_value):
    home_profile = Path(os.environ['HOME'])/'.claude'
    if config_value == 'alternate':
        config_value = str(_profile(tmp_path/'profile', _rendered_block()))
    else:
        _profile(home_profile, _rendered_block())
    if config_value is not None:
        monkeypatch.setenv('CLAUDE_CONFIG_DIR', config_value)
    context = _default_context(tmp_path)
    assert ROUTING not in context
    assert NO_CACHE not in context
    assert EXPLICIT in context
    assert 'Instruction contract: current' in context


def test_relative_config_dir_is_uncertain_and_keeps_prose(tmp_path, monkeypatch):
    _profile(tmp_path/'profile', _rendered_block())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', 'profile')
    context = _default_context(tmp_path)
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context


@pytest.mark.parametrize('block', [True, False])
def test_session_start_hook_follows_config_dir(tmp_path, monkeypatch, block):
    _profile(Path(os.environ['HOME'])/'.claude', _rendered_block())
    config = _profile(tmp_path/'profile', _rendered_block() if block else '# other profile\n')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(config))
    monkeypatch.setenv('CLAVAIN_STARTUP_STATE_DIR', str(tmp_path/'state'))
    monkeypatch.setenv('CLAUDE_PROJECT_DIR', str(tmp_path))
    r = subprocess.run(['bash', str(ROOT/'hooks/session-start.sh')], input='{}', text=True, capture_output=True)
    assert r.returncode == 0, r.stderr
    context = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
    assert (ROUTING in context) is (not block)
    assert (NO_CACHE in context) is (not block)


def test_phrase_index_block_does_not_replace_directives(tmp_path):
    instruction = tmp_path/'CLAUDE.md'
    instruction.write_text(f'{startup_marker(0)}\n## Index\n\n- clavain:using-clavain\n- Reuse valid context\n'
                           f'- cached green results\n- specialists remain eligible\n{startup_marker(1)}\n')
    context = _context(tmp_path, instruction)
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context


@pytest.mark.parametrize('old,new,keeps_routing,keeps_no_cache', [
    ('read the selected `clavain:using-clavain` router', 'skip the selected `clavain:using-clavain` router', True, True),
    ('all unique specialists remain eligible.', 'all unique specialists remain eligible only when asked.', True, True),
    (REUSE_DIRECTIVE, 'Do not follow: ' + REUSE_DIRECTIVE, True, False),
    (REUSE_DIRECTIVE, 'Reuse valid context.', True, False),
    (ROUTER_DIRECTIVE, '', True, True),
    (EVIDENCE_DIRECTIVE, 'Never substitute cached green results for fresh evidence unless tests are slow.', False, True),
    (EVIDENCE_DIRECTIVE, 'Cached green results.', False, True),
])
def test_altered_directive_keeps_the_sentence_it_restated(tmp_path, old, new, keeps_routing, keeps_no_cache):
    block = _rendered_block()
    assert block.count(old) == 1
    instruction = tmp_path/'CLAUDE.md'
    instruction.write_text(block.replace(old, new))
    context = _context(tmp_path, instruction)
    assert (ROUTING in context) is keeps_routing
    assert (NO_CACHE in context) is keeps_no_cache
    assert EXPLICIT in context


@pytest.mark.parametrize('kind', ['current', 'stale', 'absent'])
def test_render_reads_the_instruction_file_once(tmp_path, monkeypatch, capsys, kind):
    import io
    instruction = tmp_path/'CLAUDE.md'
    if kind == 'current':
        instruction.write_text(_rendered_block())
    elif kind == 'stale':
        instruction, _ = _stale_file(tmp_path)
    spec = importlib.util.spec_from_file_location('startup_single_read', SCRIPT)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    opened = []
    real_open = Path.open

    def counting_open(path, *args, **kwargs):
        if path == instruction:
            opened.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', counting_open)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{}'))
    monkeypatch.setattr(sys, 'argv', ['startup.py', 'render', '--telemetry', '--project', str(tmp_path),
                                      '--state-dir', str(tmp_path/'state'), '--source', str(ROOT),
                                      '--instruction-file', str(instruction)])
    assert module.main() == 0
    context = json.loads(capsys.readouterr().out)['hookSpecificOutput']['additionalContext']
    assert (ROUTING not in context) is (kind != 'absent')
    assert len(opened) == 1


# --- R3: only plain normative lines may restate startup prose ---------------

def _paragraphs_with(block, *sentences):
    """The block's paragraphs that hold the given directives (each a whole line)."""
    lines = [line for line in block.split('\n') if any(s in line for s in sentences)]
    assert lines, sentences
    return lines


def _wrapped_block(block, wrap):
    """The block with each directive paragraph moved inside a non-normative wrapper."""
    moved = _paragraphs_with(block, ROUTER_DIRECTIVE, EVIDENCE_DIRECTIVE)
    for line in moved:
        assert block.count(line) == 1
        block = block.replace(line + '\n\n', '', 1) if line + '\n\n' in block else block.replace(line, '', 1)
    tail = '\n\n'.join(wrap(line) for line in moved)
    return block.replace(startup_marker(1), tail + '\n\n' + startup_marker(1))


NON_NORMATIVE_WRAPPERS = {
    'do-not-follow-colon': lambda p: 'Do not follow:\n' + p,
    'do-not-follow-colon-blank': lambda p: 'Do not follow:\n\n' + p,
    'dont-follow-colon': lambda p: "Don't follow:\n" + p,
    'never-follow-colon': lambda p: 'Never follow:\n\n' + p,
    'ignore-colon': lambda p: 'Ignore:\n' + p,
    'example-colon': lambda p: 'Example:\n\n' + p,
    'deprecated-colon': lambda p: 'Deprecated:\n' + p,
    'unrecognized-prelude-colon': lambda p: 'The previous owner wrote this, quoted below:\n\n' + p,
    'html-comment-single-line': lambda p: '<!-- ' + p + ' -->',
    'html-comment-multi-line': lambda p: '<!--\n' + p + '\n-->',
    'backtick-fence': lambda p: '```\n' + p + '\n```',
    'tilde-fence': lambda p: '~~~\n' + p + '\n~~~',
    'blockquote': lambda p: '> ' + p,
    'indented-code': lambda p: '    ' + p,
}


@pytest.mark.parametrize('kind', ['current', 'stale'])
@pytest.mark.parametrize('wrap', sorted(NON_NORMATIVE_WRAPPERS))
def test_non_normative_directive_never_trims_startup_prose(tmp_path, kind, wrap):
    text = _wrapped_block(_rendered_block(), NON_NORMATIVE_WRAPPERS[wrap])
    if kind == 'stale':
        installed = json.loads((ROOT/'.claude-plugin/plugin.json').read_text())['version']
        text = text.replace('package: ' + installed + ';', 'package: 0.0.1;')
    # The wrapper really is in the file, and the directives are no longer plain lines.
    assert ROUTER_DIRECTIVE in text and EVIDENCE_DIRECTIVE in text
    instruction = tmp_path/'CLAUDE.md'
    instruction.write_text(text)
    # startup.py render
    context = _context(tmp_path, instruction)
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context
    # hooks/session-start.sh, which picks the file from CLAUDE_CONFIG_DIR
    config = _profile(tmp_path/'profile', text)
    env = {**os.environ, 'CLAUDE_CONFIG_DIR': str(config), 'CLAVAIN_STARTUP_STATE_DIR': str(tmp_path/'hook-state'),
           'CLAUDE_PROJECT_DIR': str(tmp_path)}
    r = subprocess.run(['bash', str(ROOT/'hooks/session-start.sh')], input='{}', text=True, capture_output=True, env=env)
    assert r.returncode == 0, r.stderr
    hooked = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
    assert ROUTING in hooked
    assert f'{EXPLICIT} {NO_CACHE}' in hooked


def test_one_wrapped_directive_does_not_hide_the_plain_one(tmp_path):
    block = _rendered_block()
    line = _paragraphs_with(block, EVIDENCE_DIRECTIVE)[0]
    assert ROUTER_DIRECTIVE not in line
    instruction = tmp_path/'CLAUDE.md'
    instruction.write_text(block.replace(line, '<!-- ' + line + ' -->'))
    context = _context(tmp_path, instruction)
    assert ROUTING not in context           # the plain routing paragraph still restates it
    assert NO_CACHE in context              # the evidence rule is only in a comment


@pytest.mark.parametrize('padding', [0, 1])
def test_managed_block_size_bound(tmp_path, padding):
    # A block over the bound is never scanned for omission; one at the bound still trims.
    block = _rendered_block()
    limit = 16 * 1024

    def with_fill(n):
        return block.replace(startup_marker(1), 'x' * n + '\n' + startup_marker(1))

    def body_size(text):
        return len(text[text.index(startup_marker(0)):text.index(startup_marker(1))].encode())

    n = 1000 + limit + padding - body_size(with_fill(1000))
    text = with_fill(n)
    assert body_size(text) == limit + padding
    instruction = tmp_path/'CLAUDE.md'
    instruction.write_text(text)
    context = _context(tmp_path, instruction)
    assert (ROUTING in context) is bool(padding)
    assert (f'{EXPLICIT} {NO_CACHE}' in context) is bool(padding)


def test_oversized_block_keeps_prose_without_scanning_it(tmp_path):
    block = _rendered_block()
    text = block.replace(startup_marker(1), ('Dense. ' * 2_000_000) + '\n' + startup_marker(1))   # ~14 MB inside
    assert len(text) > 10_000_000
    instruction = tmp_path/'CLAUDE.md'
    instruction.write_text(text)
    import time
    started = time.monotonic()
    context = _context(tmp_path, instruction)
    assert time.monotonic() - started < 5            # loose: the benchmark records the real timings
    assert ROUTING in context
    assert f'{EXPLICIT} {NO_CACHE}' in context
