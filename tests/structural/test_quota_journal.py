"""Replay, integrity and crash boundaries for the private receipt journal."""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from clavain_selector import quota_state as state
from clavain_selector.quota_io import MAX, Hold, digest, dumps
from quota_helpers import T, profile


def test_rotation_at_four_mib(tmp_path):
    p = profile(tmp_path)
    store = state.Store(p)
    active = store.root / "receipts.jsonl"
    store.begin("first", "input", T)
    store.finish("first", "held", T, {"detail": "x" * (MAX - 560)})
    original = active.read_bytes()
    assert MAX - 200 < len(original) <= MAX
    assert store.begin("second", "input", T) is None
    store.finish("second", "selected", T, {})
    archive, = store.root.glob("receipts.*.jsonl")
    assert archive.read_bytes() == original
    for path in (archive, active):
        assert path.stat().st_mode & 0o777 == 0o600
        assert 0 < path.stat().st_size <= MAX
    reopened = state.Store(p | {"auditWatermark": 4})
    events = reopened.events()
    assert len(events) == 4
    previous = ""
    for i, event in enumerate(events):
        assert event["index"] == i and event["previous"] == previous
        previous = event.pop("eventId")
        assert previous == digest(dumps(event))
    assert reopened.begin("first", "input", T) == "held"
    assert reopened.begin("second", "input", T) == "selected"
    with pytest.raises(Hold):
        state.Store(p | {"auditWatermark": 5}).events()


@pytest.fixture
def small(tmp_path, monkeypatch):
    # A single pending event fits, two do not.
    monkeypatch.setattr(state, "MAX", 320)
    p = profile(tmp_path)
    store = state.Store(p)
    assert store.begin("first", "input", T) is None
    return p, store


@pytest.mark.parametrize("stage", ["rename", "sync_dir", "replace"])
@pytest.mark.parametrize("after", [False, True])
def test_rotation_interrupted(small, monkeypatch, stage, after):
    p, store = small
    target = state if stage == "sync_dir" else os
    original = getattr(target, stage)

    def interrupt(*args):
        if after:
            original(*args)
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(target, stage, interrupt)
        with pytest.raises(OSError, match="interrupted"):
            store.begin("next", "input", T)
    reopened = state.Store(p | {"auditWatermark": 1})
    assert reopened.begin("first", "input", T) == "pending"
    committed = stage == "replace" and after
    assert reopened.begin("next", "input", T) == ("pending" if committed else None)
    assert [e["request"] for e in reopened.events()] == ["first", "next"]


@pytest.mark.parametrize("segment", ["first", "middle", "tail"])
@pytest.mark.parametrize("damage", ["missing", "torn", "edited", "mode", "alias"])
def test_chain_damage_holds(small, segment, damage):
    p, store = small
    store.begin("second", "input", T)
    store.begin("third", "input", T)
    first, middle = sorted(store.root.glob("receipts.*.jsonl"))
    path = {"first": first, "middle": middle, "tail": store.root / "receipts.jsonl"}[segment]
    if damage == "missing":
        path.unlink()
    elif damage == "torn":
        path.write_bytes(path.read_bytes()[:-1])
    elif damage == "edited":
        path.write_bytes(path.read_bytes().replace(b"pending", b"changed"))
    elif damage == "mode":
        path.chmod(0o644)
    else:
        os.link(path, store.root / "alias")
    with pytest.raises(Hold):
        state.Store(p | {"auditWatermark": 3}).begin("fourth", "input", T)


@pytest.mark.parametrize("with_archive", [False, True])
def test_empty_active_recovers(tmp_path, with_archive):
    p = profile(tmp_path)
    store = state.Store(p)
    active = store.root / "receipts.jsonl"
    if with_archive:
        store.begin("first", "input", T)
        active.rename(store.archive(1))
    active.touch(mode=0o600)

    expected = ["first"] if with_archive else []
    with pytest.raises(Hold):
        state.Store(p | {"auditWatermark": len(expected) + 1}).events()
    assert store.begin("next", "input", T) is None
    assert [e["request"] for e in store.events()] == [*expected, "next"]


def test_empty_archive_holds(tmp_path):
    store = state.Store(profile(tmp_path))
    # Match the replay count so the filename check alone cannot cause the hold.
    store.archive(0).touch(mode=0o600)
    with pytest.raises(Hold):
        store.events()


def test_archive_name_must_match_count(small):
    _, store = small
    store.begin("second", "input", T)
    archive, = store.root.glob("receipts.*.jsonl")
    archive.rename(store.root / "receipts.0000000000000000009.jsonl")
    with pytest.raises(Hold):
        store.events()


def test_oversize_event_keeps_active_file(small):
    _, store = small
    active = store.root / "receipts.jsonl"
    original = active.read_bytes()
    with pytest.raises(Hold):
        store.begin("large", "x" * MAX, T)
    assert active.read_bytes() == original
    assert not list(store.root.glob("receipts.*.jsonl"))


def test_concurrent_rotation_preserves_replay(small):
    p, store = small
    keys = [str(i) for i in range(12)] * 2
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda key: state.Store(p).begin(key, "input", T), keys))
    assert results.count(None) == results.count("pending") == 12
    assert len(store.events()) == 13
    assert len(list(store.root.glob("receipts.*.jsonl"))) == 12
