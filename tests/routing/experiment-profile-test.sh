#!/usr/bin/env bash
# Real resolver only: these checks never launch an engine.
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 - <<'PY'
import hashlib, json, pathlib, subprocess, tempfile, yaml
root = pathlib.Path.cwd()
policy = root / 'config/routing.yaml'
cfg = yaml.safe_load(policy.read_text())
registry = json.loads((root / 'config/experiment-profiles.json').read_text())
profiles = cfg['reasoning']['profiles']
tiers = cfg['dispatch']['tiers']
assert set(registry) == {p for p in profiles if p.startswith('experiment-')}
experiment_tiers = {e['tier'] for e in registry.values()}
assert len(experiment_tiers) == len(registry)
for name, e in registry.items():
    assert profiles[name] == {'scope': e['bead'], 'roles': {e['role']: e['tier']}}
    assert e['producer_model']=='gpt-6.2-astra'
    t = tiers[e['tier']]
    assert t['fallbacks'] == []
    for key, field in [('backend','backend'), ('model','model'), ('reasoning_effort','effort'), ('service_tier','service_tier')]:
        assert t[key] == e['assert'][field]
for name, t in tiers.items():
    assert not experiment_tiers.intersection(t.get('fallbacks', []))
assert not experiment_tiers.intersection(cfg['dispatch']['roles'].values())
assert not experiment_tiers.intersection(cfg['dispatch']['fallback'].values())
for name,p in profiles.items():
    if name not in registry:
        assert not experiment_tiers.intersection(p.get('roles', {}).values())
assert {n for n,t in tiers.items() if t.get('model')=='claude-fable-5-2'} == {'one-shot-fable'}
# Pin the launcher boundary's consumers. A new consumer needs its own guard.
callers = {p.name for p in (root/'scripts').glob('*') if p.is_file() and p.suffix in {'.sh','.py'} and
           p.name not in {'tier-fallback-chain.py','lib-routing.sh'} and
           ('tier-fallback-chain.py' in p.read_text() or 'routing_resolve_dispatch_tier' in p.read_text())}
assert callers == {'dispatch.sh'}, callers
with tempfile.TemporaryDirectory() as tmp:
    tmp = pathlib.Path(tmp)
    # The same policy with the experiment entries removed: every default role
    # must resolve identically with and without them. Comparing with
    # origin/main instead failed on every routing branch and proved nothing
    # once that branch merged (mk-5qvgh reviews, 2026-12-11).
    stripped = yaml.safe_load(policy.read_text())
    for name in registry:
        del stripped['reasoning']['profiles'][name]
    for tier in experiment_tiers:
        del stripped['dispatch']['tiers'][tier]
    old = tmp/'without-experiments.yaml'
    old.write_text(yaml.safe_dump(stripped, sort_keys=False))
    context = tmp/'context.json'
    def resolve(role, path=policy, profile=None, reasons=(), scope=None, producer=None, ok=True, error="unsupported_adapter"):
        context.write_text(json.dumps({'reasons':list(reasons),'rationale':'routing fixture', **({'scope':scope} if scope else {})}))
        args=['ic','--json','route','dispatch',f'--policy={path}',f'--role={role}',f'--context-file={context}']
        if profile: args.append(f'--policy-profile={profile}')
        if producer is None and role in {'plan-review','validation','cross-lab-review'}:
            producer = 'gpt-6.2-astra' if profile else ('gpt-6.2-sol' if role=='plan-review' else 'opus')
        if producer: args.append(f'--producer-identity={producer}')
        result=subprocess.run(args, text=True, capture_output=True)
        if not ok:
            assert result.returncode != 0 and error in result.stdout+result.stderr, result
            return
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    # Exclude exactly these transport-dependent fields; compare all others.
    excluded_keys = {'policy_hash','policy_source'}
    for role in cfg['dispatch']['roles']:
        before=resolve(role,old); after=resolve(role)
        assert {k:v for k,v in before.items() if k not in excluded_keys} == {k:v for k,v in after.items() if k not in excluded_keys}, role
        assert after['policy_hash']==hashlib.sha256(policy.read_bytes()).hexdigest()
    scout=resolve('scout',reasons=['difficult-verification'])
    assert scout['profile']['reasoning_effort']=='high'
    for name,e in registry.items():
        r=resolve('cross-lab-review',profile=name,reasons=['difficult-verification'],scope=e['bead'])
        assert r['profile_ref']==e['tier'] and r['profile']['reasoning_effort']==e['assert']['effort']
        assert r['effort_floors_exempted']==['difficult-verification'] and r['fallback_chain']==[]
        resolve('cross-lab-review',profile=name,reasons=['difficult-verification'],scope='mk-other',ok=False,error='requires scope')
        reasons=['difficult-verification','foundational-invariants']
        assert resolve('cross-lab-review',profile=name,reasons=reasons,scope=e['bead'])['profile']['reasoning_effort']=='high'
    # Intercore canonicalizes identities; the launcher owns the narrower
    # task-scoped producer restriction, including resolved-child rechecks.
    source=(root/'scripts/dispatch.sh').read_text()
    guard=tmp/'producer-guard.sh'
    refusal=next(line for line in source.splitlines() if line.startswith('_experiment_refuse()'))
    body=source.split('_experiment_producer_check() {',1)[1].split('\n}',1)[0]
    guard.write_text(refusal+'\n_experiment_producer_check() {'+body+'\n}\n')
    def admitted(route):
        result=subprocess.run(['bash','-c','source "$1"; EXPERIMENT_ENTRY="$2"; _experiment_producer_check "$3"',
                               '_',str(guard),json.dumps(registry['experiment-mk-d0h1j.1-sol-medium']),json.dumps(route)],capture_output=True,text=True)
        return result.returncode==0
    for producer in ['gpt-6.2-astra','openai/gpt-6.2-astra']:
        r=resolve('cross-lab-review',profile='experiment-mk-d0h1j.1-sol-medium',reasons=['difficult-verification'],scope='mk-d0h1j.1',producer=producer)
        assert r['producer_model']=='gpt-6.2-astra' and admitted(r)
    for producer in ['opus','sonnet','kimi-code/k3']:
        r=resolve('cross-lab-review',profile='experiment-mk-d0h1j.1-sol-medium',reasons=['difficult-verification'],scope='mk-d0h1j.1',producer=producer)
        assert not admitted(r), producer
print('PASS: experiment registry, reachability, default semantic golden, floors and canonical producers')
PY
