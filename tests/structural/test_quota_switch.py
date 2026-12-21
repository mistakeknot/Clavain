from pathlib import Path

import pytest
from clavain_selector.quota_authority import bind, ref
from clavain_selector.quota_picker import MODELS
from clavain_selector.quota_router import respond
from clavain_selector.quota_state import Store
from clavain_selector.quota_switch import decide
from quota_helpers import T, authority, fake, profile, selected, synthetic_policy

pytestmark = pytest.mark.usefixtures("synthetic_policy")


def boundary():
    return {
        "time": T,
        "turn": 1,
        "run": "one",
        "generation": 1,
        "status": "idle",
        "activeRunId": None,
        "pendingRequestCount": 0,
        "latestRun": "one",
        "completedAt": T,
        "ordinary": True,
        "quiescent": True,
        "complete": True,
        "localOwner": True,
        "unprotected": True,
        "descendantsClear": True,
        "deliveryClear": True,
        "noQueuedInput": True,
        "historyVerified": True,
        "selectionVerified": True,
    }


def test_immediate():
    state = {
        "enabled": True,
        "pin": False,
        "operations": {},
        "lastTime": T - 60000,
        "lastTurn": 0,
    }
    assert (
        decide(boundary(), "measured_floor", "gemini-4-neon", state)["status"]
        == "recommend"
    )


ASTRA = "gpt-6.3-astra"
SONNET = "claude-sonnet-5-6"
NEON = "gemini-4-neon"
OPUS = "claude-opus-5-6"


def active():
    return {"enabled": True, "pin": False, "operations": {}, "current": ASTRA}


@pytest.mark.parametrize(
    "old,new",
    [(a, b) for a in (ASTRA, SONNET, NEON) for b in (ASTRA, SONNET, NEON) if a != b]
    + [(SONNET, OPUS)],
)
@pytest.mark.parametrize(
    "proof,expected",
    [
        ("measured_floor", "recommend"),
        ("local_unavailable", "recommend"),
        ("eligible", "stay"),
        ("unknown", "hold"),
    ],
)
def test_pairs(old, new, proof, expected):
    state = active() | {"current": old, "lastTime": T - 60000, "lastTurn": 0}
    assert decide(boundary(), proof, new, state)["status"] == expected
    assert decide(boundary(), proof, new, state)["status"] == "hold"
    assert state["lastTurn"] == 0


@pytest.mark.parametrize(
    "minutes,turns,expected",
    [(1800000, 3, "recommend"), (1799999, 3, "stay"), (1800000, 2, "stay")],
)
def test_cooldown(minutes, turns, expected):
    state = active() | {"lastTime": T - minutes, "lastTurn": 0}
    first = boundary() | {"turn": turns - 1}
    assert decide(first, "eligible", NEON, state)["status"] == "stay"
    second = first | {"turn": turns, "run": "two", "latestRun": "two", "generation": 2}
    assert decide(second, "eligible", NEON, state)["status"] == expected


@pytest.mark.parametrize(
    "status",
    ["preparing", "queued", "starting", "running", "waiting", "failed", "unknown"],
)
def test_busy(status):
    assert (
        decide(boundary() | {"status": status}, "measured_floor", NEON, active())[
            "status"
        ]
        == "busy"
    )


@pytest.mark.parametrize(
    "k",
    [k for k, v in boundary().items() if v is True]
    + ["activeRunId", "pendingRequestCount"],
)
def test_incomplete(k):
    assert (
        decide(
            boundary()
            | {k: 1 if k in ("pendingRequestCount", "activeRunId") else False},
            "measured_floor",
            NEON,
            active(),
        )["status"]
        == "busy"
    )


def test_streak():
    state = active()
    for i, (winner, status) in enumerate(
        [
            (NEON, "stay"),
            (SONNET, "stay"),
            (SONNET, "recommend"),
            (ASTRA, "stay"),
            (SONNET, "stay"),
        ],
        1,
    ):
        b = boundary() | {
            "turn": i,
            "generation": i,
            "run": str(i),
            "latestRun": str(i),
        }
        assert decide(b, "eligible", winner, state)["status"] == status
    assert decide(boundary(), "eligible", NEON, state)["status"] == "hold"


def owner(auth, action, **fields):
    request = dict(threadId="parent", action=action, **fields)
    auth.profile.update(
        operation="route_opt_in", inputDigest=ref("route_opt_in", request)
    )
    return respond("route_opt_in", request, auth)


def setup(tmp_path):
    auth = authority(tmp_path)
    p = auth.profile
    p.update(
        current=bind(MODELS[SONNET], p, p["catalog"])["modelSelection"],
        destinations=[ASTRA, SONNET],
        ownerAuthenticated=True,
        identityVerified=True,
        mandatedPin=False,
        consentVerified=True,
    )
    return auth


@pytest.mark.parametrize("kind", ["failed", "delivery_uncertain", "pending"])
@pytest.mark.parametrize("resolved", [True, False])
def test_re_enable(tmp_path, kind, resolved):
    auth = setup(tmp_path)
    p = auth.profile
    assert owner(auth, "status")["status"] == "off"
    assert owner(auth, "enable", revision=0)["status"] == "on"
    for event in ["pending", kind] if kind != "pending" else ["pending"]:
        p["outcome"] = {"verified": True, "operation": "opaque", "kind": event}
        assert owner(auth, "outcome")["status"] == "recorded"
    rev = owner(auth, "disable", revision=0)["revision"]
    assert owner(auth, "enable", revision=0)["status"] == "hold"
    op = ref("opaque")
    p["reconciliation"] = {
        op: {
            "operation": op,
            "verified": True,
            "observed": p["current"],
            "outcome": "no_send" if resolved else "unknown",
            "use": "unused",
        }
    }
    result = owner(auth, "enable", revision=rev)
    assert result["blocked"] == (kind == "pending" or not resolved)
    events = Store(p).events()
    assert events[-1]["kind"] == ("enable" if result["blocked"] else "reconciled")
    assert kind in [e["kind"] for e in events]


def test_pin(tmp_path):
    auth = setup(tmp_path)
    owner(auth, "pin")
    rev = owner(auth, "disable")["revision"]
    assert owner(auth, "enable", revision=rev)["status"] == "hold"
    assert owner(auth, "enable", revision=rev, releasePin=True)["status"] == "on"
    auth.profile["ownerAuthenticated"] = False
    assert owner(auth, "disable")["status"] == "hold"


def test_torn(tmp_path):
    auth = setup(tmp_path)
    owner(auth, "enable", revision=0)
    root = Path(auth.profile["state"])
    file = root / "receipts.jsonl"
    old = file.read_bytes()
    file.write_bytes(old + b"{")
    assert owner(auth, "disable")["status"] == "hold"
    file.write_bytes(old)
    assert owner(auth, "status")["status"] == "off"


def switch(auth):
    p = auth.profile
    args = {"threadId": "parent"}
    p.update(
        operation="route_switch_check", inputDigest=ref("route_switch_check", args)
    )
    for proof in p["admissions"].values():
        proof.update(
            inputDigest=p["inputDigest"],
            generation=p["generation"],
            requestKey=p["requestKey"],
        )
    return respond("route_switch_check", args, auth)


@pytest.mark.parametrize(
    "case",
    [
        "fresh",
        "stale",
        "retained",
        "automatic",
        "busy",
        "disabled",
        "no_destination",
        "eligible",
    ],
)
def test_advisory(tmp_path, case):
    auth = setup(tmp_path)
    p = auth.profile
    other = tmp_path / "other"
    other.mkdir()
    pool = profile(other, False, "anthropic")["pool"]
    for a in pool["accounts"]:
        a["identity"] += "x"
    p["pool"]["accounts"].extend(pool["accounts"])
    p["pool"]["inventory"] = [a["identity"] for a in p["pool"]["accounts"]]
    p["pool"]["evidence"].update(pool["evidence"])
    p.update(partial=["anthropic", "openai"], boundary=boundary(), consent=1)
    if case == "no_destination":
        p["destinations"] = [SONNET]
    if case != "disabled":
        assert owner(auth, "enable", revision=0)["status"] == "on"
    p["automatic"] = case == "automatic"
    if case == "busy":
        p["boundary"]["status"] = "waiting"
    if case == "stale":
        p["pool"]["accounts"][1]["extraUsage"]["observedAt"] -= 900001
    r = selected(p)
    floor = case != "eligible"
    p["admissions"][SONNET]["status"] = "measured_floor" if floor else "eligible"
    r["headroom"]["anthropic"] = {
        "pace_band": "hard_floor" if floor else "conserving",
        "five_supported": True,
        "eligible": not floor,
        "weekly_pct": "90" if case in ("retained", "eligible") else "10",
        "five_hour_pct": "80",
    }
    fake(p, tmp_path, r)
    result = switch(auth)
    assert result["status"] == {
        "fresh": "recommend",
        "busy": "busy",
        "disabled": "off",
        "eligible": "stay",
    }.get(case, "hold")
    if case == "fresh":
        assert (
            result["modelSelection"]
            == bind(MODELS[ASTRA], p, p["catalog"])["modelSelection"]
        )
        assert result["automatic"] == "atomic_boundary_unavailable"
        assert "modelSelection" not in switch(auth)
        audit = (Path(p["state"]) / "receipts.jsonl").read_text()
        assert all(
            s not in audit
            for s in ("private", "instanceId", "example-", "pct", "parent")
        )
    if case == "automatic":
        assert result["reason"] == "atomic_boundary_unavailable"


def test_a_thread_on_an_unmapped_model_is_held_in_place(tmp_path):
    auth = setup(tmp_path)
    p = auth.profile
    p.update(boundary=boundary(), consent=1)
    assert owner(auth, "enable", revision=0)["status"] == "on"
    p["current"] = p["current"] | {"model": "claude-sonnet-5-5"}
    result = switch(auth)
    assert result["status"] == "hold"
    assert "modelSelection" not in result


def test_release_survives_disable(tmp_path):
    auth = setup(tmp_path)
    rev = owner(auth, "pin")["revision"]
    assert owner(auth, "enable", revision=rev, releasePin=True)["status"] == "on"
    owner(auth, "disable")
    assert not owner(auth, "status")["pin"]


def test_gaps():
    state = active()
    decide(boundary(), "eligible", NEON, state)
    next_run = boundary() | {
        "run": "three",
        "latestRun": "three",
        "turn": 3,
        "generation": 3,
    }
    assert decide(next_run, "eligible", NEON, state)["status"] == "hold"


def test_pin_survives_audit_failure_and_disable(tmp_path):
    auth = setup(tmp_path)
    owner(auth, "enable", revision=0)
    file = Path(auth.profile["state"]) / "receipts.jsonl"
    old = file.read_bytes()
    file.write_bytes(old + b"{")
    for action in ("pin", "disable"):
        assert owner(auth, action)["status"] == "hold"
    file.write_bytes(old)
    assert owner(auth, "status")["pin"]


def test_started_requires_commit(tmp_path):
    auth = setup(tmp_path)
    owner(auth, "enable", revision=0)
    outcome = {
        "verified": True,
        "operation": "opaque",
        "kind": "pending",
        "time": T,
        "turn": 1,
        "model": ASTRA,
    }
    auth.profile["outcome"] = outcome
    for kind, want in (
        ("pending", "recorded"),
        ("started", "hold"),
        ("committed", "recorded"),
        ("started", "recorded"),
        ("started", "hold"),
    ):
        outcome["kind"] = kind
        assert owner(auth, "outcome")["status"] == want
