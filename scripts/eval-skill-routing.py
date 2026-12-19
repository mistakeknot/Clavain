#!/usr/bin/env python3
"""Offline scoring for tests/evals/skill-routing.json.

Asks ONE headless model session per batch which skill it would load for each
prompt, given only skill names and descriptions. Supports native T3 dispatch
(`--transport t3`, default) or direct headless `claude --print` (`--transport
claude`). Fork-only `bb pool exec` is retired on Stock BB 0.52.0 and is never
invoked here. This script reads no API key itself, and preflight refuses to run
when `bb pool account list` shows any enabled non-oauth Claude account, any
enabled Claude account with paid extra usage allowed, or no enabled ready
subscription (oauth) Claude account with remaining quota. A prompt with no
parseable answer is counted "not run", never a pass.

Usage: eval-skill-routing.py [--limit N] [--batch-size N] [--model M]
                             [--transport t3|claude] [--provider P] [--dry-run]
Default --limit is 10 prompts; the cap is deliberate (quota).
"""
import argparse, json, os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "tests" / "evals" / "skill-routing.json"

# Skills that live outside this repo but are part of the overlap clusters.
EXTERNAL = {
    "interflux:flux-drive": "Multi-agent review of documents, code or diffs: triage, dispatch specialist agents, synthesize findings.",
}


# Only these aliases are normalized; everything else must match exactly.
ALIASES = {"flux-drive": "interflux:flux-drive"}

# Short alias map for native T3 `claudeAgent` model slugs.
T3_CLAUDE_MODELS = {
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "haiku": "claude-haiku-5-5",
    "fable": "claude-fable-5-2",
}


def canon(name: str, own=None) -> str:
    """Canonical identity. `own` (this repo's bare skill/command names) enables the
    explicit rule that "clavain:<name>" equals bare <name> for names in that set only."""
    name = name.strip().lstrip("/")
    if own and name.startswith("clavain:") and name[len("clavain:"):] in own:
        name = name[len("clavain:"):]
    return ALIASES.get(name, name)  # "none" is accepted only as the bare token


def own_names() -> set:
    return {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")} | {
        p.stem for p in (ROOT / "commands").glob("*.md")}


def score(got: str, exp: str, own) -> tuple:
    """Return (strict_match, normalized_match)."""
    return canon(got) == canon(exp), canon(got, own) == canon(exp, own)


def _window_has_headroom(value: str) -> bool:
    """Return True if a quota window cell (e.g. '0%' or '7d=27% ...') has <100% usage."""
    matches = re.findall(r"(\d+)\s*%", value)
    if not matches:
        return False
    return all(int(pct) < 100 for pct in matches)


def _parse_account_rows(text: str) -> list[dict]:
    """Parse `bb pool account list` TSV for both Stock BB 0.52.0 (13 cols) and legacy (15 cols)."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 2:
        return []
    header = [h.strip().lower() for h in lines[0].split("\t")]
    named = {"provider", "kind", "enabled", "status"}.issubset(header)
    idx = {name: i for i, name in enumerate(header)} if named else {}
    parsed = []
    for raw in lines[1:]:
        cols = [c.strip() for c in raw.split("\t")]
        if named:
            if len(cols) < len(header):
                continue
            window_col = cols[idx["windows"]] if "windows" in idx else (cols[idx["5h"]] if "5h" in idx else "")
            extra_col = cols[idx["extra usage"]] if "extra usage" in idx else ""
            parsed.append({
                "provider": cols[idx["provider"]].lower(),
                "kind": cols[idx["kind"]].lower(),
                "enabled": cols[idx["enabled"]].lower(),
                "window": window_col,
                "extra_usage": extra_col.lower(),
                "status": cols[idx["status"]].lower(),
            })
        elif len(cols) >= 15:
            parsed.append({
                "provider": cols[3].lower(),
                "kind": cols[4].lower(),
                "enabled": cols[5].lower(),
                "window": cols[7],
                "extra_usage": "",
                "status": cols[14].lower(),
            })
    return parsed


def preflight(text: str = None) -> tuple:
    """Return (ok, message) from `bb pool account list` output."""
    if text is None:
        r = subprocess.run(["bb", "pool", "account", "list"], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return False, "bb pool account list failed: " + r.stderr[-200:]
        text = r.stdout
    rows = _parse_account_rows(text)
    for row in rows:
        if row["provider"] == "claude" and row["enabled"] == "true" and row["kind"] != "oauth":
            return False, "an enabled non-oauth claude account is in the pool; refusing to run"
        if row["provider"] == "claude" and row["enabled"] == "true" and row["extra_usage"] and row["extra_usage"] != "rejected":
            return False, "an enabled claude account allows paid extra usage; refusing to run"
    for row in rows:
        if row["provider"] == "claude" and row["kind"] == "oauth" and row["enabled"] == "true" and row["status"] == "ready":
            if _window_has_headroom(row["window"]):
                return True, ""
    return False, "no enabled, ready subscription (oauth) claude account with headroom; refusing to run"


def positive_int(v):
    n = int(v)
    if n <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return n


def description(path: Path) -> str:
    m = re.search(r'^description:\s*(.+)$', path.read_text(errors="replace"), re.M)
    return m.group(1).strip().strip('"') if m else ""


def catalog() -> dict:
    cat = {}
    for p in sorted((ROOT / "skills").glob("*/SKILL.md")):
        cat[p.parent.name] = description(p)
    for p in sorted((ROOT / "commands").glob("*.md")):
        cat.setdefault(p.stem, description(p))
    cat.update(EXTERNAL)
    return cat


def build_prompt(cat, items):
    lines = ["You route user requests to skills. Available skills (name: description):", ""]
    lines += [f"- {n}: {d[:220]}" for n, d in cat.items()]
    lines += ["", 'For each numbered request below, name the ONE skill you would load, or "none" if no skill applies.',
              'Reply with ONLY a JSON object mapping the request number (string) to the skill name. No prose.', ""]
    lines += [f"{n}. {it['prompt']}" for n, (_, it) in enumerate(items, 1)]
    return "\n".join(lines)


def resolve_model(model: str | None, transport: str, provider: str) -> str:
    chosen = (model or "sonnet").strip()
    if re.match(r"^gpt-0*6[._-]0*2", chosen, re.I):
        raise ValueError(f"forbidden model: {chosen}")
    if transport == "t3" and provider == "claudeAgent":
        return T3_CLAUDE_MODELS.get(chosen.lower(), chosen)
    return chosen


def build_command(model: str | None, transport: str = "t3", provider: str = "claudeAgent") -> list[str]:
    resolved = resolve_model(model, transport, provider)
    if transport == "t3":
        return [
            os.environ.get("T3_CLI", "t3"),
            "thread", "start",
            "--title", "Clavain skill routing eval",
            "--provider", provider,
            "--model", resolved,
            "--wait", "--json",
            str(ROOT), "-",
        ]
    if transport == "claude":
        return [
            os.environ.get("CLAUDE_CLI", "claude"),
            "--print",
            "--output-format", "text",
            "--max-turns", "1",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--model", resolved,
        ]
    raise ValueError(f"unsupported transport: {transport}")


def extract_reply_text(stdout: str, transport: str) -> str:
    if transport != "t3":
        return stdout
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return stdout
    if isinstance(payload, dict):
        for key in ("output", "reply", "text", "message", "content"):
            val = payload.get(key)
            if isinstance(val, dict):
                return json.dumps(val)
            if isinstance(val, str) and val.strip():
                return val
    return stdout


def ask(prompt, model, transport="t3", provider="claudeAgent"):
    try:
        cmd = build_command(model, transport=transport, provider=provider)
    except ValueError as exc:
        return None, None, str(exc)
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        return None, None, r.stderr[-300:]
    if os.environ.get("EVAL_RAW_OUT"):
        Path(os.environ["EVAL_RAW_OUT"]).write_text(r.stdout)
    reply_text = extract_reply_text(r.stdout, transport)
    m = re.search(r"\{.*\}", reply_text, re.S)
    try:
        return json.loads(m.group(0)), None, ""
    except (AttributeError, json.JSONDecodeError):
        return None, None, "unparseable reply"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=positive_int, default=10)
    ap.add_argument("--batch-size", type=positive_int, default=10)
    ap.add_argument("--model", default=None)
    ap.add_argument("--transport", choices=("t3", "claude"), default="t3",
                    help="dispatch transport: native t3 thread start (default) or direct claude --print")
    ap.add_argument("--provider", default="claudeAgent",
                    help="T3 provider instance id when --transport=t3 (default: claudeAgent)")
    ap.add_argument("--dry-run", action="store_true", help="print the first batch prompt and exit")
    a = ap.parse_args()
    if not a.dry_run:
        ok, msg = preflight()
        if not ok:
            print(f"preflight: {msg}", file=sys.stderr); return 2
    allitems = list(enumerate(json.loads(EVALS.read_text())))
    step = max(1, len(allitems) // a.limit)  # evenly spaced sample across clusters
    items = allitems[::step][: a.limit]
    cat = catalog()
    if a.dry_run:
        print(build_prompt(cat, items[: a.batch_size])); return 0
    passed = failed = not_run = strict_passed = 0
    own = own_names()
    misses, usages = [], []
    for s in range(0, len(items), a.batch_size):
        batch = items[s : s + a.batch_size]
        ans, usage, err = ask(build_prompt(cat, batch), a.model, transport=a.transport, provider=a.provider)
        usages.append(usage)
        if err:
            print(f"batch error: {err}", file=sys.stderr)
        for bi, (i, it) in enumerate(batch, 1):
            got = (ans or {}).get(str(bi))
            if not isinstance(got, str) or not got.strip():
                not_run += 1; continue
            got = got.strip().lstrip("/")
            exp = it["expected"]
            strict, norm = score(got, exp, own)
            strict_passed += strict
            if norm:
                passed += 1
            else:
                failed += 1; misses.append((it["prompt"], exp, got))
    ran = passed + failed
    print(f"prompts={len(items)} ran={ran} not_run={not_run} pass={passed} fail={failed} "
          f"strict_pass={strict_passed} normalized_pass={passed}")
    if ran:
        print(f"strict_accuracy_of_all={strict_passed/len(items):.0%}  "
              f"normalized_accuracy_of_ran={passed/ran:.0%}  normalized_accuracy_of_all={passed/len(items):.0%}")
    for p, e, g in misses:
        print(f"MISS expected={e} got={g} :: {p}")
    print("usage:", json.dumps(usages))
    return 0


if __name__ == "__main__":
    sys.exit(main())
