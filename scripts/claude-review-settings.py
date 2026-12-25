#!/usr/bin/env python3
"""Print the --settings value for a Claude review launched by dispatch.sh.

Claude Code applies --settings over the user, project and local settings files
and over the shell, so a reviewed repository cannot turn automatic model
switching back on or set another effort. It can still cap the effort with
maxEffortLevel. Only managed settings rank higher: when a managed file on this
machine sets one of these differently, print the reason and exit 1. Settings a
server or MDM delivers are not visible here. For those and for a cap, the session
record still has to show the model and effort (see claude-observed-model.py).
"""
import argparse, json, pathlib, sys

MANAGED = ('etc/claude-code', 'Library/Application Support/ClaudeCode')

def managed_files(root):
    for folder in MANAGED:
        base = pathlib.Path(root) / folder
        yield from (p for p in [base / 'managed-settings.json'] if p.exists())
        # Claude Code skips hidden files here, so they change nothing.
        yield from sorted(p for p in (base / 'managed-settings.d').glob('*.json') if p.name[0] != '.')

def conflicts(path, wanted):
    """The settings in one managed file that would replace the wanted ones."""
    data = json.loads(path.read_text())
    env = data.get('env') or {}
    names = [k for k, v in wanted['env'].items() if k in env and str(env[k]) != v]
    return names + (['fallbackModel'] if data.get('fallbackModel') else [])

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--effort', default='')
    ap.add_argument('--managed-root', default='/', help='for tests')
    a = ap.parse_args()
    env = {'CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK': '1', 'CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK': '1'}
    if a.effort:
        env['CLAUDE_CODE_EFFORT_LEVEL'] = a.effort
    wanted = {'env': env, 'fallbackModel': []}
    for path in managed_files(a.managed_root):
        try:
            found = conflicts(path, wanted)
        except (OSError, ValueError, AttributeError, TypeError):
            sys.exit(f'Error: dispatch: cannot read the managed Claude settings in {path}; review not started')
        if found:
            sys.exit(f'Error: dispatch: managed Claude settings in {path} override {", ".join(found)}; review not started')
    print(json.dumps(wanted, separators=(',', ':')))

if __name__ == '__main__':
    main()
