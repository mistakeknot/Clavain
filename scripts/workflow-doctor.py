#!/usr/bin/env python3
"""Compare workflow prerequisites across trusted checkouts without dispatch or writes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'config'
GIT_ID = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
ORIENTATION = ['checkout', 'policy-bytes']
DISPATCH = ORIENTATION + ['dispatch-script', 'ic', 'flock', 'schema-header',
                          'recording', 'role-eligibility', 'quality-floor']
REQUIREMENTS = {
    'orientation': ORIENTATION,
    'governed-dispatch': DISPATCH,
    'independent-review': DISPATCH + ['producer-identity', 'reviewer-independence'],
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path, limit, *, header=False):
    """The operator supplies trusted stationary files. Never wait on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError
        if header:
            return os.read(fd, limit)
        if not 0 < info.st_size <= limit:
            raise ValueError
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError
        return data
    finally:
        os.close(fd)


def catalog(name, key=None):
    try:
        value = json.loads(read_file(CONFIG / name, 1024 * 1024))
        if key:
            value = value[key]
        if isinstance(value, dict) and all(isinstance(item, dict) for item in value.values()):
            return set(value)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return None


def describe_surface(name):
    instructions = catalog('host-adapters.json')
    selector = catalog('selector-host-matrix.json', 'hosts')
    common = 'codex' if name in ('codex-cli', 'codex-desktop') else name
    adapter = 'claude' if common == 'claude-code' else common
    host = 'claude-code' if common == 'claude' else common
    known = adapter in (instructions or ()) or host in (selector or ())

    def membership(entries, key):
        if entries is None or not known:
            return 'unknown'
        return 'listed' if key in entries else 'unlisted'

    labels = ('shell', 'codex', 'codex-cli', 'codex-desktop', 'claude', 'claude-code')
    return dict(name=name if known or name in labels else 'other',
                instructions=membership(instructions, adapter),
                selector=membership(selector, host))


def binding():
    # Use the same byte-level binding for a worktree and its subdirectories.
    def git(*args):
        return subprocess.check_output(
            ['git', '--no-optional-locks', '--no-replace-objects', '-c', 'core.fsmonitor=false',
             'rev-parse', *args], stderr=subprocess.DEVNULL, timeout=5,
            env=dict(PATH=os.environ.get('PATH', os.defpath), GIT_CONFIG_GLOBAL=os.devnull,
                     GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1')
        ).removesuffix(b'\n')

    def location(flag):
        return os.fsencode(Path(os.fsdecode(git(flag))).resolve(strict=True))

    try:
        head = git('--verify', 'HEAD').decode('ascii')
        if GIT_ID.fullmatch(head):
            return dict(head=head, repository=digest(location('--git-common-dir')),
                        worktree=digest(location('--show-toplevel') + b'\0' + location('--git-dir')))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    return None


def selected_policy(explicit):
    override = os.environ.get('CLAVAIN_ROUTING_POLICY')
    if explicit is not None:
        source, path = 'explicit', explicit
    elif override:
        source, path = 'environment', Path(override)
    else:
        source, path = 'packaged', CONFIG / 'routing.yaml'
    try:
        sha = digest(read_file(path, 4 * 1024 * 1024))
    except (OSError, ValueError):
        sha = None
    return dict(selection=source, sha256=sha)


def has_sidecar(path):
    for suffix in ('-wal', '-shm', '-journal'):
        try:
            os.lstat(str(path) + suffix)
            return True
        except FileNotFoundError:
            continue
    return False


def inspect_store(path, expected):
    """Compare one SQLite header field. This does not identify a database or prove health."""
    info = dict(status='unknown', expected=expected, observed=None, path_sha256=None)
    if path is None:
        return dict(info, reason='unspecified')
    try:
        info['path_sha256'] = digest(os.fsencode(path.absolute()))
        if has_sidecar(path):
            return dict(info, reason='sidecar')
        raw = read_file(path, 100, header=True)
        if has_sidecar(path):
            return dict(info, reason='sidecar')
        if len(raw) != 100 or not raw.startswith(b'SQLite format 3\0'):
            return dict(info, reason='invalid-header')
    except FileNotFoundError:
        return dict(info, reason='missing')
    except (OSError, ValueError):
        return dict(info, reason='unreadable')
    info['observed'] = int.from_bytes(raw[60:64], 'big', signed=True)
    if expected is None:
        return dict(info, reason='no-expectation')
    return dict(info, status='match' if expected == info['observed'] else 'mismatch')


def report(surface, policy, store, expected):
    checkout = binding()
    selected = selected_policy(policy)
    header = inspect_store(store, expected)
    evidence = dict.fromkeys(REQUIREMENTS['independent-review'], 'unknown')
    if checkout:
        evidence['checkout'] = 'present'
    if selected['sha256']:
        evidence['policy-bytes'] = 'present'
    for name in ('flock', 'ic'):
        evidence[name] = 'present' if shutil.which(name) else 'absent'
    dispatch = ROOT / 'scripts/dispatch.sh'
    evidence['dispatch-script'] = 'present' if dispatch.is_file() else 'absent'
    evidence['schema-header'] = header['status']
    return dict(schema='workflow-doctor/1', acceptance=False, runtime='unverified',
                authority='unverified', surface=describe_surface(surface),
                package_path_sha256=digest(os.fsencode(ROOT)), policy=selected,
                binding=checkout, store=header, requirements=REQUIREMENTS, evidence=evidence)


def compare_pins(checkout, policy, expected_head, expected_policy):
    """Compare only the two observations in this report, without resolving either again."""
    def compare(observed, expected):
        if observed is None or len(observed) != len(expected):
            return 'unknown'
        return 'match' if observed == expected else 'mismatch'

    head = compare(checkout['head'] if checkout else None, expected_head)
    sha = compare(policy['sha256'], expected_policy)
    if head == 'mismatch':
        overall, action = 'mismatch', 'reconcile-checkout'
    elif sha == 'mismatch':
        overall, action = 'mismatch', 'reconcile-policy'
    elif head == sha == 'match':
        overall, action = 'match', 'continue-own-gates'
    else:
        overall, action = 'unknown', 'resolve-unknown'
    return dict(head=head, policy=sha, policy_selection=policy['selection'],
                overall=overall, action=action)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse ordinarily repeats operator input in its diagnostics.
        self.exit(2, 'Invalid workflow doctor arguments. See --help.\n')


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--surface', default='shell', help='Operator label, e.g. codex-cli or codex-desktop')
    parser.add_argument('--policy', type=Path, help='Explicit policy file to fingerprint')
    parser.add_argument('--store', type=Path, help='Optional quiescent SQLite file for header inspection')
    parser.add_argument('--expected-schema', type=int, help='Expected positive user_version')
    parser.add_argument('--expected-head', action='append', default=[], metavar='COMMIT',
                        help='Full commit ID, requires --expected-policy-sha256')
    parser.add_argument('--expected-policy-sha256', action='append', default=[], metavar='DIGEST',
                        help='Policy SHA-256, requires --expected-head')
    args = parser.parse_args()
    if args.expected_schema is not None and not 0 < args.expected_schema < 2**31:
        parser.error('expected a positive signed 32-bit schema version')
    pinned = bool(args.expected_head or args.expected_policy_sha256)
    if pinned and (len(args.expected_head) != 1 or len(args.expected_policy_sha256) != 1
                   or not GIT_ID.fullmatch(args.expected_head[0])
                   or not re.fullmatch(r'[0-9a-f]{64}', args.expected_policy_sha256[0])):
        parser.error('expected one full commit ID and one policy digest in lowercase hex')
    result = report(args.surface, args.policy, args.store, args.expected_schema)
    if pinned:
        result['pins'] = compare_pins(result['binding'], result['policy'],
                                      args.expected_head[0], args.expected_policy_sha256[0])
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
