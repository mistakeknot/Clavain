#!/usr/bin/env python3
"""Draft a subject for the current commit. Verify its evidence without invoking a model."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import uuid

GATES = {'independent-review', 'offline-enforcement', 'compatibility'}
MAX_BYTES = 65536
SCHEMA = 'commit-subject-v2'
FIXED = dict(trust='untrusted', actual_model='unknown', acceptance=False)


class DraftError(ValueError):
    """A fixed diagnostic that is safe to return to the caller."""


def require(valid):
    if not valid:
        raise ValueError('invalid evidence or arguments')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def hash_file(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def git(*args):
    env = dict(PATH=os.environ.get('PATH', os.defpath), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1')
    return subprocess.check_output(['git', '--no-optional-locks', '--no-replace-objects',
                                    '-c', 'core.fsmonitor=false', *args],
                                   env=env, stderr=subprocess.DEVNULL, timeout=20)


def location(flag):
    return Path(os.fsdecode(git('rev-parse', flag).removesuffix(b'\n'))).resolve(strict=True)


def checkout(project):
    require(project.strip())
    if git('status', '--porcelain=v1', '-z', '--untracked-files=normal'):
        raise DraftError('dirty-checkout')
    root, common, work = map(location, ('--show-toplevel', '--git-common-dir', '--git-dir'))
    head = git('rev-parse', '--verify', 'HEAD').strip().decode('ascii')
    paths = git('diff-tree', '--root', '-m', '-r', '--no-commit-id', '--no-renames',
                '--name-only', '-z', head)
    names = [name.decode('utf-8', 'surrogateescape') for name in sorted(set(paths.split(b'\0')) - {b''})]
    prompt = (b'Write one short imperative Git commit subject for the following changed paths.\n'
              + canonical(names) + b'\nSubject: ')
    if not names or len(prompt) > MAX_BYTES:
        raise DraftError('unsupported-change')
    source = dict(repository=digest(os.fsencode(common)),
                  worktree=digest(os.fsencode(root) + b'\0' + os.fsencode(work)))
    binding = dict(project_sha256=digest(project.encode()), head=head,
                   tree=git('rev-parse', head + '^{tree}').strip().decode('ascii'),
                   prompt_sha256=digest(prompt))
    return binding, source, prompt, (root, common, work)


def checkout_digest(run_id, directories):
    # Match Intercore. This detects local replacement, not machine identity.
    fields = ['checkout-identity-v1', run_id]
    for device, inode in directories:
        require(inode != 0)
        fields.extend((str(device), str(inode)))
    return digest('\0'.join(fields).encode('ascii'))


def checkout_identity(run_id, roots):
    require(os.name == 'posix')
    directories = []
    for path in roots:  # Worktree root, common Git directory, worktree Git directory.
        info = path.stat()
        require(stat.S_ISDIR(info.st_mode))
        directories.append((info.st_dev, info.st_ino))
    return checkout_digest(run_id, directories)


def gates(values):
    require(isinstance(values, list) and len(values) <= 64)
    require(all(isinstance(v, str) and re.fullmatch('[a-z][a-z0-9-]{0,47}', v) for v in values))
    pending = sorted(GATES.union(values))
    require(len(pending) <= 64)
    return pending


def generate(command, prompt):
    # This executable is operator-trusted. No command is ever read from a packet.
    require(len(command) >= 2 and command[0] == '--' and Path(command[1]).is_absolute())
    binary = Path(command[1]).resolve(strict=True)
    require(binary.is_file() and os.access(binary, os.X_OK))
    identity = hash_file(binary)
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryFile() as output:
        env = dict(HOME=home, PATH=os.defpath)
        try:
            subprocess.run(command[1:], input=prompt, cwd=home, env=env, check=True, timeout=120,
                           stdout=output, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise DraftError('generator-timeout') from None
        except subprocess.CalledProcessError:
            raise DraftError('generator-exit') from None
        output.seek(0)
        result = output.read(MAX_BYTES + 1)
    if not (0 < len(result) <= MAX_BYTES and result.decode('utf-8').strip()):
        raise DraftError('invalid-result')
    if hash_file(binary) != identity:
        raise DraftError('generator-changed')
    return identity, result


def run(args):
    run_id = str(uuid.uuid4())
    binding, source, prompt, roots = checkout(args.project)
    identity = checkout_identity(run_id, roots)
    out = args.out.resolve()
    if (out.exists() or args.out.is_symlink() or not out.parent.is_dir()
            or any(root == out or root in out.parents for root in roots)):
        raise DraftError('output-unavailable')
    pending = gates(args.gate)
    generator, result = generate(args.command, prompt)
    after, target, _, paths = checkout(args.project)
    require((after, target) == (binding, source) and checkout_identity(run_id, paths) == identity)
    label = digest(args.reported_model.encode()) if args.reported_model else None
    packet = canonical(dict(**FIXED, **binding, schema=SCHEMA, checkout_sha256=identity,
                            source=source, run_id=run_id, open_gates=pending,
                            generator_sha256=generator, reported_model_sha256=label,
                            result_sha256=digest(result))) + b'\n'
    out.mkdir(mode=0o700)
    # The packet is written last. An interrupted run cannot silently overwrite evidence.
    with (out / 'subject.txt').open('xb') as stream:
        stream.write(result)
    with (out / 'packet.json').open('xb') as stream:
        stream.write(packet)
    return dict(status='draft', run_id=run_id, pin=digest(packet), open_gates=pending)


def read(path):
    require(stat.S_ISREG(path.lstat().st_mode))
    with path.open('rb') as stream:
        data = stream.read(MAX_BYTES + 1)
    require(0 < len(data) <= MAX_BYTES)
    return data


def verify(args):
    raw = read(args.bundle / 'packet.json')
    require(digest(raw) == args.pin and str(uuid.UUID(args.run, version=4)) == args.run)
    packet = json.loads(raw.decode('utf-8'))
    binding, target, _, roots = checkout(args.project)
    version = {'schema': packet['schema']}
    if packet['schema'] == SCHEMA:
        identity = packet['checkout_sha256']
        require(isinstance(identity, str) and re.fullmatch('[0-9a-f]{64}', identity))
        require(args.relocated or checkout_identity(args.run, roots) == identity)
        version['checkout_sha256'] = identity
    else:
        # A legacy packet can prove content but only carries path digests.
        require(packet['schema'] == 'commit-subject-v1' and args.relocated)
    origin = packet['source']
    require(isinstance(origin, dict) and set(origin) == {'repository', 'worktree'})
    keys = [*origin.values(), packet['generator_sha256']]
    if packet['reported_model_sha256'] is not None:
        keys.append(packet['reported_model_sha256'])
    require(all(isinstance(v, str) and re.fullmatch('[0-9a-f]{64}', v) for v in keys))
    require(origin == target or args.relocated)
    pending = gates(packet['open_gates'])
    expected = dict(**FIXED, **version, **binding, source=origin, run_id=args.run, open_gates=pending,
                    generator_sha256=packet['generator_sha256'],
                    reported_model_sha256=packet['reported_model_sha256'],
                    result_sha256=digest(read(args.bundle / 'subject.txt')))
    require(raw == canonical(expected) + b'\n')
    return dict(status='verified-copy' if args.relocated else 'verified', source=origin,
                target=target, run_id=args.run, open_gates=pending, head=binding['head'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('diagnose', help='check this checkout without launching a provider')
    draft = commands.add_parser('run', help='pass a prompt to an explicit local CLI after --')
    draft.add_argument('--project', required=True, help='stable project identifier agreed by both hosts')
    draft.add_argument('--out', required=True, type=Path, help='new private directory outside checkout')
    draft.add_argument('--gate', action='append', default=[], help='additional outstanding gate slug')
    draft.add_argument('--reported-model', help='optional operator label, stored only as a digest')
    draft.add_argument('command', nargs=argparse.REMAINDER)
    check = commands.add_parser('verify', help='verify local evidence without running the generator')
    check.add_argument('--project', required=True)
    check.add_argument('--bundle', required=True, type=Path)
    check.add_argument('--pin', required=True, help='packet digest received separately')
    check.add_argument('--run', required=True, help='run UUID received separately')
    check.add_argument('--relocated', action='store_true', help='verify a copy only, never resume')
    args = parser.parse_args()
    try:
        if args.action == 'diagnose':
            _, _, _, roots = checkout('probe')
            checkout_identity('probe', roots)
            result = dict(ready=True, git=True, generator='unknown', open_gates=sorted(GATES))
        else:
            result = run(args) if args.action == 'run' else verify(args)
    except (KeyError, TypeError, ValueError, OSError, RecursionError, subprocess.SubprocessError) as exc:
        reason = 'invalid-evidence' if args.action == 'verify' else 'operation-failed'
        if isinstance(exc, DraftError):
            reason = str(exc)
        elif args.action == 'diagnose':
            reason = 'checkout-unavailable' if shutil.which('git') else 'missing-git'
        print(json.dumps(dict(status='unverified', acceptance=False, ready=False, reason=reason,
                              git=bool(shutil.which('git')), open_gates=None)))
        return 1
    print(json.dumps(dict(result, acceptance=False), sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
