#!/usr/bin/env python3
"""Meter one Claude print invocation; stdout remains the final Markdown response.

The append-only ledger contains cumulative *reported* tokens, including cache
reads/creation. It is a lower bound until the final provider totals reconcile.
Raw events are retained separately so new provider fields remain inspectable.
No model retry, resumption, pricing estimate, or authority decision lives here.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time
import uuid

FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
CAMEL = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
MAX_LINE = 8 << 20
# Cache-creation TTL breakdown: a subset of the cache creation total, never an
# additional category. Stream usage nests it under "cache_creation".
CAMEL_CACHE_BREAKDOWN = ("cacheCreationEphemeral5mInputTokens", "cacheCreationEphemeral1hInputTokens")
STREAM_CACHE_BREAKDOWN = ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")


def counts(value, *, model=False, output_required=True):
    if not isinstance(value, dict):
        raise ValueError("missing usage object")
    keys = CAMEL if model else FIELDS
    for key, number in value.items():
        if (key.endswith("_tokens") or key.endswith("Tokens")) and key not in keys:
            if key not in (("maxOutputTokens", "thinkingTokens") + CAMEL_CACHE_BREAKDOWN if model else ()) and isinstance(number, (int, float)):
                raise ValueError("unknown token field: " + key)
    result = {}
    for key, canonical in zip(keys, FIELDS):
        if key not in value and (canonical == "input_tokens" or
                                 (canonical == "output_tokens" and output_required)):
            raise ValueError("missing token field: " + key)
        number = value.get(key, 0)
        if type(number) is not int or number < 0 or number > (1 << 53):
            raise ValueError("invalid token field: " + key)
        result[canonical] = number
    # SDK 0.3.257 added thinkingTokens as a subset of outputTokens, not an
    # additional billable category. Validate the breakdown without counting it
    # twice. Older streams may omit it entirely.
    details = {"thinking_tokens": value["thinkingTokens"]} if model and "thinkingTokens" in value else {}
    if not model and "output_tokens_details" in value:
        details = value["output_tokens_details"]
        if not isinstance(details, dict):
            raise ValueError("invalid output token details")
    for key, number in details.items():
        if key != "thinking_tokens":
            raise ValueError("unknown output token detail: " + key)
        if type(number) is not int or number < 0 or number > result["output_tokens"]:
            raise ValueError("invalid thinking token subset")
    # The 5m/1h cache-creation split is likewise a breakdown of
    # cache_creation_input_tokens. Validate it, require it to fit inside the
    # total, and never add it to the total.
    if model:
        breakdown = {key: value[key] for key in CAMEL_CACHE_BREAKDOWN if key in value}
    elif "cache_creation" in value:
        breakdown = value["cache_creation"]
        if not isinstance(breakdown, dict):
            raise ValueError("invalid cache creation breakdown")
        for key in breakdown:
            if key not in STREAM_CACHE_BREAKDOWN:
                raise ValueError("unknown cache creation field: " + key)
    else:
        breakdown = {}
    for key, number in breakdown.items():
        if type(number) is not int or number < 0 or number > (1 << 53):
            raise ValueError("invalid token field: " + key)
    if sum(breakdown.values()) > result["cache_creation_input_tokens"]:
        raise ValueError("cache creation breakdown exceeds total")
    return result


class Meter:
    def __init__(self, model, dispatch, invocation, session, policy):
        self.model = model
        self.dispatch = dispatch
        self.invocation = invocation
        self.session = session
        self.policy = policy
        self.requested_identity = self.identity(model)
        self.observed_identity = ""
        self.models = {}
        self.steps = {}
        self.tool_names = {}
        self.current = None
        self.total = dict.fromkeys(FIELDS, 0)
        self.result = None
        self.refused = False
        self.error = ""
        self.sequence = 0
        self.initialized = False

    @functools.lru_cache(maxsize=64)
    def identity(self, model):
        if not isinstance(model, str) or not model:
            raise ValueError("missing observed model identity")
        proc = subprocess.run(["ic", "--json", "route", "identity",
                               "--policy=" + self.policy, "--model=" + model],
                              capture_output=True, text=True, timeout=10)
        if proc.returncode:
            raise ValueError("model identity could not be resolved: " + model)
        return json.loads(proc.stdout)["model_identity"]

    def bind_model(self, model):
        identity = self.identity(model)
        self.observed_identity = identity
        if identity != self.requested_identity:
            raise ValueError("observed main-loop model differs from routed model")

    def event(self, event):
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise ValueError("invalid provider event")
        # Noted first, because an accounting error below stops the reading.
        if (event["type"] == "system" and event.get("subtype") == "model_refusal_no_fallback"
                or event["type"] == "result" and event.get("stop_reason") == "refusal"):
            self.refused = True
        if event.get("session_id", self.session) != self.session:
            raise ValueError("provider session changed within invocation")
        parent = event.get("parent_tool_use_id")
        if parent:
            if not isinstance(parent, str) or parent not in self.tool_names:
                raise ValueError("unknown parent tool use in budgeted seat")
            if self.tool_names[parent] in ("Agent", "Task"):
                raise ValueError("unexpected subagent activity in budgeted seat")
        kind = event["type"]
        if self.result is not None:
            raise ValueError("provider event after final result")
        if kind == "system" and event.get("subtype") == "init":
            self.bind_model(event.get("model"))
            self.initialized = True
        elif kind == "assistant":
            self.step(event.get("message"), partial=False)
        elif kind == "stream_event":
            partial = event.get("event", {})
            if partial.get("type") == "message_start":
                self.step(partial.get("message"), partial=True)
            elif partial.get("type") == "content_block_start":
                self.tool_use(partial.get("content_block"))
            elif partial.get("type") == "message_delta":
                if self.current is None:
                    raise ValueError("message delta without message start")
                usage = partial.get("usage")
                if not isinstance(usage, dict) or "output_tokens" not in usage:
                    raise ValueError("message delta lacks output usage")
                # Delta input/cache fields may be null. They are not new input
                # evidence; only the cumulative output field is consumed here.
                delta = {k: v for k, v in usage.items()
                         if k not in FIELDS or k == "output_tokens"}
                value = counts({"input_tokens": 0, **delta})["output_tokens"]
                old = self.steps[self.current]["output_tokens"]
                if value < old:
                    raise ValueError("message output regressed")
                self.steps[self.current]["output_tokens"] = value
                self.retotal()
        elif kind == "result":
            if not self.initialized or not self.steps:
                raise ValueError("result lacks observed main-loop identity/steps")
            observed = {k: sum(step[k] for step in self.steps.values()) for k in FIELDS}
            models = event.get("modelUsage")
            model_error = None
            if not isinstance(models, dict) or not models:
                model_error = ValueError("result lacks whole-invocation modelUsage")
                models = {}
            totals = dict.fromkeys(FIELDS, 0)
            routed = dict.fromkeys(FIELDS, 0)
            for model, usage in models.items():
                try:
                    identity = self.identity(model)
                    c = counts(usage, model=True)
                except ValueError as error:
                    model_error = error
                    continue
                self.models[model] = {"model_identity": identity, **c}
                for k in FIELDS:
                    totals[k] += c[k]
                    if identity == self.requested_identity:
                        routed[k] += c[k]
            # Error/cancellation results can omit the interrupted main request
            # while reporting auxiliary models. Keep both independent lower
            # bounds even when final reconciliation must still fail closed.
            self.total = {k: max(self.total[k], totals[k] - routed[k] +
                                max(observed[k], routed[k])) for k in FIELDS}
            main_error = None
            try:
                main = counts(event.get("usage"))
                self.total = {k: max(self.total[k], totals[k] - routed[k] + main[k])
                              for k in FIELDS}
            except ValueError as error:
                main_error = error
            if model_error is not None or main_error is not None:
                raise model_error or main_error
            if any(main[k] < observed[k] for k in FIELDS):
                raise ValueError("result below observed main-loop usage")
            if any(routed[k] < main[k] for k in FIELDS):
                raise ValueError("per-model totals below bound main-loop usage")
            if type(event.get("is_error")) is not bool:
                raise ValueError("result lacks explicit outcome")
            if not event["is_error"] and (event.get("subtype") != "success" or
                                           not isinstance(event.get("result"), str)):
                raise ValueError("invalid successful result")
            self.total = totals
            self.result = event

    def tool_use(self, block):
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            return
        tool_id, name = block.get("id"), block.get("name")
        if not isinstance(tool_id, str) or not tool_id or not isinstance(name, str) or not name:
            raise ValueError("missing tool use identity")
        if tool_id in self.tool_names and self.tool_names[tool_id] != name:
            raise ValueError("conflicting tool use identity")
        # Partial and complete assistant records repeat the same invocation.
        # Parent IDs on ordinary tool heartbeats do not imply a subagent.
        self.tool_names[tool_id] = name
        if name in ("Agent", "Task"):
            raise ValueError("unexpected subagent activity in budgeted seat")

    def step(self, message, *, partial):
        if not isinstance(message, dict) or not message.get("id"):
            raise ValueError("missing message identity")
        self.bind_model(message.get("model"))
        key = message["id"]
        values = counts(message.get("usage"))
        values["output_tokens"] = 0  # assistant output is a placeholder
        if key in self.steps:
            old = self.steps[key]
            if any(values[k] != old[k] for k in FIELDS if k != "output_tokens"):
                raise ValueError("conflicting usage for duplicate message")
        else:
            self.steps[key] = values
        if partial:
            self.current = key
        self.retotal()
        for block in message.get("content", []):
            self.tool_use(block)

    def retotal(self):
        self.total = {k: sum(step[k] for step in self.steps.values()) for k in FIELDS}

    def record(self, *, terminal=False, complete=False, status="running", backend_exit=None):
        self.sequence += 1
        return {"type": "usage.cumulative", "schema_version": 1,
                "dispatch_id": self.dispatch, "invocation_id": self.invocation,
                "session_id": self.session, "requested_model": self.model,
                "requested_identity": self.requested_identity,
                "model_identity": self.observed_identity,
                "sequence": self.sequence, **self.total,
                "budget_tokens": sum(self.total.values()), "models": self.models,
                "terminal": terminal, "complete": complete, "status": status,
                "error": self.error, "backend_exit": backend_exit}


def run(args):
    from pool_receipt import PoolAttempt
    invocation, session = str(uuid.uuid4()), args.session or str(uuid.uuid4())
    meter = Meter(args.model, args.dispatch, invocation, session, args.policy)
    pool = (PoolAttempt(args.pool_attempt, args.pool_receipt)
            if args.pool_receipt else None)
    pool_evidence = None
    destination = Path(args.events)
    # Never overwrite prior attempts, including raw provider evidence.
    raw_path = Path(str(destination) + "." + invocation + ".raw.jsonl")
    ledger_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    cancelled = [False]
    signal.signal(signal.SIGTERM, lambda *_: cancelled.__setitem__(0, True))
    signal.signal(signal.SIGINT, lambda *_: cancelled.__setitem__(0, True))
    status = "running"
    budget_hit = False
    child = None
    with os.fdopen(ledger_fd, "a") as ledger, raw_path.open("x", encoding="utf-8") as raw:
        raw_path.chmod(0o600)

        def emit(**kwargs):
            record = meter.record(**kwargs)
            if pool_evidence is not None:
                record["pool_receipt"] = pool_evidence
            ledger.write(json.dumps(record, separators=(",", ":")) + "\n")
            ledger.flush()
            if kwargs.get("terminal"):
                os.fsync(ledger.fileno())

        def consume(line):
            nonlocal budget_hit
            raw.write(line.decode("utf-8", errors="replace") + "\n")
            raw.flush()
            try:
                meter.event(json.loads(line))
            except (ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                meter.error = meter.error or str(exc)
            emit()
            if args.budget and sum(meter.total.values()) >= args.budget:
                budget_hit = True

        emit()  # identity before launch, even if the first provider call fails
        command = args.command
        if command and command[0] == "--":
            command = command[1:]
        command += ["--output-format", "stream-json", "--verbose",
                    "--include-partial-messages", "--session-id", session]
        try:
            # Inherit the worker group so the supervisor's final group KILL
            # cannot orphan this adapter or the model's tool children.
            child = subprocess.Popen(command, stdin=sys.stdin, stdout=subprocess.PIPE,
                                     env=pool.child_env() if pool else None)
            sel = selectors.DefaultSelector()
            sel.register(child.stdout, selectors.EVENT_READ)
            pending = b""
            stopping_at = None
            term_sent = False
            while sel.get_map():
                stopping = cancelled[0] or budget_hit or bool(meter.error)
                if stopping and stopping_at is None:
                    stopping_at = time.monotonic()
                    if child.poll() is None:
                        child.send_signal(signal.SIGINT)
                if stopping_at is not None and child.poll() is None:
                    elapsed = time.monotonic() - stopping_at
                    if elapsed >= 5 and not term_sent:
                        child.terminate()
                        term_sent = True
                    if elapsed >= 7:
                        child.kill()
                for key, _ in sel.select(0.1):
                    data = os.read(key.fd, 65536)
                    if not data:
                        sel.unregister(key.fileobj)
                        break
                    pending += data
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        consume(line)
                    if len(pending) > MAX_LINE:
                        raise ValueError("provider line exceeds accounting limit")
            sel.close()
            child.stdout.close()
            if pending:
                raw.write(pending.decode("utf-8", errors="replace"))
                meter.error = meter.error or "truncated provider stream"
            backend_exit = child.wait(timeout=8)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            meter.error = meter.error or str(exc)
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            backend_exit = child.returncode if child is not None else 127
        if backend_exit < 0:
            backend_exit = 128 - backend_exit
        if pool:
            try:
                pool_evidence = pool.finish(meter.total)
            except (ValueError, OSError):
                meter.error = meter.error or "pool request accounting unavailable or unreconciled"
        if meter.result is None:
            meter.error = meter.error or "provider ended without complete accounting"
        complete = meter.result is not None and not meter.error and not cancelled[0] and not budget_hit
        status = ("budget_exhausted" if budget_hit else "cancelled" if cancelled[0] else
                  "accounting_error" if meter.error else "failed" if backend_exit or
                  meter.result.get("is_error") else "success")
        raw.flush()
        os.fsync(raw.fileno())
        emit(terminal=True, complete=complete, status=status, backend_exit=backend_exit)
        if meter.result and isinstance(meter.result.get("result"), str):
            print(meter.result["result"])
        if status != "success":
            # A refusal keeps its name whatever else ended the run, such as a spent
            # budget, unless Claude asked again and then finished an answer.
            answered = (meter.result is not None and not meter.result["is_error"]
                        and meter.result.get("stop_reason") != "refusal")
            refused = meter.refused and not answered
            failure = os.environ.get("CLAVAIN_DISPATCH_FAILURE_FILE")
            if failure:
                Path(failure).write_text("content_filter_refused\n" if refused else "terminal_accounting\n")
            if refused:
                print("Claude safety refusal: the provider declined this request", file=sys.stderr)
            print("Claude accounting: " + status + (": " + meter.error if meter.error else ""),
                  file=sys.stderr)
        return backend_exit or (0 if status == "success" else 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True)
    parser.add_argument("--dispatch", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--budget", type=int, default=0)
    parser.add_argument("--session", default="", help="UUID for this claude session (default: a new one)")
    parser.add_argument("--pool-receipt")
    parser.add_argument("--pool-attempt")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.budget < 0 or not args.command or not args.dispatch or not args.model:
        parser.error("explicit dispatch/model, command and nonnegative budget required")
    if args.session:
        try:
            canonical = str(uuid.UUID(args.session)) == args.session
        except ValueError:
            canonical = False
        if not canonical:
            parser.error("--session must be a lowercase UUID")
    if bool(args.pool_receipt) != bool(args.pool_attempt):
        parser.error("pool receipt destination and attempt must be supplied together")
    try:
        return run(args)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print("Claude accounting unavailable: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
