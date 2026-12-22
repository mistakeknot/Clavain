import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from clavain_selector import quota_picker as picker
from clavain_selector.quota_io import Hold, loads, run
from clavain_selector.quota_snapshot import assemble
from clavain_selector.quota_state import Store
from quota_helpers import T, executable, profile, selected, synthetic_policy, wire


def test_runtime_catalog_without_tests(tmp_path, monkeypatch):
    from hashlib import sha256
    from quota_helpers import ROOT

    path = Path("config/quota/pick-v1.json")
    data = (ROOT / path).read_bytes()
    assert sha256(data).hexdigest() == picker.CONTRACT_SHA256
    assert picker.PIN == "99dec50712e078379689825d82f0d86f70884c4fe285e09dac57d0f38be506a8"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_bytes(data)
    monkeypatch.setattr(picker, "__file__", str(tmp_path / "scripts/pkg/quota_picker.py"))
    assert picker.contract() == picker.CONTRACTS[0]
    (tmp_path / path).write_bytes(data + b" ")
    assert picker.contract() == ({}, {})


def test_guide_names_the_export_in_use():
    from quota_helpers import ROOT

    guide = (ROOT / "docs/reference/quota-router.md").read_text()
    assert dict(_guide_exports(guide)) == {
        "config/quota/pick-v1.json": picker.CONTRACT_SHA256,
        "config/quota/pick-v1-previous.json": picker.PREVIOUS_CONTRACT_SHA256,
    }
    link = r"/intercore/blob/[0-9a-f]{40}/internal/routing/testdata/pick-v1\.json"
    assert len(set(re.findall(link, guide))) == 2


def _guide_exports(guide):
    return re.findall(r"^\| `(config/quota/[^`]+)` \| `([0-9a-f]{64})` \|", guide, re.M)


_READ_RECEIPTS = """
import json, sys
from clavain_selector import quota_picker as picker
from clavain_selector.quota_io import Hold
for receipt in json.load(sys.stdin):
    at = picker.stamp(receipt["evaluated_at"])
    try:
        picker.decode(json.dumps(receipt).encode(), 0, {"role": receipt["role"]},
                      {"anthropic": {}}, at, at)
        print("read")
    except Hold as held:
        print(held)
"""


@pytest.mark.parametrize("missing,expected", [
    (None, ["read", "read"]),
    ("config/quota/pick-v1-previous.json", ["read", "provider_unavailable"]),
])
def test_the_installed_layout_in_the_guide_reads_both_contracts(tmp_path, missing, expected):
    """Copy only what the guide says to retain, then read receipts from that copy."""
    import shutil
    import subprocess
    import sys

    from quota_helpers import ROOT

    shutil.copytree(ROOT / "scripts/clavain_selector", tmp_path / "scripts/clavain_selector",
                    ignore=shutil.ignore_patterns("__pycache__"))
    guide = (ROOT / "docs/reference/quota-router.md").read_text()
    for name, _ in _guide_exports(guide):
        if name != missing:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, tmp_path / name)
    receipts = []
    for entry, model in zip(picker.CONTRACTS, ("claude-sonnet-5-6", "claude-sonnet-5-5")):
        role = next(r for r, seats in entry[1].items()
                    if r not in picker.REVIEWS and model in dict(seats))
        receipts.append(_receipt(entry, role, model))
    code = f"import sys; sys.path.insert(0, {str(tmp_path / 'scripts')!r})\n{_READ_RECEIPTS}"
    done = subprocess.run([sys.executable, "-I", "-c", code], input=json.dumps(receipts),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == expected


def test_both_reviewed_contracts_load():
    current, previous = picker.CONTRACTS
    assert "claude-sonnet-5-6" in current[0] and "claude-sonnet-5-5" not in current[0]
    assert "claude-sonnet-5-5" in previous[0] and "claude-sonnet-5-6" not in previous[0]
    # A thread on a previous seat is still recognized, but nothing else is.
    assert set(picker.MODELS) == set(current[0]) | set(previous[0])


@pytest.mark.parametrize("role", ["complex_judgment", "security_contracts", "security_and_high_blast_radius"])
def test_policy_bound_opus_roles_wait_for_ratification(role):
    models = [model for model, _ in picker.ROLES[role]]
    assert "claude-opus-5-5" in models and "claude-opus-5-6" not in models


def _receipt(contract, role, model, **changes):
    models, roles = contract
    row = dict(models[model], pace_band="on_pace")
    headroom = {"pace_band": "on_pace", "five_supported": True, "eligible": True,
                "weekly_pct": "80", "five_hour_pct": "80"}
    receipt = {
        "schema_version": 1, "status": "selected", "reason": "best_eligible",
        "policy_sha256": picker.PIN, "policy_verified": True,
        "evaluated_at": "2026-12-20T00:00:00Z", "role": role, "exclude_lab": "",
        "claude_only": False, "fallback": model != roles[role][0][0],
        "headroom": {"anthropic": headroom}, "selected": row,
    }
    return receipt | changes


def _decode(receipt):
    at = picker.stamp(receipt["evaluated_at"])
    return picker.decode(json.dumps(receipt).encode(), 0, {"role": receipt["role"]},
                         {"anthropic": {}}, at, at)


@pytest.mark.parametrize("which,model", [(0, "claude-sonnet-5-6"), (1, "claude-sonnet-5-5")])
def test_a_receipt_from_either_contract_is_read(which, model):
    entry = picker.CONTRACTS[which]
    role = next(r for r, seats in entry[1].items()
                if r not in picker.REVIEWS and model in dict(seats))
    receipt = _receipt(entry, role, model)
    assert _decode(receipt) == receipt
    with pytest.raises(Hold):
        _decode(_receipt(entry, role, model, fallback=not receipt["fallback"]))
    unknown = dict(receipt["selected"], model="claude-sonnet-5-99")
    with pytest.raises((Hold, KeyError)):
        _decode(receipt | {"selected": unknown})


def test_profile_cannot_authorize_its_own_policy(tmp_path):
    from hashlib import sha256

    p = profile(tmp_path)
    p["pin"] = sha256(Path(p["policy"]).read_bytes()).hexdigest()
    assert p["pin"] != picker.PIN
    with pytest.raises(Hold):
        picker.policy(p)


def test_profile_cannot_change_binding_epoch():
    from clavain_selector.quota_switch import binding_epoch

    p = {"bindingEpoch": 4, "bindings": {}}
    assert binding_epoch(p | {"pin": "other"}) == binding_epoch(p)


@pytest.mark.parametrize("window", ["weekly_pct", "five_hour_pct"])
@pytest.mark.parametrize("pct", ["10", "1000000000000000001/100000000000000000", "20"])
def test_neon_eligibility_requires_strictly_above_ten(window, pct):
    r = wire()["receipts"]["selected"]
    r["headroom"]["google"][window] = pct
    args = (json.dumps(r).encode(), 0, {"role": r["role"]}, {"google"}, T, T)
    if pct == "10":
        with pytest.raises(Hold):
            picker.decode(*args)
    else:
        assert picker.decode(*args) == r


def test_contract():
    f = wire()
    assert picker.CONTRACTS[0][0] == f["tuples"]
    assert f["policy_sha256"] == picker.PIN
    assert f["band_order"] == {band: i for i, band in enumerate(picker.BANDS)}
    for role, spec in f["roles"].items():
        assert spec["requires_exclude_lab"] == (role in picker.REVIEWS)
        assert spec["preferences"] == [
            {"model": model, "worst_band": band} for model, band in picker.ROLES[role]
        ]
    assert len(picker.ROLES) == 14 and len(f["tuples"]) == 5
    import yaml
    from quota_helpers import ROOT

    catalog = yaml.safe_load((ROOT / "config/routing.yaml").read_bytes())["dispatch"][
        "models"
    ]
    for model, row in picker.MODELS.items():
        assert catalog[model]["status"] == "active"
        assert catalog[model]["lab"] == row["lab"]
        assert catalog[model]["backend"] == row["provider"]
    for exit_code, key in enumerate(["selected", "hold"]):
        row = f["receipts"][key]
        assert (
            picker.decode(
                json.dumps(row).encode(),
                exit_code,
                {"role": row["role"]},
                {"google"},
                T,
                T,
            )
            == row
        )


@pytest.mark.parametrize("key", list(wire()["receipts"]["selected"]))
def test_all_required(key):
    r = wire()["receipts"]["selected"]
    del r[key]
    with pytest.raises(Hold):
        picker.decode(
            json.dumps(r).encode(),
            0,
            {"role": "implementation"},
            {"google"},
            T,
            T,
        )


@pytest.mark.parametrize(
    "change",
    [
        {"policy_verified": False},
        {"schema_version": True},
        {"fallback": True},
        {"extra": 1},
        {"selected": None},
        {"claude_only": 0},
        {"policy_sha256": "other"},
        {"policy_sha256": "e80848efe387606274aff652b33058a1dfefe300ac54126346422b7e3b7a0d44"},
    ],
)
def test_mismatch(change):
    r = wire()["receipts"]["selected"] | change
    with pytest.raises(Hold):
        picker.decode(
            json.dumps(r).encode(),
            0,
            {"role": "implementation"},
            {"google"},
            T,
            T,
        )


@pytest.mark.parametrize(
    "bad", ["-1", "1.5", "2/4", "1/0", "01", "101", "1e5", 1, True]
)
def test_noncanonical(bad):
    with pytest.raises(Hold):
        picker.rational(bad)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a":1,"a":2}',
        b'{"n":1e309}',
        b'{"n":NaN}',
        b"{}{}",
        b'{"x":' + 64 * b"[" + 64 * b"]" + b"}",
    ],
)
def test_strict(raw):
    with pytest.raises((Hold, ValueError)):
        loads(raw)


@pytest.mark.parametrize(
    "kind", ["fifo", "link", "component", "changed", "alias", "oversize"]
)
def test_pin(tmp_path, kind):
    p = profile(tmp_path)
    path = Path(p["policy"])
    if kind == "component":
        (tmp_path / "alias").symlink_to(tmp_path)
        p["policy"] = str(tmp_path / "alias" / "policy")
    elif kind == "alias":
        os.link(path, tmp_path / "alias")
    elif kind == "fifo":
        path.unlink()
        os.mkfifo(path)
    elif kind == "link":
        path.unlink()
        path.symlink_to(tmp_path / "state/prior.json")
    else:
        path.write_bytes(b"x" * (1 if kind == "changed" else 4194305))
    with pytest.raises((Hold, OSError)):
        picker.policy(p)


@pytest.mark.parametrize("code", [0, 1, 2, 3, -9, 9])
def test_exec(tmp_path, code, monkeypatch, synthetic_policy):
    p = profile(tmp_path)
    monkeypatch.setenv("AGY", "unexpected")
    monkeypatch.setenv("PATH", "unexpected")
    bundle = assemble(p, Store(p).prior()["labs"], lambda: T)
    r = selected(p)
    if code == 1:
        r.update(
            status="hold", reason="no_eligible_provider", fallback=False, selected=None
        )
        r["headroom"]["openai"]["eligible"] = False
    p["ic"] = executable(
        tmp_path / "ic",
        f"""
import sys,os,stat
a=sys.argv[1:]
assert a[:5]==["route","pick","--role","implementation","--policy"] and a[6]=="--limits-file" and a[8:]==["--json"]
assert "AGY" not in os.environ and os.environ["PATH"]=="/usr/bin:/bin"
for path in [a[5],a[7]]:
    assert stat.S_IMODE(os.stat(path).st_mode)==0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode)==0o700
    assert "private" not in open(path).read()
if {code}<0: os.kill(os.getpid(),9)
print({json.dumps(r)!r})
sys.exit({code})
""",
    )

    def invoke():
        return picker.pick({"role": "implementation"}, bundle, p, lambda: T)

    if code in (0, 1):
        assert invoke() == r
    else:
        with pytest.raises(Hold):
            invoke()
    assert not list(Path(p["state"]).glob("sample-*"))


@pytest.mark.parametrize(
    "body",
    [
        "import os; os.write(1,b'x'*65537)",
        "import os; os.write(2,b'x'*65537)",
        "import os,time; os.fork(); time.sleep(20)",
    ],
)
def test_limits(tmp_path, body):
    with pytest.raises(Hold):
        run([executable(tmp_path / "bad", body)], 0.2)


def test_cas(tmp_path):
    p = profile(tmp_path)
    store = Store(p)
    old = store.prior()
    bundle = assemble(p, old["labs"], lambda: T)
    r = selected(p)

    def merge(_):
        try:
            return store.merge(0, bundle, r, T)
        except Hold:
            return None

    with ThreadPoolExecutor(2) as pool:
        assert set(pool.map(merge, range(2))) == {1, None}
    new = Store(p).prior()
    assert not new["labs"]["openai"]["prior_hard_floor"]
    assert new["labs"]["google"] == old["labs"]["google"]
    with pytest.raises(Hold):
        store.merge(1, bundle, r, T)
    with pytest.raises(Hold):
        Store(p | {"watermark": 2}).prior()


@pytest.mark.parametrize(
    "reason", ["invalid_input", "no_eligible_provider", "best_eligible"]
)
def test_sticky(tmp_path, reason):
    p = profile(tmp_path)
    store = Store(p)
    bundle = assemble(p, store.prior()["labs"], lambda: T)
    r = selected(p)
    if reason != "best_eligible":
        r.update(reason=reason, status="hold", selected=None, fallback=False)
    if reason == "invalid_input":
        with pytest.raises(Hold):
            store.merge(0, bundle, r, T)
        assert store.prior()["revision"] == 0
    else:
        store.merge(0, bundle, r, T)
    assert store.prior()["labs"]["openai"]["prior_hard_floor"] == (
        reason != "best_eligible"
    )
