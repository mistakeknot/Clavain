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

PIN = "e80848efe387606274aff652b33058a1dfefe300ac54126346422b7e3b7a0d44"
BANDS = ("surplus", "on_pace", "conserving", "hard_floor")
LABS = {"openai", "anthropic", "google"}
REVIEWS = {
    "review",
    "independent_review",
    "cross-lab-review",
    "critical_security_gates",
    "critical_merge_gates",
}
# Exported from Intercore #83 preferences. These validate the tuple, never rank it.
MODELS = {
    "claude-fable-5-2": {
        "driverKind": "claudeAgent",
        "lab": "anthropic",
        "model": "claude-fable-5-2",
        "options": {"effort": "high"},
        "provider": "claude",
    },
    "claude-opus-5-5": {
        "driverKind": "claudeAgent",
        "lab": "anthropic",
        "model": "claude-opus-5-5",
        "options": {"effort": "high"},
        "provider": "claude",
    },
    "claude-sonnet-5-5": {
        "driverKind": "claudeAgent",
        "lab": "anthropic",
        "model": "claude-sonnet-5-5",
        "options": {"effort": "high"},
        "provider": "claude",
    },
    "gemini-4-neon": {
        "driverKind": "antigravity",
        "lab": "google",
        "model": "gemini-4-neon",
        "options": {"thought_level": "high"},
        "provider": "google_neon",
    },
    "gpt-6.3-astra": {
        "driverKind": "codex",
        "lab": "openai",
        "model": "gpt-6.3-astra",
        "options": {"reasoningEffort": "high"},
        "provider": "codex",
    },
}
ROLES = {
    "architecture": [
        ["gpt-6.3-astra", "conserving"],
        ["claude-fable-5-2", "conserving"],
    ],
    "complex_judgment": [["claude-opus-5-5", "on_pace"], ["gpt-6.3-astra", "on_pace"]],
    "critical_merge_gates": [
        ["claude-opus-5-5", "conserving"],
        ["gpt-6.3-astra", "conserving"],
        ["gemini-4-neon", "conserving"],
    ],
    "critical_security_gates": [
        ["claude-opus-5-5", "conserving"],
        ["gpt-6.3-astra", "conserving"],
        ["gemini-4-neon", "conserving"],
    ],
    "cross-lab-review": [
        ["claude-opus-5-5", "conserving"],
        ["gpt-6.3-astra", "conserving"],
        ["gemini-4-neon", "conserving"],
    ],
    "fable": [["claude-fable-5-2", "on_pace"]],
    "implementation": [
        ["gemini-4-neon", "conserving"],
        ["claude-sonnet-5-5", "conserving"],
        ["gpt-6.3-astra", "surplus"],
    ],
    "independent_review": [
        ["claude-opus-5-5", "conserving"],
        ["gpt-6.3-astra", "conserving"],
        ["gemini-4-neon", "conserving"],
    ],
    "notion-direct-mcp": [["claude-sonnet-5-5", "conserving"]],
    "research": [
        ["gemini-4-neon", "conserving"],
        ["claude-sonnet-5-5", "conserving"],
        ["gpt-6.3-astra", "surplus"],
    ],
    "review": [
        ["claude-opus-5-5", "conserving"],
        ["gpt-6.3-astra", "conserving"],
        ["gemini-4-neon", "conserving"],
    ],
    "routine-execution": [
        ["gemini-4-neon", "conserving"],
        ["claude-sonnet-5-5", "conserving"],
        ["gpt-6.3-astra", "surplus"],
    ],
    "security_and_high_blast_radius": [
        ["claude-opus-5-5", "on_pace"],
        ["gpt-6.3-astra", "on_pace"],
    ],
    "security_contracts": [
        ["claude-opus-5-5", "surplus"],
        ["gpt-6.3-astra", "on_pace"],
    ],
}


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
    row = MODELS[model]
    bounds = dict(ROLES[intent["role"]])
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


def decode(raw, code, intent, labs, pin, start, end):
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
        and r["policy_sha256"] == pin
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
            and s == dict(MODELS[model], pace_band=row["pace_band"])
            and compatible(intent, model, row["pace_band"])
        )
        require(r["fallback"] == (model != ROLES[r["role"]][0][0]))
    return r


def policy(profile):
    data = trusted(profile["policy"])
    require(digest(data) == profile.get("pin", PIN))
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
        return decode(
            raw, code, intent, bundle.samples, profile.get("pin", PIN), start, clock()
        )
