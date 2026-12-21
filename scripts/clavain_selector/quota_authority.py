"""Trusted, request-bound host assertions. Never accept these as tool arguments."""

import os
import pwd
import re
import socket
import struct
from dataclasses import dataclass
from pathlib import Path

from .quota_io import MAX, digest, dumps, loads, natural, now_ms, require, trusted
from .quota_picker import LABS, MODELS, REVIEWS, policy, validate


def ref(*parts):
    return digest(dumps(parts))


def host():
    """One pre-authorized packet per request from a privileged local launcher."""
    with socket.socket(fileno=os.dup(3)) as channel:
        require(
            channel.family == socket.AF_UNIX and channel.type == socket.SOCK_SEQPACKET
        )
        _, uid, _ = struct.unpack(
            "3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        )
        require(uid == 0)
        channel.settimeout(1)
        claims = loads(channel.recv(MAX + 1))
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    base = loads(trusted(home / ".config/sylveste/route-authority.json", private=True))
    require(
        claims["configDigest"] == digest(dumps(base))
        and not base.keys() & claims.keys()
    )
    return RouteAuthority(base | claims)


@dataclass
class RouteAuthority:
    profile: dict
    clock: object = now_ms

    def __post_init__(self):
        # Revocation must remain possible even with a broken picker installation.
        if (
            self.profile.get("enabled") is True
            and self.profile.get("operation") != "route_opt_in"
        ):
            policy(self.profile)
            trusted(self.profile["ic"], executable=True)

    def authorize(self, operation, args):
        p = self.profile
        require(
            p["authenticated"] is True
            and p["local"] is True
            and p["operation"] == operation
            and p["inputDigest"] == ref(operation, args)
            and natural(p["issued"]) <= self.clock() <= natural(p["expires"])
        )
        for key in ("owner", "environment", "project", "parent", "requestKey"):
            require(type(p[key]) is str and p[key].strip())
        if operation == "route_opt_in":
            require(p["ownerAuthenticated"] is True)
        return ref(
            p["environment"], p["project"], p["owner"], p["parent"], p["requestKey"]
        )

    def check(self, intent):
        p = self.profile
        require(
            p["enabled"] is True
            and p["intent"] == intent
            and p["scopeVerified"] is True
        )
        if p["stop"] in ("scanner_stop", "refused"):
            require(False, p["stop"])
        require(p["stop"] is None and p["holds"] == [] and p["roleVerified"] is True)
        validate(intent)
        if intent["role"] in REVIEWS:
            require(
                p["producerVerified"] is True and p["producer"] == intent["excludeLab"]
            )
        require(type(p["claudeOnly"]) is bool)
        if p["claudeOnly"]:
            intent = intent | {"claudeOnly": True}
            validate(intent)
        policy(p)
        trusted(p["ic"], executable=True)
        return intent


def bind(selected, profile, catalog):
    model = selected["model"]
    row = MODELS[model]
    require(all(selected[k] == v for k, v in row.items()))
    require(profile["bindings"].keys() == LABS)
    b = profile["bindings"][row["lab"]]
    instance = b["instanceId"]
    require(
        re.fullmatch("[a-zA-Z0-9_-]{1,96}", instance)
        and b["enabled"] is True
        and b["consented"] is True
    )
    require(len({v["instanceId"] for v in profile["bindings"].values()}) == len(LABS))
    for k in ("environment", "project", "bindingEpoch"):
        require(b[k] == profile[k])
    for k in ("provider", "driverKind"):
        require(b[k] == row[k])
    require(b["models"][model] == row["options"])
    matches = [
        x for x in catalog if x["instanceId"] == instance and x["model"] == model
    ]
    require(len(matches) == 1)
    cap = matches[0]
    require(
        cap["driverKind"] == row["driverKind"]
        and cap["options"] == row["options"]
        and cap["effectiveOptions"] == row["options"]
        and cap["project"] == profile["project"]
        and cap["environment"] == profile["environment"]
    )
    for k in (
        "enabled",
        "childEligible",
        "crossProvider",
        "runtimeAllowed",
        "interactionAllowed",
        "toolsAllowed",
    ):
        require(cap[k] is True)
    return {
        "target": {
            "providerInstanceId": instance,
            "driverKind": row["driverKind"],
            "model": model,
            "options": row["options"],
        },
        "modelSelection": {
            "instanceId": instance,
            "model": model,
            "options": row["options"],
        },
    }


def admit(intent, receipt, binding, p, now, *, current=False):
    target = binding["target"]
    model = target["model"]
    proof = p["admissions"][model]
    require(
        proof["target"] == target
        and proof["generation"] == p["generation"]
        and proof["requestKey"] == p["requestKey"]
        and proof["intent"] == intent
        and proof["inputDigest"] == p["inputDigest"]
        and proof["bindingEpoch"] == p["bindingEpoch"]
        and proof["policy"] == receipt["policy_sha256"]
        and natural(proof["observedAt"])
        <= now
        <= min(p["expires"], natural(proof["expires"]))
        and now - proof["observedAt"] <= 900000
        and p["stop"] is None
        and p["holds"] == []
    )
    require(not p["namedModel"] or model == p["namedModel"])
    for k in (
        "payloadVerified",
        "restrictionsVerified",
        "isolationVerified",
        "noOverage",
        "quotaVerified",
        "deductionsVerified",
        "scansVerified",
        "holdsVerified",
        "egressVerified",
        "permissionsVerified",
    ):
        require(proof[k] is True)
    if p.get("source") == "bb":
        extra = proof["modelRestriction"]
        require(
            extra["confirmed"] is True
            and extra["model"] == model
            and extra["inventoryGeneration"] == p["inventoryGeneration"]
            and extra["generation"] == p["generation"]
            and 0 <= now - natural(extra["observedAt"]) <= 900000
            and now <= natural(extra["expires"])
        )
    if current and proof["status"] in ("measured_floor", "local_unavailable"):
        return proof["status"]
    require(proof["status"] == "eligible" and natural(proof["remainingUses"]) > 0)
    return "eligible"
