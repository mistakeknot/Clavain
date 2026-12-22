"""Offline B5 task policy. No execution, prompts, probes, or routing overrides."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


POLICY = Path(__file__).resolve().parents[2] / "config/routing.yaml"
FIELDS = {"task_class", "complexity", "role", "agent", "privacy", "pinned",
          "available", "budget_ms"}
ABSTAIN = {"applied": "native", "model": None, "effort": None}


TASK_CLASSES = {"tagging", "extraction", "classification", "summarization",
                "compression", "coding", "brainstorming", "design", "preliminary-review"}


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def valid_task(task):
    """Caller metadata is bounded. Role always comes from dispatch."""
    return (isinstance(task, dict) and not task.keys() - (FIELDS - {"role"})
            and isinstance(task.get("task_class"), str) and task["task_class"] in TASK_CLASSES
            and task.get("complexity", "C1") in ("C1", "C2", "C3", "C4", "C5")
            and task.get("privacy", "public") == "public"
            and task.get("agent", "") in ("", "fd-safety", "fd-correctness")
            and all(type(task.get(k, False)) is bool for k in ("pinned", "available"))
            and type(task.get("budget_ms", 1)) is int and 0 < task.get("budget_ms", 1) <= 86400000)


def from_receipt(row):
    if not isinstance(row, dict) or row.get("kind") != "dispatch-run-receipt":
        return None
    task = row.get("b5_task")
    if not valid_task(task) or row.get("task_class") != task["task_class"]:
        return None
    return dict(task, role=row.get("role"))


def decide(row, policy):
    """Estimate fit only. Positive results do not establish placement permission."""
    def skip(reason):
        return dict(ABSTAIN, reason=reason)

    if not isinstance(row, dict) or row.keys() - FIELDS:
        return skip("invalid")
    if row.get("role") not in ("routine-execution", "scout"):
        return skip("protected-role")
    if row.get("pinned") is not False or row.get("privacy") != "public":
        return skip("restricted")
    agent = row.get("agent", "")
    if not isinstance(agent, str):
        return skip("invalid")
    if agent.lower().split(":")[-1] in policy["ineligible_agents"]:
        return skip("protected-agent")
    level = row.get("complexity")
    if level not in ("C1", "C2") or policy["complexity_routing"].get(level) in (None, "", "cloud"):
        return skip("complexity")
    if row.get("available") is not True:
        return skip("unavailable")
    name = row.get("task_class")
    rule = policy["task_shadow"].get(name) if isinstance(name, str) else None
    if not rule:
        return skip("unmapped")
    if "budget_ms" in row:
        limit = row["budget_ms"]
        if type(limit) is not int or limit <= 0:
            return skip("invalid")
        if not rule.get("p95_ms") or rule["p95_ms"] > limit:
            return skip("latency")
    return {"applied": "native", "reason": "candidate", "model": rule["model"],
            "effort": rule["effort"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--shadow", action="store_true", required=True)
    parser.add_argument("--policy", type=Path, default=POLICY)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--normalize", action="store_true")
    mode.add_argument("--receipts", action="store_true")
    mode.add_argument("--one", nargs=6, metavar=("CLASS", "ROLE", "LEVEL", "AGENT", "PUBLIC_UNPINNED", "AVAILABLE"))
    args = parser.parse_args()
    if args.normalize:
        try:
            raw = sys.stdin.buffer.read(1025)
            if len(raw) <= 1024:
                task = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
                if valid_task(task):
                    print(json.dumps(task, separators=(",", ":")))
                    return
        except (ValueError, RecursionError):
            pass
        raise SystemExit(2)
    import yaml
    policy = yaml.safe_load(args.policy.read_bytes())["local_models"]
    if args.one:
        name, role, level, agent, permitted, available = args.one
        row = dict(task_class=name, role=role, complexity=level, agent=agent,
                   privacy="public" if permitted == "yes" else "unknown",
                   pinned=permitted != "yes", available=available == "yes")
        print(json.dumps(decide(row, policy)))
        return
    for line in sys.stdin.buffer:
        try:
            row = json.loads(line, object_pairs_hook=unique_object)
            if args.receipts:
                # Experiment starts share the receipt schema with their terminal
                # attempt. Retain each retry's result, never its launch marker.
                if (isinstance(row, dict) and row.get("kind") == "dispatch-run-receipt"
                        and row.get("outcome") == "started"):
                    continue
                row = from_receipt(row)
        except (ValueError, RecursionError):
            row = None
        print(json.dumps(decide(row, policy)))


if __name__ == "__main__":
    main()
