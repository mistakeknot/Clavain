"""Project normalized quota observations."""

import re
from decimal import Decimal

from .quota_io import instant_ns, loads, natural, require, run, stamp, trusted

WINDOWS = {"weekly": 10080, "5h": 300}
NAMES = {"weekly": "Weekly Limit Remaining", "5h": "Five Hour Limit Remaining"}
PROVIDERS = {"claude": "anthropic", "codex": "openai"}


def decimal(value):
    require(type(value) in (str, int, Decimal))
    text = str(value)
    require(
        len(text) <= 40
        and re.fullmatch(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([Ee][+-]?0*[0-9]{1,3})?", text)
    )
    return Decimal(text)


def fixed(value):
    n = decimal(value)
    require(0 <= n <= 1 and not n.is_signed())
    text = format(n, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    require(len(text) <= 40)
    return text


def extra(row):
    require(row["status"] == "rejected")
    return {"status": "rejected", "observedAt": natural(row["observedAt"])}


def evidence(row, prior):
    result = {
        "observedAt": natural(row["observedAt"]),
        "governor_level": natural(row["governor_level"]),
    }
    for name in (
        "provider_floor_ok",
        "governor_ok",
        "five_supported",
        "prior_hard_floor",
    ):
        value = (prior if name in ("five_supported", "prior_hard_floor") else row)[name]
        require(type(value) is bool)
        result[name] = value
    return result


def allowed(status):
    return status if status in ("allowed", "allowed_warning") else "rejected"


def limit(row):
    if row is None:
        return None
    require(type(row) is dict and row.get("locked_reason") is None)
    out = {}
    if "status" in row:
        out["status"] = allowed(row["status"])
    for key in ("percent", "percent_precise", "utilization"):
        if key in row:
            out[key] = str(decimal(row[key]))
    if any(k in row for k in ("percent", "percent_precise", "severity")):
        require(
            row["severity"] in ("normal", "warning", "critical") and "percent" in out
        )
        for k in ("kind", "group"):
            require(isinstance(row[k], str) and row[k].strip())
        # The picker only tests these labels for presence. Never copy private names.
        out.update(
            kind=row["kind"]
            if row["kind"] in ("weekly_all", "weekly_scoped")
            else "scoped",
            group="restricted",
            severity=row["severity"],
        )
    require(out)
    return out


def project_pool(export, prior, bb=False):
    require(export["complete"] is True and export["principalVerified"] is True)
    members = {}
    for account in export["accounts"]:
        key = account["identity"]
        require(type(key) is str and key.strip() and type(account["enabled"]) is bool)
        require(key not in members or members[key] == account)
        members[key] = account
    require(
        set(members) == set(export["inventory"])
        and len(members) == len(export["inventory"])
    )
    rows = []
    proof = {}
    result = {"accounts": rows, "evidence": proof}
    if bb:
        require(export["accepting"] is True)
        result.update(accepting=True, routing={})
    for a in members.values():
        if not a["enabled"]:
            continue
        provider = a["provider"]
        lab = PROVIDERS[provider]
        proof[lab] = evidence(export["evidence"][lab], prior[lab])
        tier = a["subscriptionType"]
        require(
            isinstance(tier, str)
            and tier.strip()
            and (provider != "claude" or tier == "Ultra")
        )
        row = {
            "enabled": True,
            "provider": provider,
            "inFlight": natural(a["inFlight"]),
            "extraUsage": extra(a["extraUsage"]),
            "subscriptionType": "Ultra" if provider == "claude" else "approved",
        }
        q = a if bb else a["quota"]
        observed = natural(q["observedAt"])
        windows = []
        for w in q["limitWindows" if bb else "windows"]:
            windows.append(
                {
                    "windowMinutes": natural(w["windowMinutes"]),
                    "observedAt": natural(w["observedAt"]),
                    "resetAt": natural(w["resetAt"]),
                    "status": allowed(w["status"]),
                    "utilization": str(decimal(w["utilization"])),
                }
            )
        durations = sorted(w["windowMinutes"] for w in windows)
        require(durations in ([10080], [300, 10080]))
        if bb:
            require(
                export["routing"][provider] is True
                and a["status"] == "ready"
                and all(
                    a.get(k) is None for k in ("error", "heldUntil", "usageRestriction")
                )
            )
            result["routing"][provider] = True
            row.update(status="ready", observedAt=observed, limitWindows=windows)
        else:
            row["quota"] = {
                "status": allowed(q["status"]),
                "observedAt": observed,
                "windows": windows,
            }
            if provider == "claude":
                require(type(a["limits"]) is list)
                row["limits"] = [limit(x) for x in a["limits"]]
        rows.append(row)
    for lab in proof:
        require(
            sum(PROVIDERS[r["provider"]] == lab for r in rows)
            == (3 if lab == "anthropic" else 1)
        )
    require(rows)
    return result


def collect(profile, command):
    agy = trusted(profile["agy"], executable=True)
    argv = (
        [agy, "-p", "/usage", "--output-format", "json"]
        if command == "usage"
        else [trusted(profile["collector"], executable=True), "neon-status", "--json"]
    )
    # Both commands can otherwise write history. No writable or direct-only fallback.
    code, data = run(
        [
            "/usr/bin/bwrap",
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/dev/shm",
            "--chdir",
            "/",
            "--",
            *argv,
        ],
        4,
        {"AGY": agy, "TMPDIR": "/dev/shm"},
    )
    require(code == 0)
    return loads(data)


def buckets(doc, profile):
    command = doc["command"]
    require(doc["status"] == "SUCCESS" and command["name"] == "usage")
    groups = {}
    for group in command["data"]["groups"]:
        name = group["name"]
        require(
            name not in groups and name in ("Gemini Models", "Claude and GPT models")
        )
        require(group["description"] == profile["groups"][name])
        groups[name] = group
        if name != "Gemini Models":
            for b in group["buckets"]:
                require(b["window"] in WINDOWS and b["id"] == "3p-" + b["window"])
    g = groups["Gemini Models"]
    prefix = "Models within this group:"
    require(g["description"].startswith(prefix))
    names = [s.strip() for s in g["description"][len(prefix) :].split(",")]
    require(
        len(names) == len(set(names))
        and all(names)
        and profile["neonLabel"] in ("Gemini 4 Neon", "Gemini Neon")
        and profile["neonLabel"] in names
    )
    found = {}
    for b in g["buckets"]:
        k = b["window"]
        require(k not in found and b["id"] == "gemini-" + k and b["name"] == NAMES[k])
        require(type(b["remaining_fraction"]) in (int, Decimal))
        found[k] = (fixed(b["remaining_fraction"]), b["reset_time"])
    require(found.keys() == WINDOWS.keys())
    return found


def read_neon(profile, prior, clock):
    start = clock()
    doc = collect(profile, "status")
    usage = doc["usage"]
    require(natural(usage["dropped"]) == 0, "neon_usage_dropped")
    require(
        doc["state"] == "available"
        and usage["state"] == "ok"
        and len(usage["windows"]) == 2
    )
    raw = collect(profile, "usage")
    actual = buckets(raw, profile)
    end = clock()
    require(start <= end <= start + 10000)
    observations = [natural(source.get("observedAt", start)) for source in (raw, doc)]
    require(max(observations) <= end)
    observed = min(observations)
    rows = {}
    for w in usage["windows"]:
        k = w["window"]
        n, reset = actual[k]
        require(
            k not in rows
            and fixed(w["remaining"]) == n
            and instant_ns(reset) == instant_ns(w["resets_at"])
        )
        require(end < stamp(reset) <= start + WINDOWS[k] * 60000)
        rows[k] = {"window": k, "remaining": n, "resets_at": reset}
    return {
        "state": "available",
        "observedAt": min(observed, start),
        "extraUsage": extra(profile["extraUsage"]),
        "evidence": {"google": evidence(profile["evidence"], prior)},
        "usage": {"state": "ok", "dropped": 0, "windows": list(rows.values())},
    }
