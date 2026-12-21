import json
from hashlib import sha256
from pathlib import Path

import pytest
from clavain_selector import quota_picker

ROOT = Path(__file__).resolve().parents[2]
T = 1797724800000


def wire():
    return json.loads((ROOT / "config/quota/pick-v1.json").read_text())


def neon_sample():
    return json.loads((ROOT / "tests/fixtures/quota/neon.json").read_text())


@pytest.fixture
def synthetic_policy(monkeypatch):
    monkeypatch.setattr(quota_picker, "PIN", sha256(b"test policy").hexdigest())


def profile(tmp_path, bb=False, lab="openai"):
    root = tmp_path / "state"
    root.mkdir(mode=0o700, exist_ok=True)
    prior = root / "prior.json"
    labs = {
        name: {
            "generation": 0,
            "sourceEpoch": 0,
            "sourceSequence": 0,
            "observedAt": 0,
            "prior_hard_floor": True,
            "five_supported": True,
        }
        for name in ("google", "openai", "anthropic")
    }
    prior.write_text(
        json.dumps({"schema": 1, "environment": "local", "revision": 0, "labs": labs})
    )
    prior.chmod(0o600)
    policy = tmp_path / "policy"
    policy.write_bytes(b"test policy")
    policy.chmod(0o600)

    provider = "codex" if lab == "openai" else "claude"
    rows = []
    for i in range(1 if lab == "openai" else 3):
        a = {
            "identity": "private" + str(i),
            "provider": provider,
            "enabled": True,
            "subscriptionType": "Ultra",
            "inFlight": 0,
            "extraUsage": {"status": "rejected", "observedAt": T},
        }
        windows = [
            {
                "windowMinutes": m,
                "status": "allowed",
                "observedAt": T,
                "resetAt": T + m * 30000,
                "utilization": "0.1",
            }
            for m in [300, 10080]
        ]
        if bb:
            a.update(status="ready", observedAt=T, limitWindows=windows)
        else:
            a.update(
                quota={"status": "allowed", "observedAt": T, "windows": windows},
                limits=[
                    None,
                    {
                        "kind": "weekly_scoped",
                        "group": "private",
                        "percent": 10,
                        "severity": "normal",
                    },
                ],
            )
        rows.append(a)
    pool = {
        "complete": True,
        "principalVerified": True,
        "inventory": [a["identity"] for a in rows],
        "accounts": rows,
        "accepting": True,
        "routing": {provider: True},
        "evidence": {lab: neon_sample()["evidence"]["google"]},
    }
    return {
        "state": str(root),
        "environment": "local",
        "watermark": 0,
        "auditWatermark": 0,
        "policy": str(policy),
        "source": "bb" if bb else "limits",
        "pool": pool,
        "qualified": True,
        "generation": 1,
        "sourceEpoch": 1,
        "sourceSequence": 1,
        "inventoryGeneration": 1,
        "expires": T + 999999,
        "partial": [lab],
    }


def executable(path, body):
    path.write_text("#!/usr/bin/python3\n" + body)
    path.chmod(0o700)
    return str(path)


def selected(p, model="gpt-6.3-astra", role="implementation"):
    f = wire()
    r = f["receipts"]["selected"]
    s = f["tuples"][model]
    r.update(
        selected=dict(s, pace_band="surplus"),
        role=role,
        policy_sha256=quota_picker.PIN,
        fallback=f["roles"][role]["preferences"][0]["model"] != model,
        headroom={
            s["lab"]: dict(
                r["headroom"]["google"],
                pace_band="surplus",
                weekly_pct="90",
                five_hour_pct="80",
            )
        },
    )
    return r


def fake(p, tmp_path, r):
    p["ic"] = executable(tmp_path / "ic", f"print({json.dumps(r)!r})")


def authority(tmp_path, bb=False):
    from clavain_selector.quota_authority import RouteAuthority, ref

    p = profile(tmp_path, bb)
    request = {"role": "implementation"}
    p.update(
        owner="owner",
        parent="parent",
        project="project",
        requestKey="request",
        operation="route_pick",
        local=True,
        inputDigest=ref("route_pick", request),
        issued=T,
        authenticated=True,
        enabled=True,
        scopeVerified=True,
        roleVerified=True,
        intent=request,
        claudeOnly=False,
        stop=None,
        holds=[],
        namedModel=None,
        bindingEpoch=1,
        bindings={},
        admissions={},
        catalog=[],
    )
    shared = {k: p[k] for k in ("project", "environment", "bindingEpoch")}
    for model, row in wire()["tuples"].items():
        instance = "example-" + row["lab"]
        binding = p["bindings"].setdefault(
            row["lab"],
            dict(
                shared,
                provider=row["provider"],
                driverKind=row["driverKind"],
                instanceId=instance,
                enabled=True,
                consented=True,
                models={},
            ),
        )
        binding["models"][model] = row["options"]
        p["catalog"].append(
            dict(
                shared,
                instanceId=instance,
                enabled=True,
                driverKind=row["driverKind"],
                model=model,
                options=row["options"],
                effectiveOptions=row["options"],
                childEligible=True,
                crossProvider=True,
                runtimeAllowed=True,
                interactionAllowed=True,
                toolsAllowed=True,
            )
        )
        target = {
            "providerInstanceId": instance,
            "driverKind": row["driverKind"],
            "model": model,
            "options": row["options"],
        }
        p["admissions"][model] = {
            "target": target,
            "generation": 1,
            "requestKey": p["requestKey"],
            "intent": request,
            "inputDigest": p["inputDigest"],
            "bindingEpoch": 1,
            "policy": quota_picker.PIN,
            "observedAt": T,
            "expires": T + 10000,
            "status": "eligible",
            "remainingUses": 1,
            "payloadVerified": True,
            "restrictionsVerified": True,
            "isolationVerified": True,
            "noOverage": True,
            "quotaVerified": True,
            "deductionsVerified": True,
            "scansVerified": True,
            "holdsVerified": True,
            "egressVerified": True,
            "permissionsVerified": True,
        }
    fake(p, tmp_path, selected(p))
    return RouteAuthority(p, lambda: T)
