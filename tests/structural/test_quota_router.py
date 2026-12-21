import pytest
from clavain_selector import quota_router as router


@pytest.mark.parametrize("target", [None, {}, {"options": {}}, "{}", ""])
def test_ambiguous(target):
    assert (
        router.route_pick({"target": target, "role": "implementation"})["code"]
        == "invalid_request"
    )


import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from clavain_selector.quota_authority import bind
from clavain_selector.quota_io import Hold
from clavain_selector.quota_picker import REVIEWS
from clavain_selector.quota_router_mcp import handle
from quota_helpers import ROOT, T, authority, wire

REQUEST = {"role": "implementation"}


@pytest.mark.parametrize("model", wire()["models"])
def test_mapping(tmp_path, model):
    p = authority(tmp_path).profile
    row = wire()["models"][model]
    b = bind(row, p, p["catalog"])
    assert b["target"] == p["admissions"][model]["target"]
    assert b["modelSelection"] == {
        "instanceId": "example-" + row["lab"],
        "model": model,
        "options": row["options"],
    }


@pytest.mark.parametrize("role", sorted(REVIEWS))
def test_review(tmp_path, role):
    auth = authority(tmp_path)
    assert router.route_pick({"role": role}, auth)["code"] == "invalid_request"
    req = {"role": role, "excludeLab": "google"}
    auth.profile.update(intent=req, producer="openai", producerVerified=True)
    with pytest.raises(Hold):
        auth.check(req)
    auth.profile["producer"] = "google"
    assert auth.check(req) == req


@pytest.mark.parametrize(
    "field,value",
    [
        ("options", {}),
        ("effectiveOptions", {"extra": "value"}),
        ("model", "near"),
        ("instanceId", "wrong"),
        ("driverKind", "wrong"),
        ("project", "other"),
        ("runtimeAllowed", False),
        ("interactionAllowed", False),
        ("childEligible", False),
    ],
)
def test_veto(tmp_path, field, value):
    auth = authority(tmp_path)
    for row in auth.profile["catalog"]:
        row[field] = value
    assert router.route_pick(REQUEST, auth)["status"] == "hold"


@pytest.mark.parametrize(
    "change",
    [
        {"authenticated": False},
        {"local": False},
        {"stop": "scanner_stop"},
        {"stop": "refused"},
        {"holds": ["pending"]},
        {"enabled": False},
        {"namedModel": "unknown"},
    ],
)
def test_denied(tmp_path, change):
    auth = authority(tmp_path)
    auth.profile.update(change)
    result = router.route_pick(REQUEST, auth)
    assert result["status"] == "hold" and "target" not in result


@pytest.mark.parametrize("case", ["fresh", "stale", "absent", "wrong", "denied"])
def test_bb(tmp_path, case):
    auth = authority(tmp_path, True)
    model = "gpt-6.3-astra"
    if case != "absent":
        auth.profile["admissions"][model]["modelRestriction"] = {
            "model": model if case != "wrong" else "other",
            "generation": 1,
            "inventoryGeneration": 1,
            "confirmed": case != "denied",
            "observedAt": T - 900001 if case == "stale" else T,
            "expires": T + 1000,
        }
    assert ("target" in router.route_pick(REQUEST, auth)) == (case == "fresh")


def test_replay(tmp_path):
    auth = authority(tmp_path)
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda _: router.route_pick(REQUEST, auth), range(3)))
    assert sum("target" in r for r in results) == 1
    assert router.route_pick(REQUEST, auth)["receipt"]["previous"] == "selected"
    path = Path(auth.profile["state"]) / "receipts.jsonl"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not any(
        k in path.read_text() for k in ("pct", "example-", "private", "InstanceId")
    )
    path.write_bytes(path.read_bytes() + b"{")
    assert "target" not in router.route_pick(REQUEST, auth)


def test_mcp(tmp_path):
    msg = {
        "id": 1,
        "jsonrpc": "2.0",
        "method": "tools/call",
        "params": {"name": "route_pick", "arguments": REQUEST},
    }
    value = handle(msg, authority(tmp_path))
    assert json.loads(value["result"]["content"][0]["text"])["status"] == "selected"
    msg["params"]["name"] = "route_opt_in"
    assert "error" in handle(msg)


def test_no_custody():
    paths = (
        list((ROOT / "scripts/clavain_selector").glob("quota*.py"))
        + list((ROOT / "tests/structural").glob("*quota*.py"))
        + list((ROOT / "tests/fixtures/quota").glob("*"))
    )
    assert paths and all("bal" + "veda" not in p.read_text().lower() for p in paths)
