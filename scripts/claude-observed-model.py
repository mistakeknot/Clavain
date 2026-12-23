#!/usr/bin/env python3
"""Observed model for a finished `claude -p --output-format stream-json` run.

The model dispatch asked for is not evidence of the model that answered: Claude
can hand a request to another model. Every assistant event names the model that
wrote it (`message.model`), so this reads the events file dispatch captured and
prints one JSON object with the same fields as codex-observed-model.py:

  observed_model, observed_models, observed_effort, observed_source,
  observed_thread_id, observed_model_matches_requested (true/false/null)

plus observed_subagent_models when subagents answered. The `init` event and the
result's `modelUsage` are not used as proof: the first is configuration and the
second also counts background helper calls. The stream carries no effort, so
observed_effort is always "unknown".

Anything it cannot prove is "unknown" plus observed_reason; it never guesses from
the requested model and always exits 0 so evidence gathering cannot fail a run.
"""
import argparse, importlib.util, json, re, signal, sys
from pathlib import Path

# Importing the sibling must not leave a __pycache__ in the installed plugin.
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('codex_observed_model', Path(__file__).with_name('codex-observed-model.py'))
codex = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(codex)
MODEL, MAX_MODELS, UUID = codex.MODEL, codex.MAX_MODELS, codex.UUID
SYNTHETIC = '<synthetic>'  # text the CLI wrote itself, such as an API error notice

class Unproven(Exception):
    pass

def read_stream(path):
    """(session id, main models in order, subagent models in order); raises Unproven on any doubt."""
    session, main, sub, last_real, ended = None, [], [], False, False
    with open(path, errors='replace') as f:
        for line, big in codex.lines(f):
            if big: raise Unproven('oversized record in provider events')
            line = line.strip()
            if not line.startswith('{'): continue  # a stray warning, not an event
            try: o = json.loads(line)
            except ValueError: raise Unproven('damaged record in provider events')
            kind = o.get('type')
            if kind not in ('assistant', 'result'): continue
            sid = o.get('session_id')
            if not isinstance(sid, str) or not UUID.fullmatch(sid): raise Unproven(f'{kind} event has no session id')
            if session not in (None, sid): raise Unproven('provider events mix several sessions')
            session = sid
            if kind == 'result':
                ended = True
                continue
            ended = False  # an answer after a result needs its own result
            message = o.get('message')
            m = message.get('model') if isinstance(message, dict) else None
            nested = o.get('parent_tool_use_id') is not None
            if m == SYNTHETIC:
                if not nested: last_real = False
                continue
            if not isinstance(m, str) or not MODEL.fullmatch(m): raise Unproven('assistant event has no valid model')
            seen = sub if nested else main
            if not seen or seen[-1] != m: seen.append(m)
            if len(seen) > 100000: raise Unproven('implausibly many model switches in session')
            if not nested: last_real = True
    if not main: raise Unproven('no assistant event names a model')
    if not ended: raise Unproven('provider events end without a result event')
    if not last_real: raise Unproven('the final message was written by the CLI, not a model')
    return session, main, sub

def matches(requested, models):
    """True/false for a full model id; None for an alias such as `opus`, which names no exact model."""
    want = re.sub(r'\[[0-9a-z]+\]$', '', requested)  # `[1m]` selects a context size, not another model
    if not want.startswith('claude-'): return None
    return all(m == want or re.fullmatch(re.escape(want) + r'-\d{8}', m) for m in models)

def observe(events, requested_model=''):
    out = {'observed_model': 'unknown', 'observed_models': [], 'observed_effort': 'unknown',
           'observed_source': 'claude-stream-events', 'observed_thread_id': '',
           'observed_model_matches_requested': None}
    def unproven(why): return {**out, 'observed_source': 'unavailable', 'observed_reason': why}
    if not codex.regular(events): return unproven('provider events are not a regular file')
    try: session, main, sub = read_stream(events)
    except Unproven as err: return unproven(str(err))
    except OSError as err: return unproven(f'cannot read provider events: {err.strerror}')
    models, helpers = list(dict.fromkeys(main)), list(dict.fromkeys(sub))
    if len(models) > MAX_MODELS or len(helpers) > MAX_MODELS:
        return unproven('implausibly many distinct models in session')
    out.update(observed_model=main[-1], observed_models=models, observed_thread_id=session)
    if helpers: out['observed_subagent_models'] = helpers
    if requested_model:
        # Every model that answered, subagents included, must be the requested one.
        out['observed_model_matches_requested'] = matches(requested_model, models + helpers)
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('events')
    ap.add_argument('--requested-model', default='')
    a = ap.parse_args()
    def expired(*_): raise codex.Expired
    signal.signal(signal.SIGALRM, expired); signal.alarm(codex.DEADLINE_S)
    print(json.dumps(observe(a.events, a.requested_model), separators=(',', ':')))

if __name__ == '__main__':
    try: main()
    except Exception as err:  # evidence must never fail a dispatch
        print(json.dumps({'observed_model': 'unknown', 'observed_source': 'unavailable', 'observed_reason': f'helper error: {type(err).__name__}'}))
