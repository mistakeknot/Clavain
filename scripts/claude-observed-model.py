#!/usr/bin/env python3
"""Which model and effort answered a finished `claude -p` run.

A run can be answered by another model than the one requested, and its own output does
not reliably say so. Claude Code records the model and effort of every answer in its
session record, `<config>/projects/<folder>/<session id>.jsonl`. Dispatch chooses the
session id, so this reads that one file and prints one JSON object.

The two match fields are true only when every answer came from the requested model at
the requested effort, and the saved result is the text of the last answer. When that
cannot be shown they stay null, with the reason in observed_reason. It never guesses
from the request and always exits 0; the caller decides what an unproven identity means.

Limits: it covers the main conversation, not helpers it started (reviews are denied
those). The record is a local file, so this finds real switches and wrong settings, not
records forged by a process running as the same user.
"""
import argparse, json, os, re, signal, stat
from pathlib import Path

MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}(?:\[1m\])?')
EFFORT = re.compile(r'[a-z]{1,16}')
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
SYNTHETIC = '<synthetic>'  # text the CLI writes itself (limits, errors); no model answered
MAX_NAMES = 16
MAX_LINE = 1 << 25  # 32 MiB; real tool-output records reach a few MiB
DEADLINE_S = 20  # own bound: must hold even where `timeout(1)` is absent

class Unproven(Exception):
    """The identity cannot be shown; the message is the recorded reason."""

def open_regular(path, what):
    """Open a regular file only: never through a symlink, and never blocking on a FIFO or device."""
    try: fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as err: raise Unproven(f'{what} is missing or not a regular file: {err.strerror}') from None
    if stat.S_ISREG(os.fstat(fd).st_mode): return open(fd, errors='replace', newline='')
    os.close(fd)
    raise Unproven(f'{what} is not a regular file')

def answers(path, sid):
    """(model, efforts, texts) of each assistant record. A damaged record could hide an answer, so it proves nothing."""
    with open_regular(path, 'session record') as f:
        while line := f.readline(MAX_LINE + 1):
            if not line.strip(): continue
            try: o = json.loads(line) if len(line) <= MAX_LINE else None
            except ValueError: o = None
            if not isinstance(o, dict): raise Unproven('session record is damaged')
            if o.get('type') != 'assistant': continue
            if o.get('sessionId') != sid: raise Unproven('session record holds another session')
            message = o.get('message') if isinstance(o.get('message'), dict) else {}
            model, content = message.get('model'), message.get('content')
            if model != SYNTHETIC and not (isinstance(model, str) and MODEL.fullmatch(model)):
                raise Unproven('session record has an answer without a valid model')
            named = [o[k] for k in ('effort', 'perTurnEffort') if o.get(k) is not None]
            efforts = {e if isinstance(e, str) and EFFORT.fullmatch(e) else 'unknown' for e in named}
            blocks = [{'type': 'text', 'text': content}] if isinstance(content, str) else content if isinstance(content, list) else []
            texts = [b.get('text') for b in blocks if isinstance(b, dict) and b.get('type') == 'text']
            yield model, efforts or {'unknown'}, [t for t in texts if isinstance(t, str) and t.strip()]

def same_model(observed, requested):
    """An alias answers under its dated name, and [1m] selects a context size, not a model."""
    base, name = requested.removesuffix('[1m]'), observed.removesuffix('[1m]')
    return name == base or re.fullmatch(re.escape(base) + r'-\d{8}', name) is not None

def unknown():
    return {'observed_model': 'unknown', 'observed_models': [], 'observed_effort': 'unknown', 'observed_efforts': [],
            'observed_source': 'unavailable', 'observed_session_id': '',
            'observed_model_matches_requested': None, 'observed_effort_matches_requested': None}

def observe(out, projects, sid, result_file='', requested_model='', requested_effort=''):
    if not UUID.fullmatch(sid): raise Unproven('no session id was set for this run')
    out['observed_session_id'] = sid
    paths = list(projects.glob(f'*/{sid}.jsonl'))
    if len(paths) != 1: raise Unproven(f'{len(paths)} session records found for this run')
    found = list(answers(paths[0], sid))
    turns = [a for a in found if a[0] != SYNTHETIC]
    if not turns: raise Unproven('session record has no answer from a model')
    models = list(dict.fromkeys(model for model, _, _ in turns))
    efforts = sorted(set().union(*(e for _, e, _ in turns)))
    if len(models) > MAX_NAMES or len(efforts) > MAX_NAMES: raise Unproven('implausibly many models or efforts')
    out.update(observed_model=turns[-1][0], observed_models=models,
               observed_effort=efforts[0] if len(efforts) == 1 else 'unknown', observed_efforts=efforts,
               observed_source='claude-session-record')
    # From here on the record stands. A problem only means that it does not prove who gave this result.
    if found[-1][0] == SYNTHETIC: raise Unproven('the last answer came from the CLI, not a model')
    if result_file:
        with open_regular(result_file, 'the saved result') as f: result = f.read(MAX_LINE)
        if [result.strip()] != [t.strip() for t in turns[-1][2][-1:]]:
            raise Unproven('the saved result is not the text of the last recorded answer')
    # A bare alias such as "opus" names no exact model, so nothing can be compared with it.
    if requested_model.startswith('claude-'):
        out['observed_model_matches_requested'] = all(same_model(m, requested_model) for m in models)
    if requested_effort and 'unknown' not in efforts:
        out['observed_effort_matches_requested'] = efforts == [requested_effort]

def main(out):
    ap = argparse.ArgumentParser()
    ap.add_argument('--session', default='', help='the session id dispatch gave this run')
    ap.add_argument('--result-file', default='', help='the saved answer, compared with the last recorded one')
    ap.add_argument('--projects-dir', help='default: <CLAUDE_CONFIG_DIR or ~/.claude>/projects')
    ap.add_argument('--requested-model', default='')
    ap.add_argument('--requested-effort', default='')
    a = ap.parse_args()
    def expired(*_): raise Unproven('reading the session record took too long')
    signal.signal(signal.SIGALRM, expired); signal.alarm(DEADLINE_S)
    root = Path(a.projects_dir) if a.projects_dir else Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'projects'
    observe(out, root, a.session, a.result_file, a.requested_model, a.requested_effort)

if __name__ == '__main__':
    seen = unknown()
    try: main(seen)
    except Exception as err:  # evidence must never fail a dispatch by itself
        seen['observed_reason'] = str(err) if isinstance(err, Unproven) else f'helper error: {type(err).__name__}'
    print(json.dumps(seen, separators=(',', ':')))
