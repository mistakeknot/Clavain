import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from clavain_selector import quota_picker as picker
from clavain_selector.quota_io import Hold, loads, run
from clavain_selector.quota_snapshot import assemble
from clavain_selector.quota_state import Store
from quota_helpers import T, executable, profile, selected, wire


def test_contract():
    f = wire()
    assert picker.MODELS == f["models"]
    assert picker.ROLES == f["roles"]
    assert len(picker.ROLES) == 14 and len(picker.MODELS) == 5
    import yaml
    from quota_helpers import ROOT

    catalog = yaml.safe_load((ROOT / "config/routing.yaml").read_bytes())["dispatch"][
        "models"
    ]
    for model, row in picker.MODELS.items():
        assert catalog[model]["status"] == "active"
        assert catalog[model]["lab"] == row["lab"]
        assert catalog[model]["backend"] == row["provider"]
    for exit_code, key in enumerate(["selected", "held"]):
        row = f[key]
        assert (
            picker.decode(
                json.dumps(row).encode(),
                exit_code,
                {"role": row["role"]},
                {"google"},
                picker.PIN,
                T,
                T,
            )
            == row
        )


@pytest.mark.parametrize("key", list(wire()["selected"]))
def test_all_required(key):
    r = wire()["selected"]
    del r[key]
    with pytest.raises(Hold):
        picker.decode(
            json.dumps(r).encode(),
            0,
            {"role": "implementation"},
            {"google"},
            picker.PIN,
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
    ],
)
def test_mismatch(change):
    r = wire()["selected"] | change
    with pytest.raises(Hold):
        picker.decode(
            json.dumps(r).encode(),
            0,
            {"role": "implementation"},
            {"google"},
            picker.PIN,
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
def test_exec(tmp_path, code, monkeypatch):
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
