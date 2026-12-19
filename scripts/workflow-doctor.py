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


def selected_policy_path(explicit):
    override = os.environ.get('CLAVAIN_ROUTING_POLICY')
    if explicit is not None:
        return 'explicit', explicit
    if override:
        return 'environment', Path(override)
    return 'packaged', CONFIG / 'routing.yaml'


def selected_policy(explicit):
    source, path = selected_policy_path(explicit)
    try:
        sha = digest(read_file(path, 4 * 1024 * 1024))
    except (OSError, ValueError):
        sha = None
    return dict(selection=source, sha256=sha)


def _policy_required_capabilities(policy_path):
    """Read dispatch.required_capabilities from policy_path without leaking paths."""
    raw = read_file(policy_path, 4 * 1024 * 1024).decode('utf-8')
    import importlib.util
    catalog_path = ROOT / 'scripts' / 'model_catalog.py'
    if catalog_path.is_file():
        spec = importlib.util.spec_from_file_location('model_catalog', catalog_path)
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return list(mod.load_catalog(policy_path).required_capabilities())
    # Minimal inline fallback when workflow-doctor.py is copied standalone.
    caps = []
    in_dispatch = False
    in_req = False
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        stripped = line.strip()
        if indent == 0:
            in_dispatch = stripped == 'dispatch:'
            in_req = False
            continue
        if not in_dispatch:
            continue
        if indent == 2:
            if stripped.startswith('required_capabilities:'):
                rest = stripped.split(':', 1)[1].split('#', 1)[0].strip()
                if rest.startswith('[') and rest.endswith(']'):
                    caps.extend(p.strip().strip("'\"") for p in rest[1:-1].split(',') if p.strip())
                    in_req = False
                else:
                    in_req = True
            else:
                in_req = False
        elif in_req and indent >= 4 and stripped.startswith('- '):
            item = stripped[2:].split('#', 1)[0].strip().strip("'\"")
            if item:
                caps.append(item)
    return caps


def inspect_ic_capabilities(explicit):
    """Compare dispatch.required_capabilities against `ic route capabilities --json`."""
    _, policy_path = selected_policy_path(explicit)
    try:
        required = _policy_required_capabilities(policy_path)
    except (OSError, ValueError, UnicodeError):
        return dict(status='unknown', reason='policy-unreadable',
                    required=[], supported=None, missing=[])
    if not required:
        return dict(status='not-required', required=[], supported=None, missing=[])
    ic_bin = shutil.which('ic')
    if not ic_bin:
        return dict(status='absent', reason='ic-absent',
                    required=required, supported=None, missing=list(required))
    try:
        proc = subprocess.run(
            [ic_bin, 'route', 'capabilities', '--json'],
            capture_output=True, text=True, timeout=5,
            env=dict(PATH=os.environ.get('PATH', os.defpath), LC_ALL='C.UTF-8'),
        )
    except (OSError, subprocess.SubprocessError):
        return dict(status='mismatch', reason='ic-invocation-failed',
                    required=required, supported=[], missing=list(required))
    if proc.returncode != 0 or not proc.stdout.strip():
        return dict(status='mismatch', reason='capabilities-unsupported',
                    required=required, supported=[], missing=list(required))
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return dict(status='mismatch', reason='invalid-capabilities-json',
                    required=required, supported=[], missing=list(required))
    if isinstance(payload, list) and all(isinstance(x, str) for x in payload):
        supported = list(payload)
    elif (isinstance(payload, dict) and isinstance(payload.get('capabilities'), list)
          and all(isinstance(x, str) for x in payload['capabilities'])):
        supported = list(payload['capabilities'])
    else:
        return dict(status='mismatch', reason='invalid-capabilities-shape',
                    required=required, supported=[], missing=list(required))
    missing = [cap for cap in required if cap not in supported]
    if missing:
        return dict(status='mismatch', reason='missing-capabilities',
                    required=required, supported=supported, missing=missing)
    return dict(status='match', required=required, supported=supported, missing=[])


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
    parser.add_argument('--check-ic-capabilities', action='store_true',
                        help='Verify installed ic advertises dispatch.required_capabilities')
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
    if args.check_ic_capabilities:
        result['ic_capabilities'] = inspect_ic_capabilities(args.policy)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
