#!/usr/bin/env python3
"""Observed model for a finished `claude -p --output-format stream-json` run.

The model dispatch asked for is not evidence of the model that answered: Claude
can hand a request to another model. Every assistant event names the model that
wrote it (`message.model`), so this reads the events file dispatch captured and
prints one JSON object with the same fields as codex-observed-model.py:

  observed_model, observed_models, observed_effort, observed_source,
  observed_thread_id, observed_model_matches_requested (true/false/null)

plus observed_subagent_models when subagents answered. The `init` event's model
and the result's `modelUsage` are not used as proof: the first is configuration
and the second also counts background helper calls. The stream carries no
effort, so observed_effort is always "unknown".

A model is reported only for one complete, successful session:
  - every record is a known event of the session dispatch started (--session-id);
  - there is one init before any message and one result, and the result is last;
  - the result's text is the text of the final main message, so the model named
    on that message is the one that wrote the answer.
The session id ties the file to the attempt. It cannot show that someone with
write access to the file left its contents alone.

Anything it cannot prove is "unknown" plus observed_reason; it never guesses from
the requested model and always exits 0 so evidence gathering cannot fail a run.
"""
import argparse, datetime, importlib.util, json, re, signal, sys
from pathlib import Path

# Importing the sibling must not leave a __pycache__ in the installed plugin.
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location('codex_observed_model', Path(__file__).with_name('codex-observed-model.py'))
codex = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(codex)
MODEL, MAX_MODELS, UUID = codex.MODEL, codex.MAX_MODELS, codex.UUID
SYNTHETIC = '<synthetic>'  # text the CLI wrote itself, such as an API error notice
# Every top-level event type the CLI is known to stream. A new type could carry an
# answer this reader does not understand, so it makes the run unprovable, by name.
KNOWN = {'system', 'assistant', 'user', 'result', 'rate_limit_event', 'tool_progress',
         'stream_event', 'tool_use_summary', 'auth_status'}
BEFORE_INIT = {'hook_started', 'hook_progress', 'hook_response'}

class Unproven(Exception):
    pass

def unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs): raise ValueError('duplicate key')
    return out

def constant(name):
    raise ValueError(f'{name} is not JSON')

def records(path):
    """Every event in the file; raises Unproven unless each line is one whole JSON object."""
    with open(path, 'rb') as f:
        for line, big in codex.lines(f):
            if big: raise Unproven('oversized record in provider events')
            if not line.endswith(b'\n'): raise Unproven('provider events end in the middle of a record')
            try: o = json.loads(line.decode('utf-8'), object_pairs_hook=unique, parse_constant=constant)
            except (ValueError, RecursionError): raise Unproven('damaged record in provider events')
            if not isinstance(o, dict): raise Unproven('damaged record in provider events')
            yield o

def read_message(o):
    """(message id, model, texts) of an assistant event."""
    m = o.get('message')
    if not isinstance(m, dict) or m.get('type') != 'message' or m.get('role') != 'assistant':
        raise Unproven('assistant event has no assistant message')
    mid, model, content = m.get('id'), m.get('model'), m.get('content')
    if not isinstance(mid, str) or not mid: raise Unproven('assistant message has no id')
    if model != SYNTHETIC and (not isinstance(model, str) or not MODEL.fullmatch(model)):
        raise Unproven('assistant message has no valid model')
    if not isinstance(content, list) or not all(isinstance(b, dict) for b in content):
        raise Unproven('assistant message has no content list')
    texts = [b.get('text') for b in content if b.get('type') == 'text']
    if not all(isinstance(t, str) for t in texts): raise Unproven('assistant message has damaged text')
    return mid, model, texts

def read_stream(path, session):
    """(main models in order, subagent models in order); raises Unproven on any doubt."""
    started, result, main, sub, author = False, None, [], [], {}
    final_id, final_model, final_texts = None, None, []  # the latest main message
    for o in records(path):
        kind = o.get('type')
        if result is not None: raise Unproven('provider events continue after the result')
        if not isinstance(kind, str) or kind not in KNOWN: raise Unproven(f'unknown event type {str(kind)[:40]!r}')
        sid = o.get('session_id')
        if not isinstance(sid, str) or sid.lower() != session:
            raise Unproven(f'{kind} event is not from the session this attempt started')
        if kind == 'system' and o.get('subtype') == 'init':
            if started: raise Unproven('provider events hold more than one session start')
            started = True
        elif not started and not (kind == 'system' and o.get('subtype') in BEFORE_INIT):
            raise Unproven(f'{kind} event before the session start')
        if kind == 'result':
            result = o
        elif kind == 'assistant':
            parent = o.get('parent_tool_use_id', '')
            if parent is not None and (not isinstance(parent, str) or not parent):
                raise Unproven('assistant event does not say whether a subagent wrote it')
            mid, model, texts = read_message(o)
            if author.setdefault(mid, (model, parent)) != (model, parent):
                raise Unproven('one message is attributed to two authors')
            if len(author) > 100000: raise Unproven('implausibly many messages in session')
            if parent is None:
                if mid != final_id: final_id, final_model, final_texts = mid, model, []
                final_texts = final_texts + [texts]
            if model == SYNTHETIC: continue
            seen = main if parent is None else sub
            if not seen or seen[-1] != model: seen.append(model)
    if result is None: raise Unproven('provider events end without a result')
    if not main: raise Unproven('no main assistant message names a model')
    if final_model == SYNTHETIC: raise Unproven('the final message was written by the CLI, not a model')
    if result.get('subtype') != 'success' or result.get('is_error') is not False:
        raise Unproven('the session did not end in success')
    answer = result.get('result')
    if not isinstance(answer, str) or not answer.strip(): raise Unproven('the result holds no answer')
    # The CLI reports the last text block; a message split over several events or blocks may be joined.
    last = final_texts[-1]
    if answer not in (last[-1] if last else None, ''.join(last), ''.join(t for ts in final_texts for t in ts)):
        raise Unproven('the result is not the text of the final message')
    return main, sub

def snapshot(name, model):
    """True when `model` is the dated snapshot (-YYYYMMDD) of the undated `name`."""
    if re.search(r'-\d{8}$', name) or not re.fullmatch(re.escape(name) + r'-\d{8}', model): return False
    try: datetime.datetime.strptime(model[-8:], '%Y%m%d')
    except ValueError: return False
    return True

def matches(requested, models):
    """True/false for a full model id; None for a name such as `opus` that names no exact model.

    `[1m]` selects a context size, not another model. A dated snapshot counts as
    the undated name it extends. Two different ids never both count."""
    want = requested.removesuffix('[1m]')
    if not want.startswith('claude-') or not MODEL.fullmatch(want): return None
    return len(set(models)) == 1 and (models[0] == want or snapshot(want, models[0]))

def observe(events, session, requested_model=''):
    out = {'observed_model': 'unknown', 'observed_models': [], 'observed_effort': 'unknown',
           'observed_source': 'claude-stream-events', 'observed_thread_id': '',
           'observed_model_matches_requested': None}
    def unproven(why): return {**out, 'observed_source': 'unavailable', 'observed_reason': why}
    if not UUID.fullmatch(session): return unproven('this attempt started no session of its own')
    session = session.lower()
    if not codex.regular(events): return unproven('provider events are not a regular file')
    try: main, sub = read_stream(events, session)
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
    ap.add_argument('--session-id', default='', help='the session id dispatch gave this attempt')
    ap.add_argument('--requested-model', default='')
    a = ap.parse_args()
    def expired(*_): raise codex.Expired
    signal.signal(signal.SIGALRM, expired); signal.alarm(codex.DEADLINE_S)
    print(json.dumps(observe(a.events, a.session_id, a.requested_model), separators=(',', ':')))

if __name__ == '__main__':
    try: main()
    except Exception as err:  # evidence must never fail a dispatch
        print(json.dumps({'observed_model': 'unknown', 'observed_source': 'unavailable', 'observed_reason': f'helper error: {type(err).__name__}'}))
