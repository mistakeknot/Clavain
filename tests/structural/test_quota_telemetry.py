import os
import subprocess
from decimal import Decimal

import pytest
from clavain_selector import quota_telemetry as telemetry
from clavain_selector.quota_io import Hold, dumps, loads
from clavain_selector.quota_picker import PIN, decode
from clavain_selector.quota_snapshot import assemble
from clavain_selector.quota_state import Store
from quota_helpers import T, profile, wire


def test_exact():
    assert telemetry.fixed(Decimal("1e-8")) == "0.00000001"


def neon(label="Gemini 4 Neon"):
    status = wire()["neon"]
    desc = "Models within this group: " + label + ", Gemini 4 Carbon"
    group = {
        "name": "Gemini Models",
        "description": desc,
        "buckets": [
            {
                "id": "gemini-" + w["window"],
                "window": w["window"],
                "name": telemetry.NAMES[w["window"]],
                "remaining_fraction": Decimal(w["remaining"]),
                "reset_time": w["resets_at"],
            }
            for w in status["usage"]["windows"]
        ],
    }
    raw = {
        "status": "SUCCESS",
        "command": {"name": "usage", "data": {"groups": [group]}},
    }
    p = {
        "neonLabel": label,
        "groups": {"Gemini Models": desc},
        "extraUsage": status["extraUsage"],
        "evidence": status["evidence"]["google"],
    }
    return p, status, raw


@pytest.mark.parametrize("label", ["Gemini Neon", "Gemini 4 Neon"])
@pytest.mark.parametrize(
    "case",
    [
        "clean",
        "ambiguous",
        "missing",
        "dropped",
        "precision",
        "reset",
        "weekly",
        "overage",
        "name",
        "bucket",
    ],
)
def test_neon(monkeypatch, label, case):
    p, s, r = neon(label)
    groups = r["command"]["data"]["groups"]
    b = groups[0]["buckets"][0]
    if case == "ambiguous":
        groups.append(groups[0])
    elif case == "missing":
        del s["usage"]
    elif case == "dropped":
        s["usage"]["dropped"] = 1
    elif case == "precision":
        b["remaining_fraction"] = Decimal("0.9000000000000000001")
    elif case == "weekly":
        s["usage"]["windows"].pop()
    elif case == "reset":
        b["reset_time"] = s["usage"]["windows"][0]["resets_at"] = "2026-12-20T00:00:00Z"
    elif case == "overage":
        p["extraUsage"]["status"] = "enabled"
    elif case == "name":
        groups[0]["description"] += " extra"
    elif case == "bucket":
        b["id"] = "3p-weekly"
    monkeypatch.setattr(
        telemetry, "collect", lambda _, cmd: s if cmd == "status" else r
    )

    def read():
        return telemetry.read_neon(p, p["evidence"], lambda: T)

    if case == "clean":
        assert read() == wire()["neon"]
    else:
        with pytest.raises(
            (Hold, KeyError), match="neon_usage_dropped" if case == "dropped" else None
        ):
            read()


def test_collector_pinned(tmp_path, monkeypatch):
    from quota_helpers import executable

    monkeypatch.setenv("AGY", "other")
    monkeypatch.setenv("PATH", "other")
    p = {k: executable(tmp_path / k, "") for k in ("collector", "agy")}

    def check(argv, budget, env):
        assert budget == 4 and env == {"AGY": p["agy"], "TMPDIR": "/dev/shm"}
        assert (
            argv[0] == "/usr/bin/bwrap"
            and "--ro-bind" in argv
            and argv[-3:] == [p["collector"], "neon-status", "--json"]
        )
        return 0, b"{}"

    monkeypatch.setattr(telemetry, "run", check)
    assert telemetry.collect(p, "status") == {}
    with pytest.raises(Hold):
        telemetry.collect(p | {"agy": "relative"}, "status")


@pytest.mark.parametrize("bb", [True, False])
@pytest.mark.parametrize(
    "case", ["duplicate", "conflict", "extra", "partial", "missing", "denied"]
)
def test_pool(tmp_path, bb, case):
    p = profile(tmp_path, bb, "anthropic")
    a = p["pool"]["accounts"]
    if case == "duplicate":
        a.append(a[0].copy())
    elif case == "conflict":
        a.append(a[0] | {"inFlight": 10})
    elif case == "extra":
        a[2]["extraUsage"]["status"] = "allowed"
    elif case == "partial":
        a.pop()
    elif case == "missing":
        p["pool"]["complete"] = False
    elif case == "denied":
        if bb:
            a[1]["usageRestriction"] = "held"
        else:
            a[1]["limits"].append({"locked_reason": "held"})

    def build():
        return assemble(p, Store(p).prior()["labs"], lambda: T)

    if case == "duplicate":
        data = next(iter(build().files.values()))
        assert b"private" not in data and len(loads(data)["accounts"]) == 3
    else:
        with pytest.raises(Hold):
            build()


@pytest.mark.parametrize(
    "value", ["1e-999", "1e-1000", "1/2", "-1", "1.1", "0." + "1" * 39]
)
def test_range(value):
    with pytest.raises(Hold):
        telemetry.fixed(value)


# Optional, offline compatibility gate for an explicitly provisioned #83 build.
@pytest.mark.skipif(
    not os.getenv("QUOTA_TEST_IC"), reason="requires pinned Intercore replay kit"
)
@pytest.mark.parametrize("lab", ["openai", "anthropic", "google"])
@pytest.mark.parametrize(
    "case",
    [
        "fresh",
        "expiry",
        "stale",
        "proof",
        "extra",
        "governor",
        "low",
        "reserve",
        "above",
        "missing",
        "bb",
    ],
)
def test_replay(tmp_path, lab, case):
    p = profile(tmp_path, case == "bb", lab)
    p["pin"] = PIN
    if lab == "google":
        source = wire()["neon"]
        flag = "neon-status-file"
        q = source
        w = q["usage"]["windows"][1]
        account = source
    else:
        flag, data = next(
            iter(assemble(p, Store(p).prior()["labs"], lambda: T).files.items())
        )
        source = loads(data)
        account = source["accounts"][0]
        q = account.get("quota", account)
        w = q.get("windows", q.get("limitWindows"))[0]
    if case in ("expiry", "stale"):
        (q if lab == "google" else w)["observedAt"] -= 900000 + (case == "stale")
    if case == "proof":
        source["evidence"][lab]["observedAt"] -= 900001
    if case == "extra":
        account["extraUsage"]["observedAt"] -= 900001
    if case == "governor":
        source["evidence"][lab]["governor_level"] = 1
    if case in ("low", "reserve", "above"):
        if lab == "google":
            w["remaining"] = {
                "low": "0.1",
                "reserve": "0.3",
                "above": "0.300000000000000001",
            }[case]
        else:
            for a in source["accounts"]:
                a["quota"]["windows"][0]["utilization"] = (
                    "0.9" if case == "low" else "0.7"
                )
    if case == "missing":
        (q["usage"]["windows"] if lab == "google" else q["windows"]).pop()
    path = tmp_path / "snapshot"
    path.write_bytes(dumps(source))
    proc = subprocess.run(
        [
            os.environ["QUOTA_TEST_IC"],
            "route",
            "pick",
            "--role",
            "implementation",
            "--policy",
            os.environ["QUOTA_TEST_POLICY"],
            "--now",
            "2026-12-20T00:00:00Z",
            "--" + flag,
            str(path),
            "--json",
        ],
        check=False,
        capture_output=True,
        timeout=2,
    )
    r = decode(
        proc.stdout, proc.returncode, {"role": "implementation"}, {lab}, PIN, T, T
    )
    if case == "missing" and lab == "google":
        assert r["reason"] == "invalid_input"
        return
    h = r["headroom"][lab]
    ok = (
        case in ("fresh", "expiry", "above", "bb")
        or case == "reserve"
        and lab != "google"
    )
    assert h["eligible"] == ok
    assert (h["pace_band"] == "hard_floor") == (
        not ok and (lab != "google" or case in ("low", "governor"))
    )
    assert proc.returncode == int(
        not ok or lab == "openai" and h["pace_band"] != "surplus"
    )


def test_retain_earlier_exact_observation(monkeypatch):
    p, s, r = neon()
    r["observedAt"] = T - 900001
    monkeypatch.setattr(
        telemetry, "collect", lambda _, cmd: s if cmd == "status" else r
    )
    assert telemetry.read_neon(p, p["evidence"], lambda: T)["observedAt"] == T - 900001


def test_offset(monkeypatch):
    p, s, r = neon()
    s["usage"]["windows"][0]["resets_at"] = "2026-12-22T01:00:00+01:00"
    monkeypatch.setattr(
        telemetry, "collect", lambda _, cmd: s if cmd == "status" else r
    )
    assert (
        telemetry.read_neon(p, p["evidence"], lambda: T)["usage"]["windows"][0][
            "resets_at"
        ]
        == "2026-12-22T00:00:00Z"
    )
