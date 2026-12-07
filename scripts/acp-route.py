#!/usr/bin/env python3
"""Re-resolve a captured ACP decision and verify its exhausted candidate prefix.
Procedural consistency for a shared account, not authentication of a caller.
"""
import json
import os
import subprocess
import sys
import tempfile


def verify(data, policy, producer):
    route = data['route']
    with tempfile.TemporaryDirectory(prefix='acp-route-') as d:
        context = os.path.join(d, 'context.json')
        with open(context, 'w') as f:
            json.dump(route['decision_context'], f)
        proc = subprocess.run(['ic', '--json', 'route', 'dispatch', '--policy='+policy,
                               '--role=cross-lab-review', '--producer-identity='+producer,
                               '--context-file='+context], capture_output=True, timeout=10, check=True)
        fresh = json.loads(proc.stdout)
    for key in ('requested_role', 'policy_hash', 'policy_source', 'policy_profile',
                'profile_ref', 'profile', 'fallback_chain', 'excluded', 'decision_context'):
        if route.get(key) != fresh.get(key):
            return False
    candidates = [{'profile_ref': fresh['profile_ref'], 'profile': fresh['profile']}] + fresh.get('fallback_chain', [])
    selected = data['candidate']
    if data['selected'] != 'crosslab-neon' or selected not in candidates or selected['profile_ref'] != 'crosslab-neon':
        return False
    if selected['profile']['backend'] != 'acp' or selected['profile']['model'] != 'gemini-4-neon':
        return False
    allowed = {'quota_exhausted', 'rate_limited', 'model_unavailable', 'account_access_absent',
               'codex_startup_readonly', 'insufficient_codex_version', 'unsupported_adapter',
               'content_filter_refused', 'usage_reporting_unavailable'}
    exhausted = {x['profile_ref'] for x in data.get('walk', []) if x.get('failure_class') in allowed}
    prior = candidates[:candidates.index(selected)]
    exhausted_seats = {(x['profile']['backend'], x['profile']['model']) for x in prior if x['profile_ref'] in exhausted}
    return all(x['profile_ref'] in exhausted or (x['profile']['backend'], x['profile']['model']) in exhausted_seats for x in prior)


if __name__ == '__main__':
    try:
        valid = verify(json.load(sys.stdin), sys.argv[1], sys.argv[2])
    except (KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        valid = False
    sys.exit(0 if valid else 1)
