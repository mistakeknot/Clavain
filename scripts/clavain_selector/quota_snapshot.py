"""One attested generation. Keep freshness separate from picker posture."""

from dataclasses import dataclass

from .quota_io import digest, dumps, natural, now_ms, require, stamp
from .quota_picker import LABS
from .quota_telemetry import PROVIDERS, WINDOWS, project_pool, read_neon


@dataclass(frozen=True)
class Sample:
    metadata: dict
    expires: int
    complete: bool
    governor: int


@dataclass(frozen=True)
class SnapshotBundle:
    files: dict
    samples: dict


def sample(profile, lab, wire, now):
    proof = wire["evidence"][lab]
    times = [proof["observedAt"]]
    resets = []
    complete = True
    if lab == "google":
        times.extend([wire["observedAt"], wire["extraUsage"]["observedAt"]])
        for row in wire["usage"]["windows"]:
            resets.append((stamp(row["resets_at"]), WINDOWS[row["window"]]))
    else:
        counts = []
        for row in wire["accounts"]:
            if PROVIDERS[row["provider"]] != lab:
                continue
            q = row.get("quota", row)
            times.extend([row["extraUsage"]["observedAt"], q["observedAt"]])
            windows = q.get("windows", q.get("limitWindows"))
            counts.append(len(windows))
            for w in windows:
                times.append(w["observedAt"])
                resets.append((w["resetAt"], w["windowMinutes"]))
        complete = min(counts) == 2 or max(counts) == 1 and not proof["five_supported"]
    require(max(times) <= now)
    complete = complete and all(
        now < reset <= now + mins * 60000 for reset, mins in resets
    )
    expiry = min(
        min(times) + 900000, min(r - 1 for r, _ in resets), natural(profile["expires"])
    )
    metadata = {
        k: natural(profile[k]) for k in ("generation", "sourceEpoch", "sourceSequence")
    }
    metadata.update(observedAt=min(times), fingerprint=digest(dumps(wire)))
    return Sample(metadata, expiry, complete, proof["governor_level"])


def assemble(profile, prior, clock=now_ms):
    require(
        profile["qualified"] is True
        and profile["generation"] == profile["inventoryGeneration"]
    )
    wires = {}
    if "pool" in profile:
        bb = profile["source"] == "bb"
        require(bb or profile["source"] == "limits")
        wires["bb-pool-json" if bb else "limits-file"] = project_pool(
            profile["pool"], prior, bb
        )
    if "neon" in profile:
        wires["neon-status-file"] = read_neon(profile["neon"], prior["google"], clock)
    now = clock()
    samples = {
        lab: sample(profile, lab, w, now)
        for w in wires.values()
        for lab in w["evidence"]
    }
    require(
        samples
        and (samples.keys() == LABS or profile.get("partial") == sorted(samples))
    )
    return SnapshotBundle({k: dumps(v) for k, v in wires.items()}, samples)
