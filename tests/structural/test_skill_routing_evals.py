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
    for name, desc in m.EXTERNAL.items():
        assert isinstance(desc, str) and desc.strip(), f"empty external description for {name}"
        assert len(desc) <= 220, f"external description truncated for {name}: {len(desc)} chars"


def test_no_stale_retired_routing_targets():
    stale = [e["expected"] for e in _load() if e["expected"] in RETIRED_ROUTING_TARGETS]
    assert not stale, f"stale retired targets in skill-routing.json: {stale}"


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
        "interflux:aleph-flux",
        "interflux:aleph-research",
        "interwatch:aleph-docs",
        "intermem:aleph-memory",
        "interlab:aleph-lab",
        "interhelm:aleph-diagnostics",
        "interplug:aleph-plugin",
        "interskill:aleph-skill",
        "interpath:aleph-artifacts",
        "interstat:aleph-cost",
    }
    missing = sorted(required - covered)
    assert not missing, f"missing routing coverage for required skills: {missing}"


def test_negatives_present():
    assert sum(e["expected"] == "none" for e in _load()) >= 12


def test_no_duplicate_prompts():
    prompts = [e["prompt"].strip().lower() for e in _load()]
    assert len(prompts) == len(set(prompts))


def test_load_cases_fails_closed_on_empty_or_oversized(tmp_path):
    import pytest
    m = _load_script()
    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    with pytest.raises(ValueError, match="non-empty"):
        m.load_cases(empty)

    oversized = tmp_path / "oversized.json"
    oversized.write_text(json.dumps([{"prompt": f"p{i}", "expected": "none", "why": "w"} for i in range(m.MAX_ROUTING_CASES + 1)]))
    with pytest.raises(ValueError, match="exceeding cap"):
        m.load_cases(oversized)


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
    assert claude_cmd[claude_cmd.index("--model") + 1] == "sonnet"
    assert "pool" not in claude_cmd

    t3_cmd = m.build_command("sonnet", transport="t3", provider="claudeAgent", t3_project="/tmp/empty", schema_path="/tmp/s.json")
    assert t3_cmd[1:3] == ["thread", "start"]
    assert "--provider" in t3_cmd and t3_cmd[t3_cmd.index("--provider") + 1] == "claudeAgent"
    assert "--model" in t3_cmd and t3_cmd[t3_cmd.index("--model") + 1] == "claude-sonnet-5-5"
    assert "--output-schema" in t3_cmd and t3_cmd[t3_cmd.index("--output-schema") + 1] == "/tmp/s.json"
    assert "--wait" in t3_cmd and "--json" in t3_cmd and t3_cmd[-2:] == ["/tmp/empty", "-"]
    assert "pool" not in t3_cmd and "exec" not in t3_cmd

    # Denylist precision: catch variants of 6.2 without false-positiving 6.20 or dates.
    for bad in ("gpt-6.2-astra", "openai/gpt-6.2", "gpt6.2", "gpt-06.2-sol"):
        with pytest.raises(ValueError, match="forbidden model"):
            m.resolve_model(bad, "claude", "claudeAgent")
    assert m.resolve_model("gpt-6.20", "claude", "claudeAgent") == "gpt-6.20"
    assert m.resolve_model("gpt-6-2026-01-01", "claude", "claudeAgent") == "gpt-6-2026-01-01"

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
