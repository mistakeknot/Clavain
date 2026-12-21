"""Private store for one trusted environment. No lock spans an external call."""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .quota_io import (
    MAX,
    digest,
    dumps,
    loads,
    natural,
    publish,
    require,
    sync_dir,
    trusted,
)
from .quota_picker import LABS


def private(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CREAT, 0o600)
    try:
        s = os.fstat(fd)
        require(
            stat.S_ISREG(s.st_mode)
            and s.st_nlink == 1
            and s.st_uid == os.geteuid()
            and stat.S_IMODE(s.st_mode) == 0o600
        )
        return fd
    except BaseException:
        os.close(fd)
        raise


class Store:
    def __init__(self, profile):
        self.root = Path(profile["state"])
        trusted(self.root, directory=True, private=True)
        self.environment = profile["environment"]
        self.minimum = profile["watermark"]
        self.audit_minimum = natural(profile["auditWatermark"])

    @contextmanager
    def lock(self):
        fd = private(self.root / "state.lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def prior(self):
        state = loads(trusted(self.root / "prior.json", private=True))
        require(
            natural(state["schema"]) == 1
            and state["environment"] == self.environment
            and natural(state["revision"]) >= natural(self.minimum)
            and state["labs"].keys() == LABS
        )
        for row in state["labs"].values():
            require(
                type(row["prior_hard_floor"]) is bool
                and type(row["five_supported"]) is bool
            )
            for k in ("generation", "sourceEpoch", "sourceSequence", "observedAt"):
                natural(row[k])
        return state

    def merge(self, revision, bundle, pick, now):
        require(
            pick["policy_verified"] is True
            and pick["reason"] in ("best_eligible", "no_eligible_provider")
        )
        with self.lock():
            state = self.prior()
            require(state["revision"] == revision, "conflict")
            for lab, h in pick["headroom"].items():
                old = state["labs"][lab]
                sample = bundle.samples[lab]
                meta = sample.metadata
                require(
                    meta["generation"] > old["generation"]
                    and meta["observedAt"] >= old["observedAt"]
                    and (meta["sourceEpoch"], meta["sourceSequence"])
                    > (old["sourceEpoch"], old["sourceSequence"]),
                    "conflict",
                )
                recovered = (
                    pick["status"] == "selected"
                    and h["eligible"]
                    and h["pace_band"] != "hard_floor"
                    and sample.complete
                    and sample.expires >= now
                    and sample.governor == 0
                    and (not old["five_supported"] or h["five_supported"])
                )
                state["labs"][lab] = dict(
                    meta,
                    five_supported=old["five_supported"] or h["five_supported"],
                    prior_hard_floor=h["pace_band"] == "hard_floor"
                    or old["prior_hard_floor"]
                    and not recovered,
                )
            state["revision"] += 1
            publish(self.root / "prior.json", dumps(state))
            return state["revision"]

    def events(self):
        try:
            raw = trusted(self.root / "receipts.jsonl", private=True)
        except FileNotFoundError:
            raw = b""
        require(not raw or raw.endswith(b"\n"))
        events = []
        previous = ""
        for line in raw.splitlines():
            event = loads(line)
            require(event["previous"] == previous and event["index"] == len(events))
            previous = event.pop("eventId")
            require(previous == digest(dumps(event)))
            events.append(event | {"eventId": previous})
        require(len(events) >= self.audit_minimum)
        return events

    def append(self, events, event):
        # Caller holds state.lock. Never forward host assertions, headroom or instances.
        event = dict(
            event,
            index=len(events),
            previous=events[-1]["eventId"] if events else "",
            schema=1,
        )
        event["eventId"] = digest(dumps(event))
        data = dumps(event) + b"\n"
        fd = private(self.root / "receipts.jsonl", os.O_APPEND | os.O_WRONLY)
        try:
            require(os.fstat(fd).st_size + len(data) <= MAX)
            require(os.write(fd, data) == len(data))
            os.fsync(fd)
        finally:
            os.close(fd)
        sync_dir(self.root)
        events.append(event)
        return event["eventId"]

    def begin(self, key, request, now):
        with self.lock():
            events = self.events()
            matches = [e for e in events if e.get("request") == key]
            if matches:
                require(matches[0]["input"] == request, "invalid_request")
                return matches[-1]["kind"]
            self.append(
                events,
                {"request": key, "input": request, "kind": "pending", "time": now},
            )
            return None

    def finish(self, key, kind, now, receipt):
        with self.lock():
            events = self.events()
            self.append(
                events, {"request": key, "kind": kind, "time": now, "receipt": receipt}
            )
