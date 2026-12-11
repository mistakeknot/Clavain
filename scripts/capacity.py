"""Portable execution headroom. Scores are observations, never admission decisions."""
from datetime import datetime, timezone
import json
import math
import os
import re
import stat

SOURCE = 'capacity-v1'
STALE_MS = 30 * 60 * 1000
MAX_BYTES = 65536
SLUG = re.compile(r'[a-z][a-z0-9_-]{0,47}')
FIELDS = {'backend', 'family', 'score', 'observed_at', 'reset_at'}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate field')
    return obj


def _validate(doc):
    if (not isinstance(doc, dict) or set(doc) != {'version', 'offers'}
            or type(doc['version']) is not int or doc['version'] != 1
            or not isinstance(doc['offers'], list) or len(doc['offers']) > 128):
        raise ValueError('invalid document')
    seen = set()
    for row in doc['offers']:
        if not isinstance(row, dict) or row.keys() - FIELDS:
            raise ValueError('invalid offer')
        for name in ('backend', 'family'):
            if name == 'family' and name not in row:
                continue
            if not isinstance(row.get(name), str) or not SLUG.fullmatch(row[name]):
                raise ValueError('invalid slug')
        key = row['backend'], row.get('family')
        if key in seen:
            raise ValueError('duplicate offer')
        seen.add(key)
        score = row['score']
        if score is not None and (type(score) not in (int, float) or not 0 <= score <= 1
                                  or not math.isfinite(score)):
            raise ValueError('invalid score')
        for name in ('observed_at', 'reset_at'):
            if name == 'reset_at' and name not in row:
                continue
            value = row[name]
            if value is None and name == 'observed_at' and score is None:
                continue
            if type(value) is not int or not 0 < value <= 253402300799999:
                raise ValueError('invalid timestamp')


def unknown(reason):
    return {'source': SOURCE, 'status': 'unknown', 'reason': reason,
            'snapshot_at': None, 'document': {'version': 1, 'offers': []}}


def evaluate(document, now):
    """Recheck the original observation at each decision, even after successful intake."""
    try:
        _validate(document)
    except (KeyError, ValueError, TypeError):
        return unknown('invalid')
    rows = []
    times = []
    for row in document['offers']:
        seen = row['observed_at']
        if (seen is None or not 0 <= now - seen <= STALE_MS
                or ('reset_at' in row and row['reset_at'] <= now)):
            row = dict(row, score=None)
        if row['score'] is not None:
            times.append(seen)
        rows.append(row)
    snapshot = unknown('no-fresh-scores')
    snapshot['document']['offers'] = rows
    if times:
        snapshot.update(status='known', snapshot_at=datetime.fromtimestamp(
            min(times) / 1000, timezone.utc).isoformat())
        del snapshot['reason']
    return snapshot


def read_capacity(path, now):
    """Only read a bounded regular file. Do not wait on pipes or echo input on failure."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return unknown('unavailable')
        flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                return unknown('unavailable')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                data = stream.read(MAX_BYTES + 1)
        finally:
            os.close(fd)
        if len(data) > MAX_BYTES:
            return unknown('oversize')
        return evaluate(json.loads(data.decode('utf-8'), object_pairs_hook=_unique), now)
    except (OSError, ValueError, RecursionError):
        return unknown('unavailable')
