"""Portable execution observations. All clocks and providers are synthetic."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/pool-headroom.sh'
PRIVATE = 'private-fixture-marker'


@pytest.fixture(autouse=True)
def forbid_broker(tmp_path, monkeypatch):
    marker = tmp_path / 'unexpected-call'
    broker = tmp_path / 'bb'
    broker.write_text('#!/bin/sh\ntouch "$MARKER"\nexit 1\n')
    broker.chmod(0o700)
    monkeypatch.setenv('BB_CLI', str(broker))
    monkeypatch.setenv('MARKER', str(marker))
    yield
    assert not marker.exists()


def run(*args, data=None, **env):
    proc = subprocess.run(['bash', str(SCRIPT), *map(str, args)],
                          input=json.dumps(data), text=True, capture_output=True,
                          env={**os.environ, **env}, timeout=6)
    assert PRIVATE not in proc.stdout + proc.stderr
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture
def stamp():
    return int(time.time() * 1000) - 1000


def offer(backend, score, stamp, **fields):
    return dict(backend=backend, score=score, observed_at=stamp, **fields)


def write(tmp_path, *offers):
    path = tmp_path / 'capacity.json'
    path.write_text(json.dumps(dict(version=1, offers=offers)))
    return path


def route(*names, role='routine-execution'):
    candidates = [dict(profile_ref=f'{PRIVATE}-{i}',
                       profile=dict(backend=name, model='local-model', note=PRIVATE))
                  for i, name in enumerate(names)]
    return dict(requested_role=role, **candidates[0], fallback_chain=candidates[1:])


def preview(path, decision):
    return run('--capacity-file', path, '--preview', data=decision)


def test_local_preview_and_no_provider_call(tmp_path, stamp):
    path = write(tmp_path, offer('edge', .3, stamp), offer('desk', .9, stamp))
    decision = route('edge', 'desk', 'edge')
    assert preview(path, decision)['order'] == [1, 0, 2]
    assert preview(path, route('edge'))['order'] == [0]
    assert preview(path, route('edge', 'desk', role='scout'))['order'] == [0, 1]
    assert preview(path, route('other', 'desk'))['order'] == [0, 1]
    path.unlink()
    for role in ('planning', 'plan-review', 'validation', 'cross-lab-review', 'release-authority'):
        assert preview(path, route('edge', 'desk', role=role))['status'] == 'not-applicable'


@pytest.mark.parametrize('value', [
    {'version': 2, 'offers': []}, {'version': True, 'offers': []},
    {'version': 1, 'offers': [], 'id': PRIVATE},
    {'version': 1, 'offers': [{'backend': 'desk', 'score': True, 'observed_at': 1}]},
    {'version': 1, 'offers': [{'backend': 'desk', 'score': 2, 'observed_at': 1}]},
    {'version': 1, 'offers': [{'backend': 'desk', 'score': .5, 'id': PRIVATE}]},
    {'version': 1, 'offers': [{'backend': 'desk', 'score': float('nan'), 'observed_at': 1}]},
])
def test_invalid_documents_no_fallback(tmp_path, value):
    path = tmp_path / PRIVATE
    path.write_text(json.dumps(value))
    assert run('--capacity-file', path)['status'] == 'unknown'


def test_ambiguous_or_unsafe_input(tmp_path, stamp):
    item = offer('desk', .8, stamp)
    path = write(tmp_path, item, item)
    assert run('--capacity-file', path)['status'] == 'unknown'
    clean = json.dumps(dict(version=1, offers=[item]))
    for contents in (clean.replace('"version":', '"version": 2, "version":'), ' ' * 66000 + clean):
        path.write_text(contents)
        assert run('--capacity-file', path)['status'] == 'unknown'
    path.write_text(clean)
    link = tmp_path / 'link'
    if hasattr(os, 'mkfifo'):
        os.mkfifo(link)
        assert run('--capacity-file', link)['status'] == 'unknown'
        link.unlink()
        link.symlink_to(path)
        assert run('--capacity-file', link)['status'] == 'unknown'


@pytest.mark.parametrize('update', [
    {'score': None}, {'observed_at': 1}, {'observed_at': 9999999999999}, {'reset_at': 1},
])
def test_unranked_observations(tmp_path, stamp, update):
    path = write(tmp_path, {**offer('edge', .9, stamp), **update})
    assert run('--capacity-file', path)['status'] == 'unknown'
    assert preview(path, route('desk', 'edge'))['order'] == [0, 1]


def test_expiry_between_probe_and_advice(tmp_path, stamp):
    import capacity
    decision = route('edge', 'desk')
    for i, candidate in enumerate([decision, *decision['fallback_chain']]):
        candidate['profile_ref'] = str(i)
        candidate['profile'].pop('note')
    doc = json.loads(write(tmp_path, offer('edge', .1, stamp), offer('desk', .9, stamp)).read_text())
    snapshot = capacity.evaluate(doc, stamp + 1800000)
    assert snapshot['status'] == 'known'
    snapshot['document']['offers'][1]['observed_at'] = stamp - 1800001
    result = run('--role', 'routine-execution', '--stdin', data=dict(route=decision, snapshot=snapshot))
    assert not result['exclude'] and result['headroom_reorder'] is None
    assert [c['profile_ref'] for c in result['candidates']] == ['0', '1']
    for boundary, extra in [(stamp + 1800001, {}), (stamp + 5000, dict(reset_at=stamp + 5000))]:
        doc = json.loads(write(tmp_path, offer('desk', .5, stamp, **extra)).read_text())
        current = capacity.evaluate(doc, stamp)
        assert current['status'] == 'known'
        assert capacity.evaluate(current['document'], boundary)['status'] == 'unknown'


def test_bb_export_and_preview(tmp_path, stamp):
    data = dict(accounts=[
        dict(provider='codex', enabled=True, id=PRIVATE, observedAt=stamp,
             limitWindows=[dict(windowMinutes=300, utilization=.8, observedAt=stamp - 250,
                                resetAt=stamp + 300000)]),
        dict(provider='claude', enabled=True, id=PRIVATE, observedAt=stamp,
             sevenDayUtilization=.25),
        dict(provider=PRIVATE, enabled=True, observedAt=stamp, sevenDayUtilization=.1),
    ])
    export = run('--export-capacity', '--stdin', data=data)
    assert export['version'] == 1
    codex = next(o for o in export['offers'] if o['backend'] == 'codex')
    assert codex == offer('codex', pytest.approx(.2), stamp - 250, reset_at=stamp + 300000)
    path = write(tmp_path, *export['offers'])
    decision = route('codex', 'claude')
    for i, candidate in enumerate([decision, *decision['fallback_chain']]):
        candidate['profile_ref'] = str(i)
        candidate['profile'].pop('note')
    # Only the original, internal BB snapshot carries account IDs.
    original = subprocess.check_output(['bash', str(SCRIPT), '--stdin'], input=json.dumps(data).encode())
    baseline = run('--role', 'routine-execution', '--stdin',
                   data=dict(route=decision, snapshot=json.loads(original)))
    assert preview(path, decision)['order'] == [int(c['profile_ref']) for c in baseline['candidates']] == [1, 0]


def test_legacy_stdout_bytes_and_empty_env(tmp_path):
    data = '{"accounts":[{"enabled":true,"provider":"codex","sevenDayUtilization":0.25}]}'
    expected = (b'{"status": "known", "providers": {"codex": {"best_account": null, '
                b'"remaining_5h": null, "remaining_7d": 0.75, "family_remaining_7d": null, '
                b'"score": 0.75, "below_floor": false, "soonest_reset": null, "families": {}}}, '
                b'"switch_threshold": 0.98, "snapshot_at": null}\n')
    assert subprocess.check_output(['bash', str(SCRIPT), '--stdin'], input=data.encode()) == expected
    broker = tmp_path / 'available'
    broker.write_text(f"#!/bin/sh\necho '{data}'\n")
    broker.chmod(0o700)
    assert run(BB_CLI=str(broker), CLAVAIN_CAPACITY_FILE='')['status'] == 'known'
    assert run('--capacity-file', '')['status'] == 'unknown'


def test_bad_reset_is_local_to_the_offer(stamp):
    account = dict(enabled=True, observedAt=stamp, sevenDayUtilization=.2)
    rows = run('--export-capacity', '--stdin', data=dict(accounts=[
        dict(account, provider='codex', sevenDayResetAt=-1),
        dict(account, provider='claude')]))['offers']
    assert next(o for o in rows if o['backend'] == 'codex')['score'] is None
    assert next(o for o in rows if o['backend'] == 'claude')['score'] == .8


@pytest.mark.parametrize('cached', [False, True])
def test_live_export_is_independent_of_raw_cache(tmp_path, stamp, cached):
    cache = tmp_path / 'cache' / 'clavain' / 'pool-status.json'
    account = dict(provider='codex', id=PRIVATE, observedAt=stamp, enabled=True,
                   sevenDayUtilization=.25)
    old = json.dumps({'accounts': [dict(account, sevenDayUtilization=.6)]}).encode()
    if cached:
        cache.parent.mkdir(parents=True, mode=0o700)
        cache.write_bytes(old)
    broker = tmp_path / 'broker'
    broker.write_text('#!/bin/sh\ncat <<EOF\n' + json.dumps({'accounts': [account]}) + '\nEOF\n')
    broker.chmod(0o700)
    env = dict(BB_CLI=str(broker), XDG_CACHE_HOME=str(cache.parent.parent),
               CLAVAIN_POOL_HEADROOM_CACHE_TTL='120')
    assert run('--export-capacity', **env)['offers'] == [offer('codex', .75, stamp)]
    assert (cache.read_bytes() if cache.exists() else None) == (old if cached else None)
    broker.write_text(f'#!/bin/sh\necho {PRIVATE} >&2\nexit 1\n')
    failed = subprocess.run(['bash', SCRIPT, '--export-capacity'], text=True, capture_output=True,
                            env={**os.environ, **env}, timeout=6)
    assert failed.returncode == 2 and not failed.stdout and PRIVATE not in failed.stderr
    assert (cache.read_bytes() if cache.exists() else None) == (old if cached else None)


NOW = 1800000000000


@pytest.fixture
def export(monkeypatch):
    convert = runpy.run_path(str(SCRIPT.with_suffix('.py')))['export_capacity']
    monkeypatch.setitem(convert.__globals__, 'now_ms', lambda: NOW)

    def convert_rows(*updates):
        base = dict(provider='claude', id=PRIVATE, enabled=True, observedAt=NOW - 50,
                    sevenDayUtilization=.1)
        accounts = [dict(base, **update) for update in updates]
        doc = convert(dict(accounts=accounts))
        assert PRIVATE not in json.dumps(doc)
        return {row.get('family'): row['score'] for row in doc['offers']}

    return convert_rows


@pytest.mark.parametrize('hold,expected', [
    ({}, .9), ({'heldUntil': None}, .9), ({'heldUntil': NOW - 100}, .9),
    ({'heldUntil': NOW - 99}, None), ({'heldUntil': NOW + 1}, None),
    ({'heldUntil': 'invalid'}, None), ({'heldUntil': True}, None), ({'heldUntil': -1}, None),
])
def test_export_requires_new_observations_after_hold(export, hold, expected):
    window = dict(windowMinutes=300, utilization=.05, observedAt=NOW - 100)
    assert export(dict(hold, limitWindows=[window]))[None] == expected


@pytest.mark.parametrize('unusable', [
    dict(observedAt=NOW + 1), dict(sevenDayResetAt=NOW), dict(heldUntil=NOW - 1),
    dict(limitWindows=[dict(windowMinutes=300, utilization=.1, observedAt=NOW, status='rejected')]),
])
def test_export_ranks_only_fresh_siblings(export, unusable):
    assert export(unusable)[None] is None
    assert export(unusable, dict(sevenDayUtilization=.4))[None] == .6


@pytest.mark.parametrize('family_weekly', [
    'invalid', {'sonnet': 'invalid'},
    {'sonnet': dict(utilization=.1, observedAt=NOW - 1800001)},
    {'sonnet': dict(utilization=.1, observedAt=NOW - 10, status='rejected')},
])
def test_export_filters_independently_for_each_family(export, family_weekly):
    first = dict(familyWeekly=family_weekly)
    assert export(first)['sonnet'] is None
    scores = export(first, dict(sevenDayUtilization=.4))
    assert scores[None] == .9
    assert scores['sonnet'] == .6


def test_export_bounds_follow_the_selected_family(export):
    detail = dict(utilization=.7, status='allowed', observedAt=NOW - 150, resetAt=NOW + 10)
    first = dict(familyWeekly={'sonnet': detail, 'opus': None})
    assert export(first)['sonnet'] == pytest.approx(.3)
    assert export(first)['opus'] == .9
    assert export(first, dict(sevenDayUtilization=.4))['sonnet'] == .6
    assert export(dict(first, heldUntil=NOW - 100))['sonnet'] is None
    assert export(dict(first, heldUntil=NOW - 100))[None] == .9
    assert export(dict(familyWeekly={'sonnet': dict(utilization=.1)}))['sonnet'] is None


@pytest.mark.parametrize('invalid,provider', [
    (dict(limitWindows='invalid'), .6),
    (dict(sevenDayUtilization=10 ** 400), .6),
    (dict(familyWeekly={'sonnet': dict(utilization=10 ** 400, observedAt=NOW - 1)}), .9),
])
def test_export_malformed_account_cannot_suppress_sibling(export, invalid, provider):
    scores = export(invalid, dict(sevenDayUtilization=.4))
    assert scores['sonnet'] == .6
    assert scores[None] == provider


def test_untrusted_forecast_never_excludes_or_invents_candidates(tmp_path, stamp):
    path = write(tmp_path, offer('unrelated', 1, stamp), offer('edge', 0, stamp),
                 offer('desk', .9, stamp))
    snapshot = run('--capacity-file', path)
    # Do not trust fields from another producer, including BB-style exclusions.
    snapshot['providers'] = {'edge': {'below_floor': True}}
    decision = route('edge', 'desk')
    for c in [decision, *decision['fallback_chain']]:
        c['profile_ref'] = c['profile']['backend']
        c['profile'].pop('note')
    result = run('--role', 'routine-execution', '--stdin', data={'route': decision, 'snapshot': snapshot})
    assert not result['exclude']
    assert [c['profile_ref'] for c in result['candidates']] == ['desk', 'edge']


def test_bb_family_cap_and_reset_do_not_become_permission(tmp_path, stamp):
    data = {'accounts': [
        dict(provider='claude', enabled=True, observedAt=stamp, sevenDayUtilization=.15,
             familyWeekly={'sonnet': {'utilization': .98, 'observedAt': stamp}}),
        dict(provider='codex', enabled=True, observedAt=stamp, sevenDayUtilization=.5),
    ]}
    exported = run('--export-capacity', '--stdin', data=data)
    sonnet = next(o for o in exported['offers'] if o.get('family') == 'sonnet')
    assert sonnet['score'] is None
    path = write(tmp_path, *exported['offers'])
    decision = route('codex', 'claude')
    assert preview(path, decision)['order'] == [1, 0]
    decision['fallback_chain'][0]['profile']['model'] = 'claude-sonnet-example'
    assert preview(path, decision)['order'] == [0, 1]


@pytest.mark.parametrize('change', [
    {'observedAt': None}, {'observedAt': 9999999999999},
    {'status': 'held'}, {'usageRestriction': 'policy'}, {'sevenDayUtilization': .99},
    {'limitWindows': [{'windowMinutes': 300, 'utilization': .6, 'observedAt': 9999999999999}]},
    {'limitWindows': [{'windowMinutes': 300, 'utilization': .6}]},
])
def test_no_freshening_or_lifting_restrictions(stamp, change):
    entry = dict(provider='codex', id=PRIVATE, enabled=True, observedAt=stamp, sevenDayUtilization=.2)
    export = run('--export-capacity', '--stdin', data={'accounts': [{**entry, **change}]})
    assert len(export['offers']) == 1
    assert export['offers'][0]['score'] is None


def test_stale_sibling_cannot_lift_a_floor(stamp):
    fresh = dict(provider='codex', enabled=True, observedAt=stamp, sevenDayUtilization=.96)
    stale = dict(fresh, observedAt=1, sevenDayUtilization=.1)
    exported = run('--export-capacity', '--stdin', data={'accounts': [fresh, stale]})
    assert exported['offers'][0]['score'] is None


def test_duplicate_window_earliest_reset_wins(stamp):
    entry = dict(provider='codex', enabled=True, observedAt=stamp, fiveHourUtilization=.6,
                 fiveHourResetAt=stamp + 600000,
                 limitWindows=[dict(windowMinutes=300, utilization=.5, observedAt=stamp,
                                    resetAt=stamp + 50)])
    exported = run('--export-capacity', '--stdin', data={'accounts': [entry]})
    assert exported['offers'][0]['score'] is None


@pytest.mark.parametrize('seat,count,expected', [('edge.1', 2, False), ('edge-1', 1400, True)])
def test_capacity_fallback_checks_literal_membership(tmp_path, seat, count, expected):
    policy = tmp_path / 'policy.json'
    tiers = {str(i): dict(model='edge-1' if i == 0 else f'other-local-runner-{i}') for i in range(count)}
    policy.write_text(json.dumps(dict(dispatch=dict(tiers=tiers))))
    context = tmp_path / 'context.json'
    context.write_text('{}')
    out = tmp_path / 'derived.json'
    ic = tmp_path / 'ic'
    ic.write_text("#!/bin/sh\necho '{}'\n")
    ic.chmod(0o700)
    result = subprocess.run(['bash', SCRIPT.with_name('capacity-fallback.sh'), '--seat', seat,
                             '--policy', policy, '--context', context, '--evidence', context,
                             '--role', 'routine-execution', '--out', out], capture_output=True,
                            text=True, timeout=20,
                            env=dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ['PATH']))
    if expected:
        assert result.returncode == 0, result.stderr
        assert json.loads(out.read_bytes())['available_models'] == [
            row['model'] for row in tiers.values() if row['model'] != seat]
    else:
        assert result.returncode == 2 and 'not a model' in result.stderr
        assert not out.exists()
