#!/usr/bin/env python3
"""Offline scoring for tests/evals/skill-routing.json.

Asks ONE headless Claude session per batch which skill it would load for each
prompt, given only skill names and descriptions. Supports isolated tool-free
`claude --print` (`--transport claude`, default) or native T3 `t3 thread start`
(`--transport t3`, `--provider claudeAgent`). Fork-only `bb pool exec` is
retired on Stock BB 0.52.0 and is never invoked here. A prompt with no
parseable answer is counted "not run", never a pass.

Usage: eval-skill-routing.py [--limit N] [--batch-size N] [--model M]
                             [--transport claude|t3] [--provider claudeAgent]
                             [--t3-project PATH] [--dry-run]
Default --limit is 10 prompts; the cap is deliberate (quota).

Spend boundary: this script refuses to run if `ANTHROPIC_API_KEY` is set or if
`bb pool account list` shows any malformed row, any enabled non-oauth Claude
account, any enabled Claude account whose `Extra usage` is not `rejected`, or
no enabled ready oauth Claude account with remaining quota. For `--transport
claude`, Anthropic API/auth/pool env vars are stripped and the child runs
tool-free (`--tools=`, `--max-turns 1`) in an empty temporary directory. Neither
standalone `claude --print` nor `t3 thread start` binds directly to the BB pool
proxy, so preflight verifies pool-level subscription posture rather than proving
which individual sign-in T3 or local `claude` selects; operators must keep paid
extra usage disabled on the active Claude account.
"""
import argparse, json, os, re, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "tests" / "evals" / "skill-routing.json"
MIN_ROUTING_CASES = 40
MAX_ROUTING_CASES = 120

# Live non-Clavain aleph-* skills shipped by companion plugins (synced from live SKILL.md frontmatter, <=300 chars).
EXTERNAL = {
    "interflux:aleph-flux": "Multi-agent review & research orchestrator — dispatch parallel specialist reviewers (security, correctness, architecture) on PR diffs, code, or design docs via drive, review, or melange modes; supersedes flux-engine.",
    "interflux:aleph-peer": "Cross-model peer review and disagreement mining across quick, deep, council, and mine modes under policy-enforced provider independence; supersedes interpeer-engine.",
    "interflux:aleph-research": "Multi-phase deep research orchestrator (Orient, Search, Extract, Synthesize, Persist) using Pollard research agents, Exa, arXiv, and opt-in interdeep extraction; supersedes deep-research.",
    "interflux:aleph-trace": "Cross-module integration gap tracer — given a bead ID or git range, traces event-bus, contract, and companion-graph edges to surface unverified consumers; supersedes intertrace.",
    "interflux:aleph-dialectic": "Seven-phase Electric Monks dialectic — two committed subagents argue opposing positions at full conviction while the orchestrator performs determinate negation and Aufhebung synthesis; supersedes dialectic.",
    "interflux:aleph-agent-arch": "Agent-native architecture design and review guide — atomic tools, action parity, shared workspaces, prompt-defined features, and lazy topic references; supersedes agent-native-architecture.",
    "interwatch:aleph-docs": "Unified documentation lifecycle — drift watch and auto-refresh (watch), CLAUDE.md/AGENTS.md boundary audit and refactoring (audit), and recursive AGENTS.md generation and drift-fix (generate); supersedes doc-watch.",
    "intermem:aleph-memory": "Unified memory & institutional-knowledge lifecycle — synthesize stable auto-memory facts, tidy MEMORY.md, inspect live handoff state, recall solutions, and audit cross-repo docs/solutions; supersedes intermem.",
    "intervox:aleph-voice": "Closed-loop voice engine — rewrite in the user's measured voice (apply), lint LLMisms (lint), run Vale GSV + stylometric gate (housecheck), compare drafts, and manage corpus/fingerprints/profile.",
    "interlab:aleph-lab": "Measurement-first profiling (profile mode, no MCP — use when something is slow and you do not know why) and autonomous experiment / --multi loop via interlab MCP with mutation provenance; supersedes autoresearch and autoresearch-multi.",
    "interstat:aleph-cost": "Unified token efficiency, API-equivalent cost analysis, backfill, collection status, and context-pressure diagnostics; supersedes interstat:{cost,analyze,report,status} and interpulse:pressure.",
    "interpath:aleph-artifacts": "Product artifact generator for roadmaps, PRDs, vision docs, changelogs, status reports, and monorepo propagation from Beads (bd 1.1+) and brainstorms; supersedes interpath:artifact-gen.",
    "intersearch:aleph-session": "Unified past-session search, timeline/export/analytics (via cass for Claude Code/Codex/Cursor), and cwd-scoped Claude Code session lookup/relocation; supersedes intersearch:{session-search,session-resume}.",
    "intersight:aleph-design-audit": "Automated UI/UX design system analyzer — extracts W3C DTCG tokens, component inventory, and layout analysis from any URL; supersedes intersight:analyze (design-analyze).",
    "interskill:aleph-skill": "Unified skill authoring, TDD pressure testing, and quality auditing for Aleph* skills and commands — enforces progressive disclosure, compact parity, portable manifests, and instruction-writing rigor.",
    "interplug:aleph-plugin": "Unified plugin development lifecycle — scaffold, validate, troubleshoot, publish (validate-marketplace / ic publish), and invoke MCP servers via mcp-cli; supersedes interplug:{plugin,validate,troubleshoot}.",
    "interhelm:aleph-diagnostics": "Unified runtime diagnostics — add HTTP health and app-state endpoints (/diag), 6-level diagnostic server maturation, executable smoke-test contracts, and tmux agent health dashboard; supersedes runtime-diagnostics.",
}

# Legacy command shims superseded by live aleph-* skills: omitted from the prompt catalogue so they do not
# compete against their live replacements, and aliased below if a model still names them.
RETIRED_SHADOWED_COMMANDS = {"tdd", "verify"}

# Only these legacy aliases are normalized; everything else must match exactly.
ALIASES = {
    "flux-drive": "interflux:aleph-flux",
    "interflux:flux-drive": "interflux:aleph-flux",
    "tdd": "aleph-tdd",
    "verify": "aleph-verify",
}

# Short names map to catalog slots. Every eval model must be active in the catalog.
def _load_model_catalog():
    import importlib.util
    catalog_path = Path(__file__).resolve().with_name("model_catalog.py")
    spec = importlib.util.spec_from_file_location("model_catalog", catalog_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("model_catalog.py unavailable")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look their module up here
    spec.loader.exec_module(mod)
    return mod


_CATALOG_MODULE = _load_model_catalog()
MODEL_CATALOG = _CATALOG_MODULE.load_catalog()
CLAUDE_MODEL_SLOTS = {
    "sonnet": "anthropic_fast",
    "opus": "anthropic_frontier",
    "fable": "anthropic_oneshot",
}

ALLOWED_T3_PROVIDERS = ("claudeAgent",)

SCRUBBED_CLAUDE_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST",
    "CLAUDE_CODE_EFFORT_LEVEL",  # the CLI puts it above --effort
)

FORBIDDEN_MODEL_RE = re.compile(r"(?:^|[/:\s])gpt[-_]?0*6[._-]0*2(?=$|[^0-9])", re.I)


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
    """Return True if every percentage in a quota window cell is strictly < 100.0."""
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*%", value)
    if not matches:
        return False
    return all(float(pct) < 100.0 for pct in matches)


def _parse_account_rows(text: str) -> tuple[list[dict], str]:
    """Parse Stock BB 0.52.0 `bb pool account list` TSV strictly by header (fail closed)."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 2:
        return [], "no accounts reported by bb pool account list; refusing to run"
    header = [h.strip().lower() for h in lines[0].split("\t")]
    idx = {name: i for i, name in enumerate(header)}
    required = {"provider", "kind", "enabled", "extra usage", "status"}
    missing = sorted(required - set(idx))
    if missing:
        return [], f"bb pool account list missing required columns ({', '.join(missing)}); refusing to run"
    window_key = "windows" if "windows" in idx else ("5h" if "5h" in idx else None)
    if window_key is None:
        return [], "bb pool account list missing quota window column; refusing to run"
    parsed = []
    for line_no, raw in enumerate(lines[1:], 2):
        cols = [c.strip() for c in raw.split("\t")]
        if len(cols) < len(header):
            return [], f"malformed bb pool account list row at line {line_no}; refusing to run"
        parsed.append({
            "provider": cols[idx["provider"]].lower(),
            "kind": cols[idx["kind"]].lower(),
            "enabled": cols[idx["enabled"]].lower(),
            "window": cols[idx[window_key]],
            "extra_usage": cols[idx["extra usage"]].lower(),
            "status": cols[idx["status"]].lower(),
        })
    return parsed, ""


def preflight(text: str = None, provider: str = "claudeAgent", env: dict | None = None) -> tuple:
    """Return (ok, message) verifying Claude subscription posture and zero metered key."""
    if provider not in ALLOWED_T3_PROVIDERS:
        return False, f"unsupported provider {provider!r} for claude skill-routing eval; refusing to run"
    check_env = os.environ if env is None else env
    if (check_env.get("ANTHROPIC_API_KEY") or "").strip():
        return False, "ANTHROPIC_API_KEY is set; unset it so metered API billing cannot be used"
    if text is None:
        try:
            r = subprocess.run(["bb", "pool", "account", "list"], capture_output=True, text=True, timeout=60)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            return False, f"bb pool account list unavailable: {exc}"
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or f"exit {r.returncode}")[-200:]
            return False, "bb pool account list failed: " + detail
        text = r.stdout
    rows, parse_err = _parse_account_rows(text)
    if parse_err:
        return False, parse_err
    for row in rows:
        if row["provider"] != "claude" or row["enabled"] != "true":
            continue
        if row["kind"] != "oauth":
            return False, "an enabled non-oauth claude account is in the pool; refusing to run"
        if row["extra_usage"] != "rejected":
            return False, "an enabled claude account does not reject paid extra usage; refusing to run"
    for row in rows:
        if (row["provider"] == "claude" and row["kind"] == "oauth" and row["enabled"] == "true"
                and row["extra_usage"] == "rejected" and row["status"] == "ready"):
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
        if p.stem in RETIRED_SHADOWED_COMMANDS:
            continue
        cat.setdefault(p.stem, description(p))
    cat.update(EXTERNAL)
    return cat


def build_prompt(cat, items, max_desc_chars: int | None = None):
    if max_desc_chars is not None:
        if isinstance(max_desc_chars, bool) or not isinstance(max_desc_chars, int) or max_desc_chars <= 0:
            raise ValueError(f"max_desc_chars must be a positive integer or None, got {max_desc_chars!r}")
    lines = ["You route user requests to skills. Available skills (name: description):", ""]
    lines += [
        f"- {n}: {d if max_desc_chars is None else d[:max_desc_chars]}"
        for n, d in cat.items()
    ]
    lines += ["", 'For each numbered request below, name the ONE skill you would load, or "none" if no skill applies.',
              'Do not invoke any tools or read any files. Reply with ONLY a JSON object mapping the request number (string) to the skill name. No prose.', ""]
    lines += [f"{n}. {it['prompt']}" for n, (_, it) in enumerate(items, 1)]
    return "\n".join(lines)


def _batch_schema(count: int) -> dict:
    props = {str(i): {"type": "string"} for i in range(1, count + 1)}
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def resolve_model(model: str | None, transport: str, provider: str) -> str:
    if provider not in ALLOWED_T3_PROVIDERS:
        raise ValueError(f"unsupported provider: {provider}")
    chosen = (model or "sonnet").strip()
    if not chosen:
        raise ValueError("model must be non-empty")
    if FORBIDDEN_MODEL_RE.search(chosen):
        raise ValueError(f"forbidden model: {chosen}")
    # Both transports run Claude. Refuse here, before any child process starts.
    return MODEL_CATALOG.claude_launch_model(CLAUDE_MODEL_SLOTS.get(chosen.lower(), chosen))


def sanitized_child_env(transport: str, env: dict | None = None) -> dict[str, str]:
    base = dict(os.environ if env is None else env)
    if (base.get("ANTHROPIC_API_KEY") or "").strip():
        raise ValueError("ANTHROPIC_API_KEY is set; refusing to run metered API key")
    if transport == "claude":
        for var in SCRUBBED_CLAUDE_ENV_VARS:
            base.pop(var, None)
    return base


def build_command(
    model: str | None,
    transport: str = "claude",
    provider: str = "claudeAgent",
    *,
    t3_project: str | None = None,
    schema_path: str | None = None,
) -> list[str]:
    # The host's default effort may be above the model's cap, so name the effort.
    resolved, effort = _CATALOG_MODULE.claude_launch_args(resolve_model(model, transport, provider))
    if transport == "claude":
        return [
            os.environ.get("CLAUDE_CLI", "claude"),
            "--print",
            "--output-format", "text",
            "--max-turns", "1",
            "--tools=",
            "--setting-sources=",
            "--strict-mcp-config",
            '--mcp-config={"mcpServers":{}}',
            "--no-session-persistence",
            "--disable-slash-commands",
            "--no-chrome",
            "--model", resolved,
            *(["--effort", effort] if effort else []),
        ]
    if transport == "t3":
        if not t3_project:
            raise ValueError("t3 transport requires an explicit isolated project path")
        cmd = [
            os.environ.get("T3_CLI", "t3"),
            "thread", "start",
            "--title", "Clavain skill routing eval",
            "--provider", provider,
            "--model", resolved,
            *(["--option", f"effort={effort}"] if effort else []),
        ]
        if schema_path:
            cmd += ["--output-schema", schema_path]
        cmd += ["--wait", "--json", t3_project, "-"]
        return cmd
    raise ValueError(f"unsupported transport: {transport}")


def extract_reply_text(stdout: str, transport: str) -> tuple[str, str]:
    """Return (reply_text, error_detail) for the selected transport."""
    if transport != "t3":
        return stdout, ""
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return stdout, ""
    if not isinstance(payload, dict):
        return stdout, ""
    if payload.get("error"):
        return "", str(payload["error"])
    status = payload.get("status")
    if isinstance(status, str) and status.lower() in ("failed", "error", "cancelled", "canceled"):
        return "", f"t3 thread ended with status {status}"
    for key in ("output", "reply", "text", "message", "content"):
        val = payload.get(key)
        if isinstance(val, dict):
            return json.dumps(val), ""
        if isinstance(val, str) and val.strip():
            return val, ""
    return "", "t3 reply contained no output or reply text"


def ask(
    prompt,
    model,
    transport="claude",
    provider="claudeAgent",
    *,
    t3_project: str | None = None,
    batch_size: int | None = None,
    env: dict | None = None,
):
    try:
        child_env = sanitized_child_env(transport, env=env)
    except ValueError as exc:
        return None, None, str(exc)

    with tempfile.TemporaryDirectory(prefix="clavain-skill-eval-") as scratch:
        schema_path = None
        if transport == "t3" and batch_size:
            schema_file = Path(scratch) / "schema.json"
            schema_file.write_text(json.dumps(_batch_schema(batch_size)))
            schema_path = str(schema_file)
        project_arg = t3_project or scratch
        try:
            cmd = build_command(
                model,
                transport=transport,
                provider=provider,
                t3_project=project_arg if transport == "t3" else None,
                schema_path=schema_path,
            )
        except ValueError as exc:
            return None, None, str(exc)
        try:
            r = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                timeout=600,
                cwd=scratch,
                env=child_env,
            )
        except FileNotFoundError as exc:
            return None, None, f"binary not found: {exc.filename or cmd[0]}"
        except subprocess.TimeoutExpired:
            return None, None, f"{transport} eval timed out after 600s"

    if r.returncode != 0:
        _, parsed_err = extract_reply_text(r.stdout, transport) if transport == "t3" else ("", "")
        detail = (r.stderr or parsed_err or r.stdout or f"exit code {r.returncode}").strip()[-300:]
        return None, None, detail
    if os.environ.get("EVAL_RAW_OUT"):
        Path(os.environ["EVAL_RAW_OUT"]).write_text(r.stdout)
    reply_text, reply_err = extract_reply_text(r.stdout, transport)
    if reply_err:
        return None, None, reply_err[-300:]
    m = re.search(r"\{.*\}", reply_text, re.S)
    try:
        return json.loads(m.group(0)), None, ""
    except (AttributeError, json.JSONDecodeError):
        return None, None, "unparseable reply"


def load_cases(path: Path = EVALS) -> list[dict]:
    """Load routing eval cases and fail closed on empty, malformed, duplicate, or out-of-bounds suites."""
    cases = json.loads(Path(path).read_text())
    if not isinstance(cases, list) or not cases:
        raise ValueError("routing eval file must be a non-empty JSON list")
    if len(cases) < MIN_ROUTING_CASES:
        raise ValueError(f"routing eval has {len(cases)} cases, below minimum {MIN_ROUTING_CASES}")
    if len(cases) > MAX_ROUTING_CASES:
        raise ValueError(f"routing eval has {len(cases)} cases, exceeding cap {MAX_ROUTING_CASES}")
    seen_prompts: set[str] = set()
    for idx, item in enumerate(cases):
        if not isinstance(item, dict):
            raise ValueError(f"routing eval case {idx} must be a JSON object")
        for key in ("prompt", "expected", "why"):
            val = item.get(key)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"routing eval case {idx} missing non-empty {key}")
        norm_prompt = item["prompt"].strip().lower()
        if norm_prompt in seen_prompts:
            raise ValueError(f"duplicate routing eval prompt at index {idx}")
        seen_prompts.add(norm_prompt)
    return cases


def sample_items(allitems: list, limit: int) -> list:
    """Evenly sample up to `limit` items spanning [0, len(allitems)-1] inclusive."""
    n = len(allitems)
    if limit >= n:
        return list(allitems)
    if limit == 1:
        return [allitems[0]]
    indices = [round(i * (n - 1) / (limit - 1)) for i in range(limit)]
    return [allitems[idx] for idx in indices]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=positive_int, default=10)
    ap.add_argument("--batch-size", type=positive_int, default=10)
    ap.add_argument("--model", default=None)
    ap.add_argument("--transport", choices=("claude", "t3"), default="claude",
                    help="dispatch transport: isolated tool-free claude --print (default) or native t3 thread start")
    ap.add_argument("--provider", choices=ALLOWED_T3_PROVIDERS, default="claudeAgent",
                    help="T3 provider instance id when --transport=t3 (default: claudeAgent)")
    ap.add_argument("--t3-project", default=None,
                    help="Optional T3 project path for --transport=t3 (defaults to an empty scratch dir, never repo root)")
    ap.add_argument("--dry-run", action="store_true", help="print the first batch prompt and exit")
    a = ap.parse_args(argv)
    try:
        resolve_model(a.model, a.transport, a.provider)
    except ValueError as exc:
        print(f"invalid model/provider: {exc}", file=sys.stderr); return 2
    if not a.dry_run:
        ok, msg = preflight(provider=a.provider)
        if not ok:
            print(f"preflight: {msg}", file=sys.stderr); return 2
    try:
        allitems = list(enumerate(load_cases(EVALS)))
    except (OSError, ValueError) as exc:
        print(f"invalid eval cases: {exc}", file=sys.stderr); return 2
    items = sample_items(allitems, a.limit)
    cat = catalog()
    if a.dry_run:
        print(build_prompt(cat, items[: a.batch_size])); return 0
    passed = failed = not_run = strict_passed = 0
    own = own_names()
    misses, usages = [], []
    for s in range(0, len(items), a.batch_size):
        batch = items[s : s + a.batch_size]
        ans, usage, err = ask(
            build_prompt(cat, batch),
            a.model,
            transport=a.transport,
            provider=a.provider,
            t3_project=a.t3_project,
            batch_size=len(batch),
        )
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
    return 0 if ran > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
