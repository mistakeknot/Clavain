#!/usr/bin/env python3
"""Normalize BB pool telemetry and rank already eligible execution candidates."""
import argparse
from datetime import datetime, timezone
import json
import math
import os
import stat
import subprocess
import sys
import tempfile

EXECUTION = ('routine-execution', 'deep-execution', 'scout', 'coordination')
FAMILIES = ('fable', 'opus', 'sonnet')
# Same usability rules and weekly pace guard as the coordinator-side
# executor-headroom helper, so dispatch and spawn gating read one signal.
STALE_MS = 30 * 60 * 1000
WEEK_MIN = 10080
PACE_PENALTY = 0.15
# `bb pool status --json` takes 7-12 s on a busy host, so a snapshot is cached
# briefly and the read deadline is generous. A read failure never proves
# exhaustion: the result is `unknown` and routing is unchanged.
READ_TIMEOUT = float(os.environ.get('CLAVAIN_POOL_HEADROOM_TIMEOUT') or 60)
CACHE_TTL = float(os.environ.get('CLAVAIN_POOL_HEADROOM_CACHE_TTL') or 120)


def now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def skip_reason(account, now):
    """Why an account cannot take new work, or None. Missing fields never disqualify."""
    # Freshness first: an old observation proves nothing, even an old "exhausted".
    seen = account.get('observedAt')
    if type(seen) in (int, float) and now - seen > STALE_MS:
        return 'stale'
    status = account.get('status')
    if status is not None and status != 'ready':
        return 'status'
    held = account.get('heldUntil')
    if type(held) in (int, float) and held > now:
        return 'held'
    if account.get('usageRestriction'):
        return 'restricted'
    return None


def pace_penalty(account, now):
    reset = account.get('sevenDayResetAt')
    used = utilization(account.get('sevenDayUtilization'))
    if used is None or type(reset) not in (int, float):
        return 0
    span = WEEK_MIN * 60 * 1000
    elapsed = min(1 - (reset - now) / span, 1)
    return PACE_PENALTY if (elapsed <= 0 and used > 0) or (elapsed > 0 and used / elapsed > 1) else 0


def utilization(value):
    return value if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1 else None


def window(account, name, minutes):
    values = [(utilization(account.get(name + 'Utilization')), account.get(name + 'ResetAt'))]
    for item in account.get('limitWindows') or []:
        if isinstance(item, dict) and item.get('windowMinutes') == minutes:
            values.append((utilization(item.get('utilization')), item.get('resetAt')))
    # Never let a weaker duplicate observation hide an exhausted window.
    return max((v for v in values if v[0] is not None), default=(None, None), key=lambda v: v[0])


def account_headroom(account, threshold, floor, family=None):
    five, reset5 = window(account, 'fiveHour', 300)
    week, reset7 = window(account, 'sevenDay', 10080)
    family_data = (account.get('familyWeekly') or {}).get(family) or {}
    family_week = utilization(family_data.get('utilization'))
    weeks = [v for v in (week, family_week) if v is not None]
    exhausted = (five is not None and five >= threshold) or any(v > 1 - floor for v in weeks)
    known = [1 - v for v in (five, *weeks) if v is not None]
    resets = [v for v in (reset5, reset7, family_data.get('resetAt')) if type(v) in (int, float) and math.isfinite(v)]
    return {'best_account': account.get('id'), 'remaining_5h': None if five is None else 1 - five,
            'remaining_7d': None if week is None else 1 - week,
            'family_remaining_7d': None if family_week is None else 1 - family_week,
            'score': min(known) if known else None, 'below_floor': exhausted,
            'soonest_reset': min(resets) if resets else None}


def best(accounts, threshold, floor, family=None, now=None):
    now = now_ms() if now is None else now
    skips = [skip_reason(a, now) for a in accounts]
    # Exhausted, held or restricted accounts are out; a stale observation says
    # nothing either way, so it is dropped without proving exhaustion.
    accounts_in = [a for a, reason in zip(accounts, skips) if reason is None]
    if not accounts_in:
        # Exhausted only when every account is provably unavailable; one stale
        # account leaves the provider unknown.
        hard = all(r in ('status', 'held', 'restricted') for r in skips)
        return {'best_account': None, 'remaining_5h': None, 'remaining_7d': None,
                'family_remaining_7d': None, 'score': None, 'below_floor': hard,
                'soonest_reset': None}
    rows = []
    for a in accounts_in:
        row = account_headroom(a, threshold, floor, family)
        if row['score'] is not None:
            row['score'] = max(row['score'] - pace_penalty(a, now), 0)
        rows.append(row)
    # A partial/unknown account is never proof that every account is exhausted.
    usable = [r for r in rows if not r['below_floor']]
    winner = max(usable or rows, key=lambda r: r['score'] if r['score'] is not None else -1)
    # A stale account may still have room: it keeps the provider unknown.
    stale = any(r == 'stale' for r in skips)
    return dict(winner, below_floor=all(r['below_floor'] for r in rows) and not stale)


def broker_inputs(data):
    """Discover enabled providers before applying the caller's observation rules."""
    if not isinstance(data, dict) or not isinstance(data.get('accounts'), list):
        return [], None
    accounts = [a for a in data['accounts'] if isinstance(a, dict) and a.get('enabled') is True
                and a.get('provider') in ('codex', 'claude')]
    if not accounts or data.get('ok') is False or data.get('accepting') is False:
        return [], None
    threshold = utilization(data.get('switchThreshold'))
    return accounts, .98 if threshold is None else threshold


def normalize(data):
    accounts, threshold = broker_inputs(data)
    if not accounts:
        return {'status': 'unknown', 'providers': {}, 'snapshot_at': None}
    providers = {}
    for provider in ('codex', 'claude'):
        rows = [a for a in accounts if a['provider'] == provider]
        if not rows:
            continue
        summary = best(rows, threshold, .1)
        summary['families'] = {}
        if provider == 'claude':
            for family in FAMILIES:
                value = best(rows, threshold, .1, family)
                value['provider_remaining_7d'] = value['remaining_7d']
                value['remaining_7d'] = value.pop('family_remaining_7d')
                summary['families'][family] = value
        providers[provider] = summary
    return {'status': 'known', 'providers': providers, 'switch_threshold': threshold,
            'snapshot_at': data.get('snapshot_at')}


def observation_bounds(account, family, now):
    """The oldest measurement and earliest reset bound even duplicate windows."""
    def valid_fraction(value):
        # Bound integers before the legacy scorer can coerce them to floats.
        return type(value) in (int, float) and 0 <= value <= 1

    times = [account['observedAt']] if 'observedAt' in account else []
    resets = []
    for name in ('fiveHour', 'sevenDay'):
        used = account.get(name + 'Utilization')
        if used is not None:
            if not valid_fraction(used):
                return None
            times.append(account.get('observedAt'))
            resets.append(account.get(name + 'ResetAt'))
    windows = account.get('limitWindows')
    if windows is not None and not isinstance(windows, list):
        return None
    scoped = []
    for item in windows or []:
        if not isinstance(item, dict):
            return None
        if item.get('windowMinutes') in (300, 10080):
            scoped.append(item)
    if family:
        weekly = account.get('familyWeekly')
        if weekly is not None and not isinstance(weekly, dict):
            return None
        detail = (weekly or {}).get(family)
        if detail is not None:
            scoped.append(detail)
    for item in scoped:
        if (not isinstance(item, dict) or item.get('status') not in (None, 'allowed')
                or not valid_fraction(item.get('utilization'))):
            return None
        times.append(item.get('observedAt'))
        resets.append(item.get('resetAt'))
    resets = [t for t in resets if t is not None]
    if (not times or not all(type(t) is int and 0 <= now - t <= STALE_MS for t in times)
            or not all(type(t) is int and now < t <= 253402300799999 for t in resets)):
        return None
    seen = min(times)
    # Crossing a hold deadline cannot refresh an earlier observation.
    held = account.get('heldUntil')
    if held is not None and not (type(held) is int and 0 < held <= seen):
        return None
    return seen, min(resets, default=None)


def export_offer(backend, accounts, threshold, family, now):
    row = dict(backend=backend, score=None, observed_at=None)
    if family:
        row['family'] = family
    # A bad window affects only this account and scope. Filter before ranking
    # so an expired high score cannot crowd out a usable observation.
    eligible = []
    bounds = []
    for account in accounts:
        if skip_reason(account, now):
            continue
        times = observation_bounds(account, family, now)
        if times is None:
            continue
        # Positions are local. Broker identifiers can be absent or repeated.
        eligible.append(dict(account, id=len(bounds),
                             familyWeekly=account.get('familyWeekly') if family else None))
        bounds.append(times)
    if not eligible:
        return row
    winner = best(eligible, threshold, .1, family, now)
    if winner['below_floor'] or winner['score'] is None:
        return row
    row['observed_at'], reset = bounds[winner['best_account']]
    row['score'] = winner['score']
    if reset is not None:
        row['reset_at'] = reset
    return row


def export_capacity(data):
    """Project BB scores onto public backend and family names. Never copy account fields."""
    import capacity
    if not isinstance(data, dict) or not isinstance(data.get('accounts'), list):
        raise ValueError('invalid status')
    accounts, threshold = broker_inputs(data)
    now = now_ms()
    offers = []
    for backend in ('codex', 'claude'):
        rows = [a for a in accounts if a['provider'] == backend]
        if rows:
            scopes = (None, *FAMILIES) if backend == 'claude' else (None,)
            offers.extend(export_offer(backend, rows, threshold, family, now) for family in scopes)
    return capacity.evaluate({'version': 1, 'offers': offers}, now)['document']


def advice(data, role):
    route, snapshot = data['route'], data['snapshot']
    candidates = [{'profile_ref': route['profile_ref'], 'profile': route['profile']},
                  *route.get('fallback_chain', [])]
    result = {'exclude': [], 'candidates': candidates, 'headroom_reorder': None}
    if role not in EXECUTION or snapshot.get('status') != 'known':
        return result
    portable = snapshot.get('source') == 'capacity-v1'
    if portable:
        import capacity
        snapshot = capacity.evaluate(snapshot.get('document'), now_ms())
        if snapshot['status'] != 'known':
            return result
        offers = {(row['backend'], row.get('family')): row['score']
                  for row in snapshot['document']['offers']}
    scores = {}
    for candidate in candidates:
        profile = candidate['profile']
        backend = profile['backend']
        model = profile['model']
        family = next((f for f in FAMILIES if model.startswith('claude-' + f)), None)
        if portable:
            scores[candidate['profile_ref']] = offers.get((backend, family), offers.get((backend, None)))
            continue  # A portable observation can never exclude a model.
        provider = snapshot.get('providers', {}).get(backend, {})
        headroom = provider.get('families', {}).get(family, provider)
        if headroom.get('below_floor'):
            result['exclude'].append(model)
        scores[candidate['profile_ref']] = headroom.get('score')
    # Freeze a provider with any unknown candidate: moving its known seats could
    # otherwise overtake an unknown primary or strand an unknown fallback ahead.
    unknown_backends = {c['profile']['backend'] for c in candidates if scores[c['profile_ref']] is None}
    known = [c for c in candidates if c['profile']['backend'] not in unknown_backends]
    if role != 'scout' and len({c['profile']['backend'] for c in known}) > 1:
        # A family's extra quota cannot promote a provider's own capacity
        # substitute above its preferred model. Prefer providers, retaining
        # their internal policy order and using their first known candidate.
        backend_scores = {}
        for candidate in known:
            backend_scores.setdefault(candidate['profile']['backend'], scores[candidate['profile_ref']])
        ordered = iter(sorted(known, key=lambda c: -backend_scores[c['profile']['backend']]))
        result['candidates'] = [next(ordered) if c['profile']['backend'] not in unknown_backends else c for c in candidates]
        before = [c['profile_ref'] for c in candidates]
        after = [c['profile_ref'] for c in result['candidates']]
        if before != after:
            result['headroom_reorder'] = {'from': before, 'to': after, 'snapshot_at': snapshot.get('snapshot_at')}
    return result


def cache_path():
    base = os.environ.get('XDG_CACHE_HOME') or os.path.join(os.path.expanduser('~'), '.cache')
    return os.path.join(base, 'clavain', 'pool-status.json')


def private(path, want_dir):
    """True when path is ours, not a symlink, and not writable by group or others."""
    info = os.lstat(path)
    kind = stat.S_ISDIR(info.st_mode) if want_dir else stat.S_ISREG(info.st_mode)
    return kind and info.st_uid == os.getuid() and not info.st_mode & 0o022


def fetch_status():
    value = subprocess.run([os.environ.get('BB_CLI') or 'bb', 'pool', 'status', '--json'],
                           capture_output=True, text=True, timeout=READ_TIMEOUT, check=True)
    return json.loads(value.stdout)


def read_snapshot():
    """One `bb pool status --json`, reused for CACHE_TTL seconds across dispatches."""
    path = cache_path()
    try:
        if (CACHE_TTL > 0 and private(os.path.dirname(path), True) and private(path, False)
                and datetime.now().timestamp() - os.path.getmtime(path) < CACHE_TTL):
            with open(path) as handle:
                return json.load(handle)
    except (OSError, ValueError):
        pass
    data = fetch_status()
    data['snapshot_at'] = datetime.now(timezone.utc).isoformat()
    if CACHE_TTL > 0:
        tmp = None
        try:
            directory = os.path.dirname(path)
            os.makedirs(directory, mode=0o700, exist_ok=True)
            if private(directory, True):
                fd, tmp = tempfile.mkstemp(dir=directory, prefix='.pool-status-')  # exclusive, 0600
                with os.fdopen(fd, 'w') as handle:
                    json.dump(data, handle)
                os.replace(tmp, path)
                tmp = None
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    return data


def preview(route, path):
    """Report a permutation of the original route without exposing model or profile names."""
    import capacity
    role = route['requested_role']
    if role not in EXECUTION:
        return {'status': 'not-applicable'}
    snapshot = capacity.read_capacity(path, now_ms())
    refs = [route['profile_ref'], *(c['profile_ref'] for c in route.get('fallback_chain', []))]
    if len(set(refs)) != len(refs):
        raise ValueError('duplicate route reference')
    result = advice({'route': route, 'snapshot': snapshot}, role)
    return {'status': snapshot['status'],
            'order': [refs.index(c['profile_ref']) for c in result['candidates']]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stdin', action='store_true')
    parser.add_argument('--role')
    parser.add_argument('--export-capacity', action='store_true', help='export BB scores without accounts')
    parser.add_argument('--capacity-file', help='read portable execution scores instead of probing BB')
    parser.add_argument('--preview', action='store_true', help='read a resolved route from stdin and show order')
    args = parser.parse_args()
    path = args.capacity_file
    if path is None and not args.stdin and not args.export_capacity:
        path = os.environ.get('CLAVAIN_CAPACITY_FILE') or None
    if args.preview and (path is None or args.stdin or args.role or args.export_capacity):
        parser.error('--preview requires a capacity file and reads a route on stdin')
    if (path is not None and (args.stdin or args.role or args.export_capacity)
            or args.export_capacity and args.role):
        parser.error('conflicting capacity input modes')
    try:
        if args.preview:
            result = preview(json.load(sys.stdin), path)
        elif path is not None:
            import capacity
            result = capacity.read_capacity(path, now_ms())
            if result['status'] == 'unknown':
                print('capacity: ' + result['reason'], file=sys.stderr)
        elif args.export_capacity:
            # A one-shot export never reads or populates the dispatch cache.
            result = export_capacity(json.load(sys.stdin) if args.stdin else fetch_status())
        else:
            data = json.load(sys.stdin) if args.stdin else read_snapshot()
            result = advice(data, args.role) if args.role else normalize(data)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            subprocess.SubprocessError):
        if args.preview or args.export_capacity:
            parser.error('invalid route or unavailable capacity source')
        if args.role:
            raise  # Invalid route is a contract error, never manufacture candidates.
        result = normalize(None)
    print(json.dumps(result, allow_nan=False))


if __name__ == '__main__':
    main()
