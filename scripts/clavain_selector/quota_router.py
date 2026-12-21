"""Host-scoped quota router."""

import sys

from .quota_authority import admit, bind, host
from .quota_io import FRAME, Hold, dumps, loads, require
from .quota_picker import pick, validate
from .quota_snapshot import assemble
from .quota_state import Store


def held(error):
    reason = (
        error.args[0]
        if isinstance(error, Hold) and error.args
        else "provider_unavailable"
    )
    code = (
        reason
        if reason in ("invalid_request", "refused", "scanner_stop")
        else "provider_unavailable"
    )
    return {
        "status": "hold",
        "code": code,
        "reason": reason,
        "receipt": {"outcome": "held", "reason": reason},
    }


def evaluate(authority, store, intent):
    p = authority.profile
    prior = store.prior()
    bundle = assemble(p, prior["labs"], authority.clock)
    result = pick(intent, bundle, p, authority.clock)
    require(result["reason"] != "invalid_input")
    now = authority.clock()
    store.merge(prior["revision"], bundle, result, now)
    require(result["status"] == "selected")
    s = result["selected"]
    sample = bundle.samples[s["lab"]]
    require(sample.complete and sample.expires >= now and sample.governor == 0)
    projection = bind(s, p, p["catalog"])
    admit(intent, result, projection, p, authority.clock())
    return result, bundle, projection


def route_pick(request, context=None):
    try:
        require(type(request) is dict, "invalid_request")
        normalized = request.copy()
        for alias, key in (
            ("exclude_lab", "excludeLab"),
            ("claude_only", "claudeOnly"),
        ):
            if alias in normalized:
                require(key not in normalized, "invalid_request")
                normalized[key] = normalized.pop(alias)
        validate(normalized)
        authority = context or host()
        p = authority.profile
        key = authority.authorize("route_pick", request)
        intent = authority.check(normalized)
        store = Store(p)
        previous = store.begin(key, p["inputDigest"], authority.clock())
        if previous:
            replay = held(Hold("replay"))
            replay["receipt"]["previous"] = previous
            return replay
        try:
            r, bundle, binding = evaluate(authority, store, intent)
            s = r["selected"]
            receipt = {
                k: r[k]
                for k in (
                    "role",
                    "exclude_lab",
                    "claude_only",
                    "policy_sha256",
                    "evaluated_at",
                    "fallback",
                    "selected",
                )
            }
            receipt.update(outcome="selected", generation=p["generation"])
            now = authority.clock()
            require(now <= min(bundle.samples[s["lab"]].expires, p["expires"]))
            admit(intent, r, binding, p, now)
        except Exception as exc:  # noqa: BLE001 - never expose host diagnostics
            denial = held(exc)
            store.finish(key, "held", authority.clock(), denial["receipt"])
            return denial
        store.finish(key, "selected", authority.clock(), receipt)
        return {"status": "selected", "target": binding["target"], "receipt": receipt}
    except Exception as exc:  # noqa: BLE001 - never expose host diagnostics
        return held(exc)


def route_switch_check(request, context=None):
    from .quota_switch import check

    try:
        return check(request, context or host(), evaluate)
    except Exception as exc:  # noqa: BLE001 - redact host errors
        return held(exc)


def respond(name, args, context=None):
    if name == "route_pick":
        return route_pick(args, context)
    if name == "route_switch_check":
        return route_switch_check(args, context)
    if name == "route_opt_in":
        from .quota_switch import route_opt_in

        try:
            return route_opt_in(args, context or host())
        except Exception as exc:  # noqa: BLE001 - redact owner errors
            return held(exc)
    return held(Hold("invalid_request"))


def main(context=None):
    try:
        raw = sys.stdin.buffer.read(FRAME + 1)
        require(len(raw) <= FRAME, "invalid_request")
        msg = loads(raw)
        require(
            set(msg) == {"tool", "arguments"} and len(dumps(msg)) <= FRAME,
            "invalid_request",
        )
        result = respond(msg["tool"], msg["arguments"], context)
    except Exception:  # noqa: BLE001 - never expose host diagnostics
        result = held(Hold("invalid_request"))
    print(dumps(result).decode())


if __name__ == "__main__":
    main()
