#!/usr/bin/env python3
"""Replay Clavain allocation decisions from a JSON capture."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys


REVIEW_ROLES = {"plan-review", "validation", "cross-lab-review"}
FORECAST_ROLES = {"routine-execution", "deep-execution", "coordination"}
AUTHORITY_ROLES = {"main-integrator", "release-authority"}
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                       r"(\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def object_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON object key")
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError("non-finite JSON number")


def obj(value, field):
    require(isinstance(value, dict), f"{field} must be an object")
    return value


def array(value, field):
    require(isinstance(value, list), f"{field} must be an array")
    return value


def name(value, field):
    require(isinstance(value, str) and value and value == value.strip(), f"invalid {field}")
    return value


def number(value, field, low=0, high=None):
    require(type(value) is int and low <= value and (high is None or value <= high),
            f"invalid {field}")
    return value


def timestamp(value, field):
    require(isinstance(value, str) and TIMESTAMP.fullmatch(value), f"invalid {field}")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError(f"invalid {field}") from None


def indexed(rows, field):
    result = {}
    for row in array(rows, field):
        key = name(obj(row, field).get("id"), f"{field}.id")
        require(key not in result, f"duplicate {field}.id")
        result[key] = row
    return result


def observed_at(row, at):
    seen = timestamp(row.get("observed_at"), "observed_at")
    expires = timestamp(row.get("valid_until"), "valid_until")
    require(seen < expires, "observation must expire after observed_at")
    return seen <= at < expires


def hosts_at(rows, at):
    hosts = {key: row.copy() for key, row in indexed(rows, "hosts").items()}
    for host in hosts.values():
        host["fresh"] = observed_at(host, at)
        host["free_slots"] = number(host.get("free_slots"), "free_slots")
        for capability in array(host.get("capabilities"), "capabilities"):
            name(capability, "capability")
        for profile, quota_ids in obj(host.get("profiles", {}), "profiles").items():
            name(profile, "profile_ref")
            for quota_id in array(quota_ids, "quota window ids"):
                name(quota_id, "quota window id")
            require(len(set(quota_ids)) == len(quota_ids), "duplicate quota window id")
    return hosts


def quotas_at(rows, at):
    quotas = {key: row.copy() for key, row in indexed(rows, "quotas").items()}
    for quota in quotas.values():
        name(quota.get("backend"), "quota.backend")
        resets_at = timestamp(quota.get("resets_at"), "resets_at")
        quota["fresh"] = observed_at(quota, at) and at < resets_at
        number(quota.get("limit_bps"), "limit_bps", 1, 10000)
        number(quota.get("used_bps"), "used_bps", 0, 10000)
        if quota.get("forecast_burn_bps") is not None:
            number(quota["forecast_burn_bps"], "forecast_burn_bps")
    return quotas


def profiles(route, job, reasons):
    if route["requested_role"] != job["role"]:
        reasons.add("route_role_mismatch")
        return []
    primary = obj(route.get("profile"), "profile")
    protected = job["role"] in REVIEW_ROLES or primary.get("role") in REVIEW_ROLES
    if protected and (not job.get("producer_model") or
                      job["producer_model"] != route.get("producer_model")):
        reasons.add("route_producer_mismatch")
        return []
    if not re.fullmatch(r"[a-f0-9]{64}", route.get("policy_hash") or ""):
        reasons.add("missing_policy_hash")
        return []
    if job["role"] in AUTHORITY_ROLES:
        reasons.add("authority_role")
        return []

    excluded = {name(obj(row, "excluded profile").get("profile_ref"), "profile_ref")
                for row in array(route.get("excluded", []), "excluded")}
    entries = [route]
    if job["role"] in FORECAST_ROLES and primary.get("role") == job["role"]:
        entries.extend(array(route.get("fallback_chain", []), "fallback_chain"))
    allowed = []
    seen = set()
    for entry in entries:
        ref = name(obj(entry, "route entry").get("profile_ref"), "profile_ref")
        require(ref not in seen, "duplicate resolved profile_ref")
        seen.add(ref)
        profile = obj(entry.get("profile"), "profile")
        for field in ("role", "model", "model_identity", "backend", "reasoning_effort"):
            name(profile.get(field), f"profile.{field}")
        if entry is not route and profile["role"] != job["role"]:
            reasons.add("fallback_role_mismatch")
        elif ref in excluded:
            reasons.add("profile_excluded")
        elif profile["role"] in AUTHORITY_ROLES:
            reasons.add("authority_role")
        elif protected and profile["model_identity"] == job["producer_model"]:
            reasons.add("producer_model_conflict")
        else:
            allowed.append((ref, profile))
    return allowed


def placement(host, ref, profile, quotas, costs, use_forecast):
    if "compute" not in host["capabilities"]:
        return "no_compute_capability", None
    if not host["fresh"]:
        return "stale_host", None
    if host["free_slots"] == 0:
        return "no_free_slot", None

    ids = host.get("profiles", {}).get(ref)
    if not ids or any(key not in quotas for key in ids):
        return "missing_quota", None
    if any(quotas[key]["backend"] != profile["backend"] for key in ids):
        return "quota_backend_mismatch", None
    if any(not quotas[key]["fresh"] for key in ids):
        return "stale_quota", None
    if any(key not in costs for key in ids):
        return "missing_cost", None

    remaining = {key: quotas[key]["limit_bps"] - quotas[key]["used_bps"] - costs[key]
                 for key in ids}
    if min(remaining.values()) < 0:
        return "quota_exhausted", None
    forecast_slack = None
    if use_forecast:
        if any(quotas[key].get("forecast_burn_bps") is None for key in ids):
            return "missing_forecast", None
        forecast_slack = min(remaining[key] - quotas[key]["forecast_burn_bps"] for key in ids)
    return None, (forecast_slack, remaining)


def propose(job, route, hosts, quotas):
    reasons = set()
    if route is None:
        return {"status": "wait"}, ["missing_route"]
    eligible = profiles(route, job, reasons)
    if not hosts:
        reasons.add("missing_inventory")
    costs = obj(job.get("cost_bps", {}), "cost_bps")
    for cost in costs.values():
        number(cost, "cost_bps", 1, 10000)

    by_backend = {}
    for rank, (ref, profile) in enumerate(eligible):
        backend = profile["backend"]
        if backend in by_backend:
            continue
        use_forecast = job["role"] in FORECAST_ROLES and profile["role"] == job["role"]
        choices = []
        for machine, host in sorted(hosts.items()):
            if ref not in host.get("profiles", {}):
                reasons.add("profile_unavailable")
                continue
            reason, evidence = placement(host, ref, profile, quotas, costs, use_forecast)
            if reason is not None:
                reasons.add(reason)
                continue
            forecast_slack, remaining = evidence
            # Forecast orders eligible placements. Quota consumption uses measured usage.
            score = (-forecast_slack, -min(remaining.values())) if use_forecast else (0, 0)
            choices.append((score, rank, machine, remaining, forecast_slack))
        if choices:
            by_backend[backend] = (*min(choices), ref, profile)
    if not by_backend:
        return {"status": "wait"}, sorted(reasons)

    _, _, machine, remaining, forecast_slack, ref, profile = min(by_backend.values())
    hosts[machine]["free_slots"] -= 1
    for key in remaining:
        quotas[key]["used_bps"] += costs[key]
    return {
        "status": "assigned", "machine": machine, "model": profile["model"],
        "effort": profile["reasoning_effort"], "profile_ref": ref,
        "remaining_quota_bps": remaining, "forecast_slack_bps": forecast_slack,
    }, ["forecast_headroom" if forecast_slack is not None else "resolved_primary"]


def recorded_decision(value):
    if value is None:
        return None
    status = obj(value, "recorded").get("status")
    if status == "wait":
        return {"status": "wait"}
    require(status == "assigned", "invalid recorded.status")
    return {"status": status, **{key: name(value.get(key), f"recorded.{key}")
                                  for key in ("machine", "model", "effort")}}


def replay_snapshot(snapshot, at, routes):
    hosts = hosts_at(snapshot.get("hosts", []), at)
    quotas = quotas_at(snapshot.get("quotas", []), at)
    queue = []
    for job_id, job in indexed(snapshot.get("jobs"), "jobs").items():
        name(job.get("role"), "job.role")
        priority = number(job.get("priority"), "priority", 0, 4)
        enqueued_at = timestamp(job.get("enqueued_at"), "enqueued_at")
        require(enqueued_at <= at, "job enqueued after snapshot")
        queue.append((priority, enqueued_at, job_id, job))

    jobs = []
    for priority, _, job_id, job in sorted(queue):
        route_ref = job.get("route")
        route = routes.get(name(route_ref, "job.route")) if route_ref is not None else None
        proposed, reasons = propose(job, route, hosts, quotas)
        recorded = recorded_decision(job.get("recorded"))
        comparison = "unrecorded"
        if recorded is not None:
            comparison = "match" if recorded == {key: proposed.get(key) for key in recorded} else "changed"
        jobs.append({
            "id": job_id, "priority": priority, "role": job["role"],
            "policy_hash": route.get("policy_hash") if route else None,
            "route": route_ref, "recorded": recorded, "proposed": proposed,
            "comparison": comparison, "reasons": reasons,
        })
    return {"id": snapshot["id"], "at": at.isoformat().replace("+00:00", "Z"), "jobs": jobs}


def replay(capture):
    require(type(obj(capture, "capture").get("schema_version")) is int and
            capture["schema_version"] == 1, "expected schema_version 1")
    routes = obj(capture.get("routes", {}), "routes")
    for ref, route in routes.items():
        name(ref, "route id")
        name(obj(route, "route").get("requested_role"), "requested_role")
        if route.get("policy_hash") is not None:
            name(route["policy_hash"], "policy_hash")
    snapshots = sorted((timestamp(row.get("at"), "snapshot.at"), key, row)
                       for key, row in indexed(capture.get("snapshots"), "snapshots").items())
    results = [replay_snapshot(row, at, routes) for at, _, row in snapshots]
    counts = Counter(job["comparison"] for row in results for job in row["jobs"])
    return {
        "schema_version": 1, "snapshots": results,
        "summary": {key: counts[key] for key in ("match", "changed", "unrecorded")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", help="JSON capture path, or - for stdin")
    args = parser.parse_args()
    try:
        source = sys.stdin.read() if args.capture == "-" else Path(args.capture).read_text(encoding="utf-8")
        capture = json.loads(source, object_pairs_hook=object_fields, parse_constant=reject_constant)
        report = replay(capture)
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
