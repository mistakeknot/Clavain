"""Validate version 1 picker receipts."""

import re
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from .quota_io import (
    digest,
    loads,
    natural,
    now_ms,
    publish,
    require,
    run,
    stamp,
    trusted,
)

PIN = "99dec50712e078379689825d82f0d86f70884c4fe285e09dac57d0f38be506a8"
BANDS = ("surplus", "on_pace", "conserving", "hard_floor")
LABS = {"openai", "anthropic", "google"}
REVIEWS = {
    "review",
    "independent_review",
    "cross-lab-review",
    "critical_security_gates",
    "critical_merge_gates",
}
# Ship the same frozen Intercore exports used for compatibility replay.
# The digests pin the catalogs independently of host settings and caller data.
CONTRACT_SHA256 = "e4df8e8f456878562bf4233253a86b1a24c810b2f1715c905dbadb20097081b1"
# `ic` and Clavain install separately, so either may be one contract behind the
# other during an upgrade or a rollback. Drop this once no host runs that `ic`.
PREVIOUS_CONTRACT_SHA256 = (
    "481aa405a7962e0129cdc60b71ead5f2c78314a29ab554b325199d2a228d0685"
)


def contract(name="pick-v1.json", pinned=CONTRACT_SHA256):
    path = Path(__file__).resolve().parents[2] / "config/quota" / name
    try:
        with path.open("rb") as stream:
            data = stream.read(65537)
    except OSError:
        return {}, {}
    if digest(data) != pinned:
        # Owner revocation must still work when the catalog is unavailable.
        return {}, {}
    export = loads(data)
    if export["schema_version"] != 1 or export["policy_sha256"] != PIN:
        return {}, {}
    roles = {
        role: [(row["model"], row["worst_band"]) for row in spec["preferences"]]
        for role, spec in export["roles"].items()
    }
    return export["tuples"], roles


CONTRACTS = (
    contract(),
    contract("pick-v1-previous.json", PREVIOUS_CONTRACT_SHA256),
)
# Requests follow the current contract. MODELS also knows the previous seats, so
# a thread that still runs on one is recognized.
ROLES = CONTRACTS[0][1]
MODELS = (CONTRACTS[1][0] | CONTRACTS[0][0]) if ROLES else {}


def validate(intent):
    require(
        type(intent) is dict
        and set(intent) <= {"role", "excludeLab", "claudeOnly"}
        and isinstance(intent.get("role"), str)
        and intent["role"] in ROLES
        and (
            "excludeLab" not in intent
            or isinstance(intent["excludeLab"], str)
            and intent["excludeLab"] in LABS
        )
        and type(intent.get("claudeOnly", False)) is bool
        and (intent["role"] not in REVIEWS or "excludeLab" in intent)
        and not (intent.get("claudeOnly") and intent.get("excludeLab") == "anthropic"),
        "invalid_request",
    )


def compatible(intent, model, band):
    return any(fits(entry, intent, model, band) for entry in CONTRACTS)


def fits(entry, intent, model, band):
    models, roles = entry
    if model not in models or intent["role"] not in roles:
        return False
    row = models[model]
    bounds = dict(roles[intent["role"]])
    return (
        model in bounds
        and BANDS.index(band) <= BANDS.index(bounds[model])
        and row["lab"] != intent.get("excludeLab")
        and (not intent.get("claudeOnly") or row["lab"] == "anthropic")
    )


def rational(v):
    if v is None:
        return None
    require(
        type(v) is str and len(v) <= 2200 and re.fullmatch("[0-9]+(/[1-9][0-9]*)?", v)
    )
    n = Fraction(v)
    require(str(n) == v and 0 <= n <= 100)
    return n


def decode(raw, code, intent, labs, start, end):
    validate(intent)
    require(
        code in (0, 1)
        and raw.startswith(b"{")
        and raw.endswith((b"}", b"}\n"))
        and b"\n" not in raw[:-1]
    )
    r = loads(raw)
    require(
        set(r)
        == {
            "schema_version",
            "status",
            "reason",
            "policy_sha256",
            "policy_verified",
            "evaluated_at",
            "role",
            "exclude_lab",
            "claude_only",
            "fallback",
            "headroom",
            "selected",
        }
    )
    require(
        natural(r["schema_version"]) == 1
        and r["policy_verified"] is True
        and r["policy_sha256"] == PIN
        and r["evaluated_at"].endswith("Z")
        and start <= stamp(r["evaluated_at"]) <= end
        and r["role"] == intent["role"]
        and r["exclude_lab"] == intent.get("excludeLab", "")
        and r["claude_only"] is intent.get("claudeOnly", False)
        and type(r["fallback"]) is bool
    )
    h = r["headroom"]
    require(type(h) is dict and set(h) <= set(labs) <= LABS)
    if r["reason"] != "invalid_input":
        require(set(h) == set(labs))
    for lab, x in h.items():
        require(
            set(x)
            == {
                "pace_band",
                "five_supported",
                "eligible",
                "weekly_pct",
                "five_hour_pct",
            }
        )
        require(
            x["pace_band"] in BANDS
            and type(x["five_supported"]) is bool
            and type(x["eligible"]) is bool
        )
        week, five = rational(x["weekly_pct"]), rational(x["five_hour_pct"])
        require(x["five_supported"] or (lab != "google" and five is None))
        if x["eligible"]:
            require(
                week is not None
                and week > 10
                and (not x["five_supported"] or five is not None and five > 10)
                and x["pace_band"] != "hard_floor"
            )
    s = r["selected"]
    if code:
        require(
            s is None
            and not r["fallback"]
            and r["status"] == "hold"
            and r["reason"] in ("no_eligible_provider", "invalid_input")
        )
    else:
        require(
            r["status"] == "selected"
            and r["reason"] == "best_eligible"
            and type(s) is dict
        )
        model = s["model"]
        row = h[s["lab"]]
        require(
            row["eligible"]
            # One contract must explain the whole receipt.
            and any(
                fits(entry, intent, model, row["pace_band"])
                and s == dict(entry[0][model], pace_band=row["pace_band"])
                and r["fallback"] == (model != entry[1][r["role"]][0][0])
                for entry in CONTRACTS
            )
        )
    return r


def policy(profile):
    data = trusted(profile["policy"])
    require(digest(data) == PIN)
    return data


def pick(intent, bundle, profile, clock=now_ms):
    validate(intent)
    require(
        bundle.files
        and set(bundle.files) <= {"limits-file", "bb-pool-json", "neon-status-file"}
        and not {"limits-file", "bb-pool-json"} <= set(bundle.files)
    )
    argv = [profile["ic"], "route", "pick", "--role", intent["role"]]
    if "excludeLab" in intent:
        argv.extend(["--exclude-lab", intent["excludeLab"]])
    if intent.get("claudeOnly"):
        argv.append("--claude-only")
    with TemporaryDirectory(dir=profile["state"], prefix="sample-") as tmp:
        for name, data in {"policy": policy(profile), **bundle.files}.items():
            path = Path(tmp) / name
            publish(path, data)
            argv.extend(["--" + name, str(path)])
        start = clock()
        code, raw = run([*argv, "--json"], 2)
        return decode(raw, code, intent, bundle.samples, start, clock())
