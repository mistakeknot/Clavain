"""Private store for one trusted environment. No lock spans an external call."""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from .quota_io import dumps, loads, natural, publish, require, trusted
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
