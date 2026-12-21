"""Advisory-only boundary checks."""

from .quota_authority import admit, bind, ref
from .quota_io import Hold, dumps, loads, natural, publish, require, trusted
from .quota_picker import MODELS, PIN, REVIEWS, compatible, rational, validate
from .quota_state import Store


def quiet(b):
    if (
        b["status"] not in ("idle", "completed")
        or b["activeRunId"] is not None
        or natural(b["pendingRequestCount"]) != 0
    ):
        return False
    return (
        type(b["run"]) is str
        and b["run"]
        and b["latestRun"] == b["run"]
        and natural(b["completedAt"]) <= natural(b["time"])
        and all(
            b[k] is True
            for k in (
                "ordinary",
                "quiescent",
                "complete",
                "localOwner",
                "unprotected",
                "descendantsClear",
                "deliveryClear",
                "noQueuedInput",
                "historyVerified",
                "selectionVerified",
            )
        )
    )


def reset(state, status, reason):
    state["candidate"] = None
    state["streak"] = 0
    return {"status": status, "reason": reason}


def decide(boundary, current, candidate, state):
    """Mutate observations only. A recommendation never advances a switch watermark."""
    b = boundary
    if not state["enabled"] or state["pin"]:
        return reset(state, "off", "disabled")
    if (
        state["operations"]
        or current not in ("eligible", "measured_floor", "local_unavailable")
        or candidate not in MODELS
    ):
        return reset(state, "hold", "provider_unavailable")
    if not quiet(b):
        return reset(state, "busy", "boundary_unproven")
    turn = natural(b["turn"])
    generation = natural(b["generation"])
    now = b["time"]
    run = ref(b["run"])
    if run in state.get("seen", []):
        return {"status": "hold", "reason": "duplicate_boundary"}
    if (
        ("turn" in state and turn != state["turn"] + 1)
        or generation <= state.get("generation", -1)
        or now < state.get("observed", 0)
        or b["completedAt"] < state.get("completed", 0)
        or now < state.get("lastTime", 0)
        or turn <= state.get("lastTurn", -1)
    ):
        return reset(state, "hold", "history_conflict")
    consecutive = state.get("turn") == turn - 1 and state.get("candidate") == candidate
    state.setdefault("seen", []).append(run)
    state.update(
        turn=turn, generation=generation, observed=now, completed=b["completedAt"]
    )
    if candidate == state.get("current"):
        return (
            reset(state, "stay", "same_target")
            if current == "eligible"
            else reset(state, "hold", "provider_unavailable")
        )
    if current != "eligible":
        return reset(state, "recommend", "current_ineligible")
    state.update(candidate=candidate, streak=state["streak"] + 1 if consecutive else 1)
    cooled = "lastTime" not in state or (
        now - state["lastTime"] >= 1800000 and turn - state["lastTurn"] >= 3
    )
    if cooled and state["streak"] >= 2:
        return {"status": "recommend", "reason": "candidate_confirmed"}
    return {"status": "stay", "reason": "cooldown"}


def reconcile(operation, proof):
    require(
        operation["kind"] in ("failed", "delivery_uncertain")
        and proof["operation"] == operation["operation"]
    )
    if proof["outcome"] == "no_send" and proof["use"] == "unused":
        return {}
    if proof["outcome"] == "committed" and proof["use"] == "spent":
        return {"lastTime": natural(proof["time"]), "lastTurn": natural(proof["turn"])}
    return None


def fences(store):
    try:
        return loads(trusted(store.root / "revocations.json", private=True))
    except FileNotFoundError:
        return {}


def load(store, key):
    events = store.events()
    registry = {e["thread"]: e["state"] for e in events if "thread" in e}
    state = registry.get(
        key,
        {"revision": 0, "epoch": 0, "enabled": False, "pin": False, "operations": {}},
    )
    fence = fences(store).get(key, {"epoch": 0, "pinEpoch": 0})
    require(state["epoch"] <= fence["epoch"])
    if state["epoch"] < fence["epoch"]:
        state = state.copy()
        state.update(
            epoch=fence["epoch"],
            enabled=False,
            pin=state["pin"] or fence["pinEpoch"] > state.get("released", 0),
            revision=state["revision"] + 1,
        )
        reset(state, "off", "revoked")
    return events, registry, state


def save(store, key, loaded, kind, now, **fields):
    events, registry, state = loaded
    state["revision"] += 1
    store.append(events, dict(thread=key, state=state, kind=kind, time=now, **fields))
    registry[key] = state
    publish(store.root / "registry.json", dumps(registry))
    return state["revision"]


def scope(p, request):
    require(request["threadId"] == p["parent"] and p["identityVerified"] is True)
    return ref(p["environment"], p["project"], p["owner"], p["parent"])


def binding_epoch(p):
    return ref(p["bindingEpoch"], p["bindings"], p.get("pin", PIN))


def route_opt_in(request, authority):
    """Owner-only control. The MCP never registers or calls this function."""
    p = authority.profile
    authority.authorize("route_opt_in", request)
    key = scope(p, request)
    action = request["action"]
    store = Store(p)
    now = authority.clock()
    with store.lock():
        if action in ("disable", "pin"):
            # Durable first, including when the audit tail cannot be replayed.
            ledger = fences(store)
            old = ledger.get(key, {"epoch": 0, "pinEpoch": 0})
            epoch = natural(old["epoch"]) + 1
            ledger[key] = {
                "epoch": epoch,
                "pinEpoch": epoch if action == "pin" else old["pinEpoch"],
            }
            publish(store.root / "revocations.json", dumps(ledger))
        loaded = load(store, key)
        events, _, state = loaded
        if action == "status":
            recent = [
                {"kind": e["kind"], "time": e["time"]}
                for e in events
                if e.get("thread") == key
            ][-10:]
            return {
                "status": "on" if state["enabled"] else "off",
                "revision": state["revision"],
                "pin": state["pin"],
                "history": recent,
            }
        links = []
        if action == "enable":
            require(
                natural(request["revision"]) == state["revision"]
                and p["mandatedPin"] is False
                and p["consentVerified"] is True
                and (not state["pin"] or request.get("releasePin") is True)
            )
            intent = p["intent"]
            validate(intent)
            require(
                intent["role"] not in REVIEWS
                and not intent.get("claudeOnly")
                and p["claudeOnly"] is False
                and p["namedModel"] is None
            )
            current = p["current"]
            require(
                bind(MODELS[current["model"]], p, p["catalog"])["modelSelection"]
                == current
            )
            destinations = p["destinations"]
            require(
                type(destinations) is list
                and destinations
                and set(destinations) <= MODELS.keys()
            )
            for op, record in list(state["operations"].items()):
                if record["kind"] == "pending":
                    continue
                proof = p["reconciliation"][op]
                require(proof["observed"] == current and proof["verified"] is True)
                result = reconcile(record, proof)
                if result is not None:
                    if result:
                        require(
                            state.get("lastTime", 0) <= result["lastTime"] <= now
                            and result["lastTurn"] >= state.get("lastTurn", 0)
                        )
                        state.update(result)
                    del state["operations"][op]
                    links.append(op)
            state.update(
                enabled=True,
                pin=False,
                current=current["model"],
                binding=binding_epoch(p),
                intent=intent,
                destinations=destinations,
                consent=state["revision"] + 1,
                released=state["epoch"],
                seen=[],
            )
            reset(state, "off", "new_consent")
        elif action == "outcome":
            outcome = p["outcome"]
            require(outcome["verified"] is True)
            op = ref(outcome["operation"])
            kind = outcome["kind"]
            require(
                kind
                in ("pending", "failed", "delivery_uncertain", "committed", "started")
            )
            history = [
                e for e in events if e.get("thread") == key and e.get("operation") == op
            ]
            if kind == "started":
                require(
                    history
                    and history[-1]["kind"] == "committed"
                    and outcome["model"] == state["current"]
                )
                revision = save(store, key, loaded, kind, now, operation=op)
                return {"status": "recorded", "revision": revision}
            if kind == "pending":
                require(not history)
            else:
                require(state["operations"][op]["kind"] == "pending")
            if kind == "committed":
                require(
                    state.get("lastTime", 0) <= natural(outcome["time"]) <= now
                    and natural(outcome["turn"]) >= state.get("lastTurn", 0)
                    and outcome["model"] in state["destinations"]
                )
                state.update(
                    lastTime=outcome["time"],
                    lastTurn=outcome["turn"],
                    current=outcome["model"],
                )
                del state["operations"][op]
            else:
                state["operations"][op] = {"operation": op, "kind": kind}
            reset(state, "hold", "pending")
            revision = save(store, key, loaded, kind, now, operation=op)
            return {"status": "recorded", "revision": revision}
        else:
            require(action in ("pin", "disable"), "invalid_request")
        revision = save(
            store, key, loaded, "reconciled" if links else action, now, links=links
        )
        return {
            "status": "on" if state["enabled"] else "off",
            "revision": revision,
            "blocked": bool(state["operations"]),
        }


def current_status(p, intent, r, bundle, now):
    current = p["current"]
    model = current["model"]
    row = MODELS[model]
    binding = bind(row, p, p["catalog"])
    require(binding["modelSelection"] == current)
    h = r["headroom"][row["lab"]]
    sample = bundle.samples[row["lab"]]
    require(sample.complete and now <= sample.expires)
    status = admit(intent, r, binding, p, now, current=True)
    if status == "measured_floor":
        require(
            h["pace_band"] == "hard_floor"
            and (
                sample.governor > 0
                or any(
                    h[k] is not None and rational(h[k]) <= 10
                    for k in ("weekly_pct", "five_hour_pct")
                )
            )
        )
    elif status == "eligible":
        require(h["eligible"] and compatible(intent, model, h["pace_band"]))
    return status


def check(request, authority, evaluate):
    require(set(request) == {"threadId"}, "invalid_request")
    p = authority.profile
    operation = authority.authorize("route_switch_check", request)
    key = scope(p, request)
    store = Store(p)
    with store.lock():
        _, _, state = load(store, key)
        if not state["enabled"] or state["pin"]:
            return {"status": "off", "reason": "disabled"}
        revision = state["revision"]
    candidate = None
    projection = None
    try:
        require(not p.get("automatic", False), "atomic_boundary_unavailable")
        require(
            not state["operations"]
            and state["binding"] == binding_epoch(p)
            and state["intent"] == p["intent"]
            and p["mandatedPin"] is False
            and p["namedModel"] is None
            and p["claudeOnly"] is False
            and p["current"]["model"] == state["current"]
            and p["consent"] == state["consent"]
        )
        intent = authority.check(state["intent"])
        boundary = p["boundary"]
        if not quiet(boundary):
            result = reset(state, "busy", "boundary_unproven")
        else:
            require(
                boundary["generation"] == p["generation"]
                and p["issued"] <= boundary["time"] <= authority.clock()
            )
            r, bundle, projection = evaluate(authority, store, intent)
            candidate = r["selected"]["model"]
            require(candidate in state["destinations"])
            current = current_status(p, intent, r, bundle, authority.clock())
            result = decide(boundary, current, candidate, state)
    except Exception as exc:  # noqa: BLE001 - reset observation on any unproven boundary
        result = reset(
            state,
            "hold",
            exc.args[0] if isinstance(exc, Hold) else "provider_unavailable",
        )
    with store.lock():
        events, registry, latest = load(store, key)
        require(
            revision == latest["revision"]
            and not any(e.get("request") == operation for e in events),
            "conflict",
        )
        now = authority.clock()
        if result["status"] in ("stay", "recommend"):
            try:
                require(
                    now
                    <= min(p["expires"], *(x.expires for x in bundle.samples.values()))
                )
                admit(intent, r, projection, p, now)
                require(current_status(p, intent, r, bundle, now) == current)
            except (Hold, KeyError, ValueError, TypeError):
                result = reset(state, "hold", "provider_unavailable")
        kind = {"recommend": "recommended", "hold": "held"}.get(
            result["status"], result["status"]
        )
        receipt = {
            "outcome": kind,
            "reason": result["reason"],
            "old": state["current"],
            "new": candidate,
            "time": now,
        }
        save(
            store,
            key,
            (events, registry, state),
            kind,
            now,
            request=operation,
            receipt=receipt,
        )
    if result["status"] == "recommend":
        result["modelSelection"] = projection["modelSelection"]
        result["automatic"] = "atomic_boundary_unavailable"
    return result | {"receipt": receipt}
