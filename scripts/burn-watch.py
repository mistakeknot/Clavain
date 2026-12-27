#!/usr/bin/env python3
"""Hourly burn watch: snapshot Claude and Codex use, and message a steward only on a breach.

Run from a scheduler once an hour. Each run reads the last few complete clock
hours of local transcripts (burn-decompose.py for Claude, codex-burn.py for
Codex), writes a snapshot, and checks the thresholds in a JSON config:

  hourly_burn_max         weighted Claude burn per hour; breached when each of
                          the last `consecutive_hours` complete hours is above it
  codex_hourly_input_max  the same for Codex input tokens, cached ones included
  main_opus_share_max     Opus share of weighted burn in main sessions
  large_context_share_max share of weighted burn above 100k context
  retired_models          substrings; any Claude or Codex call on a matching model
  audit_command           argv of an audit that exits 0 when clean and 1 with
                          findings on stdout

`claude_roots` and `codex_roots` list the transcript directories; one that is
listed but missing is a fault. Without them the tools' own directories are read.

Share checks read the whole window (`window_hours`) and are skipped when it
burned less than `share_min_weighted`, so a quiet window cannot breach on a
handful of calls. Any threshold left out of the config, or set to null, is off. A breach is
messaged once per `realert_hours`; an hour with no breach sends nothing, so a
quiet watch costs no model tokens.

The message goes to the one unarchived bb thread whose title starts with
`alert.thread_title_prefix`, found when the alert is sent rather than stored,
so a steward handoff needs no config change.

Exit status follows the rig-report convention: 0 when the watch ran (with or
without a breach), 2 when it could not assess or could not deliver an alert. A
transcript it could not read, a damaged alert state or another run holding the
lock is "could not assess", never a quiet hour. --dry-run writes nothing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
KNOWN_KEYS = {
    "window_hours", "hourly_burn_max", "consecutive_hours", "main_opus_share_max",
    "large_context_share_max", "share_min_weighted", "retired_models", "audit_command",
    "realert_hours", "keep_days", "alert", "claude_roots", "tell_keys", "codex_roots", "codex_hourly_input_max",
}
DEFAULTS = {"window_hours": 6, "consecutive_hours": 2, "share_min_weighted": 5_000_000,
            "realert_hours": 6, "keep_days": 30, "retired_models": []}
ALERT_KEYS = {"thread_title_prefix", "bb", "command", "confirm"}
# Optional settings (off/default when left out or set to null).
OPTIONAL_KEYS = {"hourly_burn_max", "main_opus_share_max", "large_context_share_max",
                 "audit_command", "alert", "claude_roots", "tell_keys", "codex_roots", "codex_hourly_input_max"}
# A stored alert time this far ahead of now means the clock moved; the breach is
# treated as never alerted rather than silenced until the clock catches up.
CLOCK_SKEW = dt.timedelta(minutes=5)


class CannotAssess(Exception):
    pass


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_config(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as err:
        raise CannotAssess(f"cannot read config {path}: {err}") from err
    if not isinstance(raw, dict):
        raise CannotAssess(f"config {path} is not a JSON object")
    unknown = sorted(set(raw) - KNOWN_KEYS)
    if unknown:
        raise CannotAssess(f"config {path} has unknown keys: {', '.join(unknown)}")
    config = {**DEFAULTS, **raw}
    problems = check_config(config)
    if problems:
        raise CannotAssess(f"config {path}: " + "; ".join(problems))
    return config


def check_config(config: dict) -> list[str]:
    problems = []

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def need(key, ok, what):
        # Only a threshold can be switched off with null; a required setting cannot.
        if key in config and not (config[key] is None and key in OPTIONAL_KEYS) and not ok(config[key]):
            problems.append(f"{key} must be {what}")

    whole = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1
    need("window_hours", whole, "a whole number of hours, at least 1")
    need("consecutive_hours", whole, "a whole number of hours, at least 1")
    need("hourly_burn_max", lambda v: number(v) and v > 0, "a positive number")
    need("codex_hourly_input_max", lambda v: number(v) and v > 0, "a positive number")
    need("main_opus_share_max", lambda v: number(v) and 0 < v <= 1, "a share above 0 and at most 1")
    need("large_context_share_max", lambda v: number(v) and 0 < v <= 1, "a share above 0 and at most 1")
    need("share_min_weighted", lambda v: number(v) and v >= 0, "a number, 0 or more")
    need("realert_hours", lambda v: number(v) and v > 0, "a positive number of hours")
    need("keep_days", lambda v: number(v) and v > 0, "a positive number of days")
    strings = lambda v: isinstance(v, list) and all(isinstance(x, str) and x for x in v)
    need("retired_models", strings, "a list of non-empty strings")
    need("audit_command", lambda v: strings(v) and v, "a non-empty list of non-empty strings")
    need("claude_roots", lambda v: strings(v) and v, "a non-empty list of non-empty strings")
    need("codex_roots", lambda v: strings(v) and v, "a non-empty list of non-empty strings")
    need("tell_keys", strings, "a list of non-empty strings")
    alert = config.get("alert")
    if alert is not None:
        if not isinstance(alert, dict):
            problems.append("alert must be an object")
        else:
            if set(alert) - ALERT_KEYS:
                problems.append("alert has unknown keys: " + ", ".join(sorted(set(alert) - ALERT_KEYS)))
            if "command" in alert:
                if "thread_title_prefix" in alert or "bb" in alert:
                    problems.append("alert cannot combine command with thread_title_prefix or bb")
                cmd = alert["command"]
                if not (strings(cmd) and cmd and cmd[0] != "{message_file}" and cmd.count("{message_file}") == 1):
                    problems.append("alert.command must be a non-empty list of non-empty strings with one '{message_file}' argument")
                if "confirm" in alert and not (isinstance(alert["confirm"], str) and alert["confirm"]):
                    problems.append("alert.confirm must be a non-empty string")
            else:
                if "confirm" in alert:
                    problems.append("alert.confirm needs alert.command")
                for key in ("thread_title_prefix", "bb"):
                    if key in alert and not (isinstance(alert[key], str) and alert[key]):
                        problems.append(f"alert.{key} must be a non-empty string")
    if not problems and config["consecutive_hours"] > config["window_hours"]:
        problems.append("consecutive_hours must not exceed window_hours")
    return problems


def stamp(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%MZ")


def evaluate(config: dict, claude: dict, codex: dict | None, until: dt.datetime) -> list[dict]:
    """Return the breaches, each {key, text}."""
    breaches = []
    n = config["consecutive_hours"]
    hours = [(until - dt.timedelta(hours=i)).strftime("%Y-%m-%dT%H:00Z") for i in range(n, 0, -1)]
    for key, by_hour, label in (("hourly_burn", claude["by_hour"], "Weighted Claude burn"),
                                ("codex_hourly_input", (codex or {}).get("by_hour", {}), "Codex input")):
        limit = config.get(f"{key}_max")
        burned = [by_hour.get(h, 0) for h in hours]
        if limit is not None and all(b > limit for b in burned):
            figures = ", ".join(f"{h[11:16]}Z {b / 1e6:.1f}M" for h, b in zip(hours, burned))
            breaches.append({"key": key, "text": f"{label} above {limit / 1e6:.1f}M/h for {n} hours: {figures}."})
    if claude["weighted_total"] >= config["share_min_weighted"]:
        for key, field, label in (("main_opus_share_max", "main_opus_share", "Opus share of main-session burn"),
                                  ("large_context_share_max", "large_context_share", "Share of burn above 100k context")):
            cap = config.get(key)
            if cap is not None and claude[field] > cap:
                breaches.append({"key": field, "text": f"{label} {100 * claude[field]:.0f}% over "
                                 f"{config['window_hours']}h, above {100 * cap:.0f}%."})
    seen = {**{m: ("Claude", c) for m, c in claude["models"].items()},
            **{m: ("Codex", c) for m, c in (codex or {}).get("models", {}).items()}}
    for pattern in config["retired_models"]:
        for model, (source, calls) in sorted(seen.items()):
            if pattern in model:
                breaches.append({"key": f"retired:{model}",
                                 "text": f"{source} ran {calls} call(s) on retired model {model} in the last {config['window_hours']}h."})
    audit = config.get("audit_command")
    if audit:
        try:
            done = subprocess.run(audit, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise CannotAssess(f"audit command failed to run: {err}") from err
        if done.returncode == 1:
            breaches.append({"key": "audit", "text": "Spawn-routing audit findings:\n" + done.stdout.strip()[:2000]})
        elif done.returncode != 0:
            raise CannotAssess(f"audit command exited {done.returncode}: {done.stderr.strip()[:300]}")
    return breaches


def read_state(path: Path) -> dict[str, dt.datetime]:
    """Last alert time per breach key. A damaged file is reported, not reset: resetting
    it would resend every alert, and ignoring it could silence them."""
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        raise CannotAssess(f"alert state {path} is unreadable ({err}); inspect it, or remove it to re-alert") from err
    state = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            try:
                moment = dt.datetime.fromisoformat(value)
            except (TypeError, ValueError):
                break
            if moment.tzinfo is None:
                break
            state[key] = moment
        else:
            return state
    raise CannotAssess(f"alert state {path} is not a map of breach to ISO 8601 time with zone; "
                       "inspect it, or remove it to re-alert")


def due(breaches: list[dict], state: dict[str, dt.datetime], now: dt.datetime, realert_hours: float) -> list[dict]:
    fresh = []
    for breach in breaches:
        last = state.get(breach["key"])
        if last is None or last > now + CLOCK_SKEW or now - last >= dt.timedelta(hours=realert_hours):
            fresh.append(breach)
    return fresh


def write_atomic(path: Path, text: str) -> None:
    """Replace `path` whole, so an interrupted run leaves the old file or the new one."""
    handle = tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=f".{path.name}.", delete=False)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise


def resolve_thread(bb: str, prefix: str) -> str:
    try:
        done = subprocess.run([bb, "thread", "list", "--json"], capture_output=True, text=True, timeout=120)
        threads = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as err:
        raise CannotAssess(f"cannot list bb threads: {err}") from err
    if done.returncode != 0 or not isinstance(threads, list):
        raise CannotAssess(f"bb thread list failed: {done.stderr.strip()[:300]}")
    matches = [t["id"] for t in threads
               if isinstance(t, dict) and not t.get("archivedAt") and (t.get("title") or "").startswith(prefix)]
    if len(matches) != 1:
        raise CannotAssess(f"expected one unarchived thread titled {prefix!r}*, found {len(matches)}")
    return matches[0]


class Unconfirmed(Exception):
    """The alert command took the message but did not say that it arrived."""


def send(config: dict, text: str, message_file: Path) -> str | None:
    alert = config.get("alert") or {}
    if "command" in alert:
        handle = tempfile.NamedTemporaryFile("w", prefix="burn-watch-msg-", suffix=".md", delete=False)
        tmp_path = handle.name
        try:
            os.chmod(tmp_path, 0o600)
            with handle:
                handle.write(text)
            argv = [tmp_path if part == "{message_file}" else part for part in alert["command"]]
            try:
                done = subprocess.run(argv, capture_output=True, text=True, timeout=90)
            except (OSError, subprocess.TimeoutExpired) as err:
                raise CannotAssess(f"alert command failed to run: {err}") from err
            if done.returncode != 0:
                detail = (done.stderr.strip() or done.stdout.strip())[:300]
                raise CannotAssess(f"alert command exited {done.returncode}: {detail}")
            said = done.stdout + "\n" + done.stderr
            if alert.get("confirm") and alert["confirm"] not in said:
                raise Unconfirmed(f"alert command did not confirm delivery: {said.strip()[:300]}")
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        return None
    prefix = alert.get("thread_title_prefix")
    if not prefix:
        raise CannotAssess("breach found but config has no alert.thread_title_prefix or alert.command")
    bb = alert.get("bb") or os.environ.get("BB_CLI") or "bb"
    thread = resolve_thread(bb, prefix)
    try:
        done = subprocess.run([bb, "thread", "tell", thread, "--mode", "auto", "--message-file", str(message_file)],
                              capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise CannotAssess(f"bb thread tell failed to run: {err}") from err
    if done.returncode != 0:
        raise CannotAssess(f"bb thread tell exited {done.returncode}: {done.stderr.strip()[:300]}")
    return thread


def _breach_label(key: str) -> str:
    labels = {
        "hourly_burn": "high Claude burn",
        "codex_hourly_input": "high Codex use",
        "main_opus_share": "high Opus main-session share",
        "large_context_share": "high >100k context share",
        "audit": "spawn-routing audit findings",
    }
    if key.startswith("retired:"):
        return f"retired model {key.split(':', 1)[1]} used"
    return labels.get(key, key)


def _name(group: dict) -> str:
    """A project name comes from a directory name: keep it one plain word."""
    return re.sub(r"[^A-Za-z0-9._-]+", "?", group["lineage"])[:60]


def _top(report: dict, field: str, count: int) -> str:
    return ", ".join(f"{_name(g)} {g[field] / 1e6:.1f}M" for g in report["by_lineage"][:count])


def _headline(breaches: list[dict], claude: dict, codex: dict | None) -> str:
    what = ", ".join(_breach_label(b["key"]) for b in breaches)
    since, until = claude["since"], claude["until"]
    hours = f"{since[11:16]}Z..{until[11:16]}Z" if since[:10] == until[:10] else f"{since[:16]}Z..{until[:16]}Z"
    for b in breaches:
        if b["key"] in ("hourly_burn", "codex_hourly_input") and ": " in b["text"]:
            parts = [item.split()[0] for item in b["text"].split(": ", 1)[1].rstrip(".").split(", ") if item.split()]
            if parts:
                hours = ", ".join(parts)
            break
    only_codex = all(b["key"] == "codex_hourly_input" for b in breaches)
    top = (_top(codex, "input_tokens", 3) if only_codex else _top(claude, "weighted", 3)) or "none"
    return f"Burn watch: {what} in {hours}. Top projects from {since[11:16]}Z to {until[11:16]}Z: {top}."


def message(breaches: list[dict], claude: dict, codex: dict | None, snapshot: Path) -> str:
    lines = [_headline(breaches, claude, codex), ""]
    lines += [f"- {b['text']}" for b in breaches]
    lines += ["", f"Claude: {claude['weighted_total'] / 1e6:.1f}M weighted, {claude['per_hour'] / 1e6:.1f}M/h; "
              f"Opus share of main {100 * claude['main_opus_share']:.0f}%; above 100k context {100 * claude['large_context_share']:.0f}%."]
    if claude.get("by_root"):
        lines.append("Claude folders: " + ", ".join(
            f"{r['label']} {r['calls']} calls {r['weighted'] / 1e6:.1f}M" for r in claude["by_root"]))
    if claude["by_lineage"]:
        lines.append("Top lineages: " + _top(claude, "weighted", 5))
    if codex:
        lines.append(f"Codex: {codex['totals']['input_tokens'] / 1e6:.1f}M input ({100 * codex['cached_share']:.0f}% cached) "
                     f"over {codex['sessions']} sessions.")
        lines.append("Codex folders: " + ", ".join(
            f"{r['label']} {r['sessions']} sessions {r['input_tokens'] / 1e6:.1f}M" for r in codex["by_root"]))
        if codex["by_lineage"]:
            lines.append("Top Codex lineages: " + _top(codex, "input_tokens", 5))
    lines += ["", f"Snapshot: {snapshot}", "This message is sent once per breach per re-alert period; no reply is needed."]
    return "\n".join(lines) + "\n"


def prune(directory: Path, now: dt.datetime, keep_days: float) -> None:
    cutoff = now - dt.timedelta(days=keep_days)
    for path in [*directory.glob("*.json"), *directory.glob("*.md")]:
        try:
            taken = dt.datetime.strptime(path.name[:16], "%Y-%m-%dT%H%MZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if taken < cutoff:
            path.unlink(missing_ok=True)


def resolve_claude_roots(args, config: dict) -> list[Path]:
    if args.claude_roots:
        return [Path(os.path.expanduser(str(p))) for p in args.claude_roots]
    configured = config.get("claude_roots")
    if configured:
        return [Path(os.path.expanduser(p)) for p in configured]
    return [Path(os.path.expanduser("~/.claude/projects"))]


def read_codex(args, config: dict, since: dt.datetime, until: dt.datetime) -> dict | None:
    """The Codex report, or None on a machine without Codex. A folder named by option or config must exist."""
    cb = load("codex-burn")
    roots = args.codex_roots or config.get("codex_roots") or cb.default_roots()
    if not roots:
        if config.get("codex_hourly_input_max") is not None:
            raise CannotAssess("codex_hourly_input_max is set but there is no Codex session directory")
        return None
    try:
        return cb.report(roots, since, until, top=10)
    except cb.bd.RootError as err:
        raise CannotAssess(f"Codex: {err}") from err


def run(args) -> int:
    now = (args.now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    config = read_config(args.config)
    until = now.replace(minute=0, second=0, microsecond=0)
    since = until - dt.timedelta(hours=config["window_hours"])
    claude_roots = resolve_claude_roots(args, config)
    if args.dry_run:
        return assess(args, config, claude_roots, now, since, until)
    try:
        args.state_dir.mkdir(parents=True, exist_ok=True)
        with open(args.state_dir / "lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as err:
                raise CannotAssess(f"another burn-watch run holds {args.state_dir / 'lock'}") from err
            return assess(args, config, claude_roots, now, since, until)
    except OSError as err:
        raise CannotAssess(f"state directory {args.state_dir}: {err}") from err


def assess(args, config: dict, claude_roots: list[Path], now: dt.datetime, since: dt.datetime, until: dt.datetime) -> int:
    """Read the window, check thresholds, and unless this is a dry run alert and record.
    Outside a dry run the caller holds the state-directory lock."""
    bd = load("burn-decompose")
    try:
        claude = bd.decompose(claude_roots, since, until, top=10)
    except bd.RootError as err:
        raise CannotAssess(str(err)) from err
    codex = read_codex(args, config, since, until)
    unreadable = claude["unreadable"] + (codex["unreadable"] if codex else [])
    if unreadable:
        raise CannotAssess(f"{len(unreadable)} transcript(s) unreadable, first: {unreadable[0]}")
    breaches = evaluate(config, claude, codex, until)
    state_path = args.state_dir / "alerted.json"
    state = read_state(state_path)
    fresh = due(breaches, state, now, config["realert_hours"])
    tell_keys = config.get("tell_keys")
    to_tell = fresh if tell_keys is None else [b for b in fresh if b["key"] in tell_keys]
    snapshots = args.state_dir / "snapshots"
    snapshot = snapshots / f"{until:%Y-%m-%dT%H%MZ}.json"

    if args.dry_run:
        if to_tell:
            print(message(to_tell, claude, codex, snapshot), end="")
        print(f"burn-watch {stamp(since)}..{stamp(until)} (dry run, nothing written or sent): "
              f"Claude {claude['per_hour'] / 1e6:.1f}M/h, {len(breaches)} breach(es), {len(to_tell)} would alert")
        return 0

    snapshots.mkdir(parents=True, exist_ok=True)
    record = {"taken_at": now.isoformat().replace("+00:00", "Z"), "config": str(args.config),
              "claude": claude, "codex": codex, "breaches": breaches,
              "alerted": [], "alert_thread": None}
    error = None
    if to_tell:
        text = message(to_tell, claude, codex, snapshot)
        alert_file = snapshots / f"{until:%Y-%m-%dT%H%MZ}-alert-{now:%H%M%S}.md"
        write_atomic(alert_file, text)
        record["alert_file"] = str(alert_file)
        told = True
        try:
            record["alert_thread"] = send(config, text, alert_file)
        except Unconfirmed as err:
            # It may arrive later or have arrived: fail the run, but don't send it twice.
            error = record["alert_error"] = str(err)
        except CannotAssess as err:
            error = record["alert_error"] = str(err)
            told = False
        if told:
            record["alerted"] = [b["key"] for b in to_tell]
            stored = {key: moment.isoformat() for key, moment in state.items()}
            stored.update({b["key"]: now.isoformat() for b in to_tell})
            write_atomic(state_path, json.dumps(stored, indent=2) + "\n")
    write_atomic(snapshot, json.dumps(record, indent=2) + "\n")
    prune(snapshots, now, config["keep_days"])
    print(f"burn-watch {stamp(since)}..{stamp(until)}: Claude {claude['per_hour'] / 1e6:.1f}M/h, "
          f"{len(breaches)} breach(es), {len(record['alerted'])} alerted")
    if error:
        print(f"burn-watch: could not deliver alert: {error}", file=sys.stderr)
        return 2
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path(os.path.expanduser("~/.config/burn-watch/config.json")))
    parser.add_argument("--state-dir", type=Path, default=Path(os.path.expanduser("~/.local/state/burn-watch")))
    parser.add_argument("--claude-root", action="append", type=Path, dest="claude_roots",
                        help="Claude projects directory (may be given more than once; overrides config claude_roots)")
    parser.add_argument("--codex-root", action="append", type=Path, dest="codex_roots",
                        help="Codex session directory (may be given more than once; overrides config codex_roots)")
    parser.add_argument("--now", type=lambda v: dt.datetime.fromisoformat(v.replace("Z", "+00:00")),
                        help="pretend the run happens at this ISO 8601 time (tests)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print any alert instead of sending it; write no snapshot, state or alert file")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except CannotAssess as err:
        print(f"burn-watch: could not assess: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
