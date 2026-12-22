"""Pins tests/evals/skill-routing.json: schema, real skill names, negatives, no duplicates."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVALS = ROOT / "tests" / "evals" / "skill-routing.json"

EXPECTED_EXTERNAL_ALEPH_SKILLS = {
    "interflux:aleph-flux",
    "interflux:aleph-peer",
    "interflux:aleph-research",
    "interflux:aleph-trace",
    "interflux:aleph-dialectic",
    "interflux:aleph-agent-arch",
    "interwatch:aleph-docs",
    "intermem:aleph-memory",
    "intervox:aleph-voice",
    "interlab:aleph-lab",
    "interstat:aleph-cost",
    "interpath:aleph-artifacts",
    "intersearch:aleph-session",
    "intersight:aleph-design-audit",
    "interskill:aleph-skill",
    "interplug:aleph-plugin",
    "interhelm:aleph-diagnostics",
}

RETIRED_ROUTING_TARGETS = {
    "interflux:flux-drive",
    "systematic-debugging",
    "verification-before-completion",
    "test-driven-development",
    "tdd",
    "verify",
}


def _load_script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("evalscript", ROOT / "scripts" / "eval-skill-routing.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


EXTERNAL = set(_load_script().EXTERNAL)  # single source of truth shared with eval-skill-routing.py


def _known():
    names = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    names |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    return names | EXTERNAL | {"none"}


def _load():
    return json.loads(EVALS.read_text())


def test_size_and_schema():
    m = _load_script()
    data = _load()
    assert m.MIN_ROUTING_CASES <= len(data) <= m.MAX_ROUTING_CASES
    assert m.MAX_ROUTING_CASES == 120
    for e in data:
        assert set(e) == {"prompt", "expected", "why"}
        assert all(isinstance(v, str) and v.strip() for v in e.values())


def test_expected_skills_exist():
    known = _known()
    bad = [e["expected"] for e in _load() if e["expected"] not in known]
    assert not bad, f"unknown expected skills: {bad}"


def test_external_catalogue_covers_live_aleph_skills():
    m = _load_script()
    assert set(m.EXTERNAL) == EXPECTED_EXTERNAL_ALEPH_SKILLS
    # Semantic anchors drawn from each live SKILL.md frontmatter so drifted/invented descriptions fail closed.
    semantic_anchors = {
        "interflux:aleph-flux": ("multi-agent review", "pr diff", "parallel specialist", "design doc", "melange"),
        "interflux:aleph-peer": ("cross-model", "disagreement"),
        "interflux:aleph-research": ("deep research", "pollard"),
        "interflux:aleph-trace": ("integration gap", "event-bus"),
        "interflux:aleph-dialectic": ("electric monks", "dialectic"),
        "interflux:aleph-agent-arch": ("agent-native", "action parity"),
        "interwatch:aleph-docs": ("documentation lifecycle", "drift"),
        "intermem:aleph-memory": ("auto-memory", "memory.md"),
        "intervox:aleph-voice": ("measured voice", "llmism", "stylometric"),
        "interlab:aleph-lab": ("profile mode, no mcp", "when something is slow", "experiment", "mutation provenance"),
        "interstat:aleph-cost": ("token efficiency", "cost"),
        "interpath:aleph-artifacts": ("roadmaps", "prds"),
        "intersearch:aleph-session": ("past-session", "cass"),
        "intersight:aleph-design-audit": ("w3c dtcg", "component inventory", "url"),
        "interskill:aleph-skill": ("skill authoring", "progressive disclosure"),
        "interplug:aleph-plugin": ("plugin development", "validate-marketplace"),
        "interhelm:aleph-diagnostics": ("runtime diagnostics", "http health", "app-state", "smoke-test"),
    }
    assert set(semantic_anchors) == EXPECTED_EXTERNAL_ALEPH_SKILLS
    for name, desc in m.EXTERNAL.items():
        assert isinstance(desc, str) and desc.strip(), f"empty external description for {name}"
        assert len(desc) <= 300, f"external description too long for {name}: {len(desc)} chars"
        lower = desc.lower()
        for anchor in semantic_anchors[name]:
            assert anchor in lower, f"{name} description missing live anchor {anchor!r}: {desc!r}"
    # Guard specifically against the voice/audio conflation.
    assert "dictation" not in m.EXTERNAL["intervox:aleph-voice"].lower()
    assert "audio" not in m.EXTERNAL["intervox:aleph-voice"].lower()
    # Guard against artificially injecting unshipped eval keywords into interlab:aleph-lab.
    assert "benchmark" not in m.EXTERNAL["interlab:aleph-lab"].lower()


def test_no_stale_retired_routing_targets():
    stale = [e["expected"] for e in _load() if e["expected"] in RETIRED_ROUTING_TARGETS]
    assert not stale, f"stale retired targets in skill-routing.json: {stale}"


def test_retired_targets_not_offered_in_catalog_and_aliased():
    m = _load_script()
    cat = m.catalog()
    offered_retired = sorted(RETIRED_ROUTING_TARGETS & set(cat))
    assert not offered_retired, f"retired targets offered in prompt catalog: {offered_retired}"
    own = m.own_names()
    assert m.canon("tdd", own) == "aleph-tdd"
    assert m.canon("clavain:tdd", own) == "aleph-tdd"
    assert m.canon("verify", own) == "aleph-verify"
    assert m.canon("clavain:verify", own) == "aleph-verify"
    assert m.canon("flux-drive", own) == "interflux:aleph-flux"
    assert m.canon("interflux:flux-drive", own) == "interflux:aleph-flux"


def test_top_skills_and_aleph_neighbors_covered():
    covered = {e["expected"] for e in _load()}
    required = {
        "using-clavain",
        "aleph-debug",
        "aleph-tdd",
        "aleph-verify",
        "code-review-discipline",
        "aleph-beads",
        "land",
    } | EXPECTED_EXTERNAL_ALEPH_SKILLS
    missing = sorted(required - covered)
    assert not missing, f"missing routing coverage for required skills: {missing}"


def test_negatives_present():
    assert sum(e["expected"] == "none" for e in _load()) >= 12


def test_no_duplicate_prompts():
    prompts = [e["prompt"].strip().lower() for e in _load()]
    assert len(prompts) == len(set(prompts))


def test_load_cases_fails_closed_on_malformed_or_out_of_bounds(tmp_path):
    import pytest
    m = _load_script()

    def _valid(n):
        return [{"prompt": f"prompt {i}", "expected": "none", "why": "reason"} for i in range(n)]

    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    with pytest.raises(ValueError, match="non-empty"):
        m.load_cases(empty)

    too_few = tmp_path / "too-few.json"
    too_few.write_text(json.dumps(_valid(1)))
    with pytest.raises(ValueError, match="below minimum"):
        m.load_cases(too_few)

    oversized = tmp_path / "oversized.json"
    oversized.write_text(json.dumps(_valid(m.MAX_ROUTING_CASES + 1)))
    with pytest.raises(ValueError, match="exceeding cap"):
        m.load_cases(oversized)

    bad_item = _valid(m.MIN_ROUTING_CASES)
    bad_item[0] = "not-an-object"
    f_non_dict = tmp_path / "non-dict.json"
    f_non_dict.write_text(json.dumps(bad_item))
    with pytest.raises(ValueError, match="JSON object"):
        m.load_cases(f_non_dict)

    missing_exp = _valid(m.MIN_ROUTING_CASES)
    del missing_exp[3]["expected"]
    f_missing = tmp_path / "missing-expected.json"
    f_missing.write_text(json.dumps(missing_exp))
    with pytest.raises(ValueError, match="expected"):
        m.load_cases(f_missing)

    blank_prompt = _valid(m.MIN_ROUTING_CASES)
    blank_prompt[2]["prompt"] = "   "
    f_blank = tmp_path / "blank-prompt.json"
    f_blank.write_text(json.dumps(blank_prompt))
    with pytest.raises(ValueError, match="prompt"):
        m.load_cases(f_blank)

    dup_prompt = _valid(m.MIN_ROUTING_CASES)
    dup_prompt[1]["prompt"] = dup_prompt[0]["prompt"].upper()
    f_dup = tmp_path / "dup-prompt.json"
    f_dup.write_text(json.dumps(dup_prompt))
    with pytest.raises(ValueError, match="duplicate"):
        m.load_cases(f_dup)


def test_sample_items_spans_full_suite_including_tail():
    m = _load_script()
    items = list(enumerate(_load()))
    n = len(items)
    for limit in (10, 50):
        sampled = m.sample_items(items, limit)
        idxs = [i for i, _ in sampled]
        assert len(idxs) == limit
        assert idxs == sorted(set(idxs))
        assert idxs[0] == 0 and idxs[-1] == n - 1
    assert [i for i, _ in m.sample_items(items, 1)] == [0]
    assert len(m.sample_items(items, n + 5)) == n


def test_public_hygiene():
    files = [EVALS, ROOT / "scripts" / "eval-skill-routing.py", Path(__file__)]
    needles = ("/ho" + "me/", "th" + "r_", "m" + "k-")
    for f in files:
        text = f.read_text()
        for needle in needles:
            assert needle not in text, f"{needle!r} in {f.name}"


def test_canon_namespace():
    c = _load_script().canon
    assert c("flux-drive") == c("interflux:aleph-flux")
    assert c("interflux:flux-drive") == c("interflux:aleph-flux")
    assert c("unrelated:flux-drive") != c("interflux:aleph-flux")
    assert c("unrelated:aleph-flux") != c("interflux:aleph-flux")
    assert c("anything:none") != c("none")
    assert c("/none") == "none"


def _stock_header():
    return "\t".join([
        "ID", "Label", "Email", "Provider", "Kind", "Plan", "Active",
        "Enabled", "Priority", "Windows", "Extra usage", "Fable", "Status",
    ]) + "\n"


def _stock_row(kind, en, win, extra, st, provider="claude"):
    return "\t".join(["id", "lbl", "a@b", provider, kind, "Ultra", "yes", en, "1", win, extra, "-", st]) + "\n"


def test_preflight_stock_bb_052_and_fail_closed():
    pf = _load_script().preflight
    hdr = _stock_header()
    clean_env = {"PATH": "/usr/bin"}

    assert pf(hdr + _stock_row("oauth", "true", "7d=27% 2026-12-19T19:00:00Z", "rejected", "ready"), env=clean_env)[0]
    assert not pf(hdr + _stock_row("oauth", "true", "7d=27% 2026-12-19T19:00:00Z", "allowed", "ready"), env=clean_env)[0]
    assert not pf(hdr + _stock_row("oauth", "true", "7d=27% 2026-12-19T19:00:00Z", "", "ready"), env=clean_env)[0]
    assert not pf(hdr + _stock_row("oauth", "true", "7d=100% 2026-12-19T17:00:00Z", "rejected", "exhausted"), env=clean_env)[0]
    assert not pf(hdr + _stock_row("oauth", "true", "7d=100.0% 2026-12-19T17:00:00Z", "rejected", "ready"), env=clean_env)[0]
    assert not pf(hdr + _stock_row("api_key", "true", "7d=0%", "rejected", "ready"), env=clean_env)[0]
    assert not pf(hdr + _stock_row("oauth", "false", "7d=0%", "rejected", "ready"), env=clean_env)[0]
    assert not pf(hdr, env=clean_env)[0]

    # Exhausted reserve alongside a ready account passes when every enabled account rejects extra usage.
    mixed = (
        _stock_row("oauth", "true", "7d=100% 2026-12-19T17:00:00Z", "rejected", "exhausted")
        + _stock_row("oauth", "true", "7d=1% 2026-12-26T02:00:00Z", "rejected", "ready")
    )
    assert pf(hdr + mixed, env=clean_env)[0]

    # Missing Extra usage column (legacy format) fails closed because zero extra usage cannot be proven.
    legacy_hdr = "\t".join(["ID", "Label", "Email", "Provider", "Kind", "Enabled", "Priority", "5h", "Status"]) + "\n"
    legacy_row = "\t".join(["i", "l", "e", "claude", "oauth", "true", "1", "0%", "ready"]) + "\n"
    assert not pf(legacy_hdr + legacy_row, env=clean_env)[0]

    # Truncated/malformed rows fail closed rather than being skipped silently.
    good = _stock_row("oauth", "true", "7d=5%", "rejected", "ready")
    short_row = "id\tlbl\ta@b\tclaude\tapi_key\n"
    assert not pf(hdr + good + short_row, env=clean_env)[0]

    # Non-claudeAgent provider and ANTHROPIC_API_KEY env var both fail closed.
    assert not pf(hdr + good, provider="codex", env=clean_env)[0]
    assert not pf(hdr + good, env={"ANTHROPIC_API_KEY": "sk-dummy-test-key"})[0]


def test_preflight_rejects_any_enabled_non_oauth():
    m = _load_script()
    hdr = _stock_header()
    clean_env = {"PATH": "/usr/bin"}
    good = _stock_row("oauth", "true", "7d=0%", "rejected", "ready")
    assert m.preflight(hdr + good, env=clean_env)[0]
    assert not m.preflight(hdr + good + _stock_row("api_key", "true", "7d=0%", "rejected", "ready"), env=clean_env)[0]
    assert m.preflight(hdr + good + _stock_row("api_key", "false", "7d=0%", "rejected", "ready"), env=clean_env)[0]


def test_build_command_transports_and_model_denylist():
    import pytest
    m = _load_script()

    claude_cmd = m.build_command("sonnet", transport="claude")
    assert "--print" in claude_cmd and "--no-session-persistence" in claude_cmd
    assert "--tools=" in claude_cmd and "--setting-sources=" in claude_cmd
    assert "--strict-mcp-config" in claude_cmd and "--max-turns" in claude_cmd
    assert claude_cmd[claude_cmd.index("--model") + 1] == "claude-sonnet-5-6"
    # Sonnet 5.6 may not run above medium, so neither transport leaves it to the host.
    assert claude_cmd[claude_cmd.index("--effort") + 1] == "medium"
    assert "pool" not in claude_cmd

    t3_cmd = m.build_command("sonnet", transport="t3", provider="claudeAgent", t3_project="/tmp/empty", schema_path="/tmp/s.json")
    assert t3_cmd[1:3] == ["thread", "start"]
    assert "--provider" in t3_cmd and t3_cmd[t3_cmd.index("--provider") + 1] == "claudeAgent"
    assert "--model" in t3_cmd and t3_cmd[t3_cmd.index("--model") + 1] == "claude-sonnet-5-6"
    assert t3_cmd[t3_cmd.index("--option") + 1] == "effort=medium"
    assert "--output-schema" in t3_cmd and t3_cmd[t3_cmd.index("--output-schema") + 1] == "/tmp/s.json"
    assert "--wait" in t3_cmd and "--json" in t3_cmd and t3_cmd[-2:] == ["/tmp/empty", "-"]
    assert "pool" not in t3_cmd and "exec" not in t3_cmd

    for transport in ("claude", "t3"):
        uncapped = m.build_command("opus", transport=transport, t3_project="/tmp/empty")
        assert "claude-opus-5-6" in uncapped and not {"--effort", "--option"} & set(uncapped)

    # Denylist precision: catch variants of 6.2 without false-positiving 6.20 or dates.
    for bad in ("gpt-6.2-astra", "openai/gpt-6.2", "gpt6.2", "gpt-06.2-sol"):
        with pytest.raises(ValueError, match="forbidden model"):
            m.resolve_model(bad, "claude", "claudeAgent")
    # Not 6.2, but still not a Claude model that the catalog lists as active.
    for bad in ("gpt-6.20", "gpt-6-2026-01-01", "claude-opus-5-99", "claude-haiku-5-5"):
        for transport in ("claude", "t3"):
            with pytest.raises(ValueError, match="(?i)not (listed|active)|dispatch.models"):
                m.resolve_model(bad, transport, "claudeAgent")

    with pytest.raises(ValueError, match="unsupported provider"):
        m.build_command("sonnet", transport="t3", provider="codex", t3_project="/tmp/empty")


def test_extract_reply_text_t3_real_envelopes():
    m = _load_script()
    ok_output = json.dumps({"threadId": "t1", "runId": "r1", "status": "completed", "reply": "", "error": None, "output": {"1": "route"}})
    text, err = m.extract_reply_text(ok_output, "t3")
    assert err == "" and json.loads(text) == {"1": "route"}

    ok_reply = json.dumps({"threadId": "t1", "runId": "r1", "status": "completed", "reply": '{"1": "none"}', "error": None})
    text, err = m.extract_reply_text(ok_reply, "t3")
    assert err == "" and text == '{"1": "none"}'

    failed = json.dumps({"threadId": "t1", "runId": "r1", "status": "failed", "reply": "", "error": "rate limit"})
    text, err = m.extract_reply_text(failed, "t3")
    assert text == "" and "rate limit" in err

    text, err = m.extract_reply_text('{"1": "route"}', "claude")
    assert err == "" and text == '{"1": "route"}'


def test_ask_and_main_mocked_transports_and_env_scrubbing(monkeypatch):
    import subprocess
    m = _load_script()
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["cwd"] = kwargs["cwd"]
        seen["env"] = kwargs["env"]
        if cmd[0].endswith("t3"):
            out = json.dumps({"threadId": "t1", "runId": "r1", "status": "completed", "reply": "", "error": None, "output": {"1": "route"}})
        else:
            out = '{"1": "route"}'
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(m.subprocess, "run", fake_run)

    # Claude transport scrubs ANTHROPIC_AUTH_TOKEN/BASE_URL, refuses ANTHROPIC_API_KEY, and isolates cwd away from ROOT.
    ans, _, err = m.ask(
        "prompt", "sonnet", transport="claude",
        env={"PATH": "/usr/bin", "ANTHROPIC_AUTH_TOKEN": "tok", "ANTHROPIC_BASE_URL": "http://127.0.0.1:1/pool"},
    )
    assert err == "" and ans == {"1": "route"}
    assert "ANTHROPIC_AUTH_TOKEN" not in seen["env"]
    assert "ANTHROPIC_BASE_URL" not in seen["env"]
    assert Path(seen["cwd"]) != ROOT

    ans, _, err = m.ask("prompt", "sonnet", transport="claude", env={"PATH": "/usr/bin", "ANTHROPIC_API_KEY": "sk-dummy"})
    assert ans is None and "ANTHROPIC_API_KEY" in err

    # T3 transport isolates project arg away from ROOT and passes --output-schema.
    ans, _, err = m.ask("prompt", "sonnet", transport="t3", provider="claudeAgent", batch_size=1, env={"PATH": "/usr/bin"})
    assert err == "" and ans == {"1": "route"}
    assert "--output-schema" in seen["cmd"]
    assert seen["cmd"][-2] != str(ROOT)

    # Empty stderr on failure still surfaces structured T3 error and main exits non-zero when ran == 0.
    def fake_fail(cmd, **kwargs):
        out = json.dumps({"threadId": "t1", "runId": "r1", "status": "failed", "reply": "", "error": "quota blocked"})
        return subprocess.CompletedProcess(cmd, 1, stdout=out, stderr="")

    monkeypatch.setattr(m.subprocess, "run", fake_fail)
    ans, _, err = m.ask("prompt", "sonnet", transport="t3", provider="claudeAgent", batch_size=1, env={"PATH": "/usr/bin"})
    assert ans is None and "quota blocked" in err

    monkeypatch.setattr(m, "preflight", lambda provider="claudeAgent": (True, ""))
    assert m.main(["--limit", "1", "--batch-size", "1", "--transport", "t3"]) == 1


def test_positive_int():
    import argparse
    import pytest
    pi = _load_script().positive_int
    assert pi("3") == 3
    for bad in ("0", "-1"):
        with pytest.raises(argparse.ArgumentTypeError):
            pi(bad)


def test_clavain_prefix_alias():
    m = _load_script()
    own = m.own_names()
    assert "route" in own
    assert m.canon("clavain:route", own) == m.canon("route", own)
    assert m.canon("clavain:not-a-real-skill", own) != m.canon("not-a-real-skill", own)
    assert m.canon("unrelated:route", own) != "route"
    assert m.canon("anything:none", own) != "none"
    assert m.canon("clavain:none", own) != "none"
    assert m.canon("flux-drive", own) == "interflux:aleph-flux"
    assert m.canon("interflux:flux-drive", own) == "interflux:aleph-flux"


def test_strict_and_normalized_both_computed():
    m = _load_script()
    own = m.own_names()
    assert m.score("clavain:route", "route", own) == (False, True)
    assert m.score("route", "route", own) == (True, True)
    assert m.score("clavain:not-a-real-skill", "not-a-real-skill", own) == (False, False)


def _prompt_completeness_violations(prompt: str, cat: dict[str, str]) -> list[str]:
    """Return violations when any catalog description is truncated or land's PR-stop tail is missing."""
    violations: list[str] = []
    for name, desc in cat.items():
        expected_line = f"- {name}: {desc}"
        if expected_line not in prompt:
            violations.append(f"truncated or missing full description for {name}")
    if "land" in cat and "merge-ready pull request" not in prompt.lower():
        violations.append("land description missing 'merge-ready pull request' tail in prompt")
    return violations


def _routing_anchor_violations(
    cat: dict[str, str],
    anchors: dict[str, tuple[str, ...]],
    forbidden: dict[str, tuple[str, ...]] | None = None,
) -> list[str]:
    """Return violations when any skill misses required anchors or carries forbidden tokens."""
    violations: list[str] = []
    for name, required in anchors.items():
        desc = cat.get(name, "")
        if not desc:
            violations.append(f"missing catalog description for {name}")
            continue
        lower = desc.lower()
        for phrase in required:
            if phrase not in lower:
                violations.append(f"{name} missing routing anchor {phrase!r}")
    for name, banned in (forbidden or {}).items():
        lower = cat.get(name, "").lower()
        for phrase in banned:
            if phrase in lower:
                violations.append(f"{name} contains forbidden injected token {phrase!r}")
    return violations


def _main_truncation_call_violations(source: str) -> list[str]:
    """Ensure every build_prompt() call inside main() omits any max_desc_chars truncation cap."""
    import ast

    tree = ast.parse(source)
    main_fn = next(
        (node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main"),
        None,
    )
    if main_fn is None:
        return ["main() function not found"]

    calls = [
        node
        for node in ast.walk(main_fn)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "build_prompt"
    ]
    if len(calls) < 2:
        return [f"expected >= 2 build_prompt() call sites in main(), found {len(calls)}"]

    violations: list[str] = []
    for call in calls:
        if len(call.args) > 2:
            violations.append(f"line {call.lineno}: positional max_desc_chars passed to build_prompt()")
        for kw in call.keywords:
            if kw.arg == "max_desc_chars":
                if not (isinstance(kw.value, ast.Constant) and kw.value.value is None):
                    violations.append(f"line {call.lineno}: non-None max_desc_chars passed to build_prompt()")
    return violations


def test_build_prompt_preserves_full_descriptions_and_rejects_truncation():
    """build_prompt() must emit untruncated descriptions (including land's PR-stop tail)."""
    import pytest

    m = _load_script()
    cat = m.catalog()
    items = list(enumerate(_load()[:3]))

    # Non-vacuity: land's description exceeds 220 chars and carries the tail anchor past char 220.
    assert len(cat["land"]) > 220
    assert "merge-ready pull request" in cat["land"].lower()
    assert "merge-ready pull request" not in cat["land"][:220].lower()

    prompt = m.build_prompt(cat, items)
    assert "merge-ready pull request" in prompt
    assert _prompt_completeness_violations(prompt, cat) == []

    # Input validation: max_desc_chars rejects 0, negative ints, booleans, and non-ints.
    for bad in (0, -1, -220, False, True, "220", 1.5):
        with pytest.raises(ValueError, match="max_desc_chars"):
            m.build_prompt(cat, items, max_desc_chars=bad)

    # Planted-inversion negative control (a): restoring 220-char truncation drops land's tail and fails.
    truncated_prompt = m.build_prompt(cat, items, max_desc_chars=220)
    assert "merge-ready pull request" not in truncated_prompt
    trunc_violations = _prompt_completeness_violations(truncated_prompt, cat)
    assert any("land" in v for v in trunc_violations), trunc_violations
    assert any("merge-ready pull request" in v for v in trunc_violations), trunc_violations


def test_main_call_sites_do_not_truncate_prompts_and_planted_inversions(capsys, monkeypatch):
    """main() call sites (--dry-run and live batch) never pass a max_desc_chars cap to build_prompt()."""
    m = _load_script()
    cat = m.catalog()
    script_source = (ROOT / "scripts" / "eval-skill-routing.py").read_text(encoding="utf-8")

    # Static AST guard over both main() call sites.
    assert _main_truncation_call_violations(script_source) == []

    # Planted inversions on main() call sites: passing max_desc_chars=220 (keyword or positional) fails.
    mutated_dry_run = script_source.replace(
        "build_prompt(cat, items[: a.batch_size])",
        "build_prompt(cat, items[: a.batch_size], max_desc_chars=220)",
    )
    assert mutated_dry_run != script_source
    assert _main_truncation_call_violations(mutated_dry_run), "must catch --dry-run truncation cap"

    mutated_batch = script_source.replace(
        "build_prompt(cat, batch)",
        "build_prompt(cat, batch, 220)",
    )
    assert mutated_batch != script_source
    assert _main_truncation_call_violations(mutated_batch), "must catch live batch truncation cap"

    # Runtime verification of --dry-run path.
    assert m.main(["--dry-run", "--limit", "1"]) == 0
    dry_out = capsys.readouterr().out
    assert "merge-ready pull request" in dry_out
    assert _prompt_completeness_violations(dry_out, cat) == []

    # Runtime verification of live batch path (mocked preflight + ask).
    captured: list[str] = []
    monkeypatch.setattr(m, "preflight", lambda provider="claudeAgent": (True, ""))
    monkeypatch.setattr(
        m,
        "ask",
        lambda prompt, *args, **kwargs: (captured.append(prompt) or {"1": "none"}, None, ""),
    )
    assert m.main(["--limit", "1", "--batch-size", "1"]) == 0
    capsys.readouterr()
    assert len(captured) == 1
    assert "merge-ready pull request" in captured[0]
    assert _prompt_completeness_violations(captured[0], cat) == []

    # Runtime planted inversion: if build_prompt is forced to truncate at 220, main() fails completeness.
    real_build_prompt = m.build_prompt
    monkeypatch.setattr(m, "build_prompt", lambda c, it: real_build_prompt(c, it, max_desc_chars=220))
    assert m.main(["--dry-run", "--limit", "1"]) == 0
    truncated_dry = capsys.readouterr().out
    assert _prompt_completeness_violations(truncated_dry, cat), "runtime --dry-run must detect 220-char truncation"


def test_safety_neighbor_disambiguation_anchors_and_planted_inversions():
    """Routing descriptions preserve disambiguation anchors and fail closed on planted reversions."""
    m = _load_script()
    cat = m.catalog()
    anchors = {
        "interflux:aleph-flux": ("multi-agent review", "pr diff", "parallel specialist", "design doc", "melange"),
        "interlab:aleph-lab": ("profile mode, no mcp", "when something is slow", "experiment", "mutation provenance"),
        "interhelm:aleph-diagnostics": ("runtime diagnostics", "http health", "app-state", "smoke-test"),
        "aleph-tdd": ("characterization test", "planted bug"),
        "refactor-safely": ("structural refactoring", "aleph-tdd"),
    }
    forbidden = {
        "interlab:aleph-lab": ("benchmark",),
    }
    assert _routing_anchor_violations(cat, anchors, forbidden) == []

    # Planted-inversion negative controls (b): reverting each disambiguation anchor causes failure.
    reverted_tdd = dict(cat)
    reverted_tdd["aleph-tdd"] = (
        "Implement or fix behavior with a failing regression test first, then verify "
        "the minimal change against the full documented suite; supersedes intertest:test-driven-development."
    )
    tdd_violations = _routing_anchor_violations(reverted_tdd, anchors, forbidden)
    assert any("aleph-tdd" in v and "characterization test" in v for v in tdd_violations), tdd_violations
    assert any("aleph-tdd" in v and "planted bug" in v for v in tdd_violations), tdd_violations

    reverted_refactor = dict(cat)
    reverted_refactor["refactor-safely"] = (
        "Use for significant refactoring — duplication detection, characterization tests, "
        "staged execution, simplicity review."
    )
    refactor_violations = _routing_anchor_violations(reverted_refactor, anchors, forbidden)
    assert any("refactor-safely" in v and "structural refactoring" in v for v in refactor_violations), refactor_violations
    assert any("refactor-safely" in v and "aleph-tdd" in v for v in refactor_violations), refactor_violations

    reverted_flux = dict(cat)
    reverted_flux["interflux:aleph-flux"] = (
        "Unified multi-agent review and research orchestrator across drive (single-pass review/research), "
        "review (multi-track semantic-distance tiers), and melange (adaptive heat-ledger loop); supersedes flux-engine."
    )
    flux_violations = _routing_anchor_violations(reverted_flux, anchors, forbidden)
    assert any("interflux:aleph-flux" in v and "pr diff" in v for v in flux_violations), flux_violations
    assert any("interflux:aleph-flux" in v and "parallel specialist" in v for v in flux_violations), flux_violations

    reverted_lab = dict(cat)
    reverted_lab["interlab:aleph-lab"] = (
        "Measurement-first profiling (use when something is slow and you do not know why) and autonomous "
        "benchmark/experiment --multi loops via interlab MCP with mutation provenance; supersedes autoresearch."
    )
    lab_violations = _routing_anchor_violations(reverted_lab, anchors, forbidden)
    assert any("interlab:aleph-lab" in v and "profile mode, no mcp" in v for v in lab_violations), lab_violations
    assert any("interlab:aleph-lab" in v and "benchmark" in v for v in lab_violations), lab_violations

    reverted_diag_no_http = dict(cat)
    reverted_diag_no_http["interhelm:aleph-diagnostics"] = cat["interhelm:aleph-diagnostics"].replace(
        "HTTP health", "health"
    )
    assert reverted_diag_no_http["interhelm:aleph-diagnostics"] != cat["interhelm:aleph-diagnostics"]
    diag_http_violations = _routing_anchor_violations(reverted_diag_no_http, anchors, forbidden)
    assert any("interhelm:aleph-diagnostics" in v and "http health" in v for v in diag_http_violations), diag_http_violations

    reverted_diag = dict(cat)
    reverted_diag["interhelm:aleph-diagnostics"] = (
        "Unified runtime diagnostics, 6-level diagnostic server maturation, executable smoke-test contracts, "
        "and optional tmux agent health dashboard; supersedes interhelm:{runtime-diagnostics,diagnostic-maturation}."
    )
    diag_violations = _routing_anchor_violations(reverted_diag, anchors, forbidden)
    assert any("interhelm:aleph-diagnostics" in v and "http health" in v for v in diag_violations), diag_violations
    assert any("interhelm:aleph-diagnostics" in v and "app-state" in v for v in diag_violations), diag_violations


def test_a_claude_eval_child_does_not_inherit_an_effort():
    script = _load_script()
    inherited = {"PATH": "/bin", "CLAUDE_CODE_EFFORT_LEVEL": "max"}  # the CLI puts it above --effort
    assert script.sanitized_child_env("claude", inherited) == {"PATH": "/bin"}
