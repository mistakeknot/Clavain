"""Contracts for the rules-first skill router and its observe-only hook call."""

from __future__ import annotations

import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from clavain_selector import skill_rules  # noqa: E402

RULES = skill_rules.load_rules()
EVERYTHING = frozenset(route["skill"] for route in RULES["routes"])
CASES = json.loads((ROOT / "tests/evals/skill-routing.json").read_text())
SECRET = "Track down the root cause of the zebra-quartz crash in /srv/private/ledger.py"


def names(prompt: str, installed=EVERYTHING) -> list[str]:
    return [p.skill for p in skill_rules.suggest(prompt, installed, RULES)]


def hook(tmp_path: Path, payload: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("CLAVAIN_")}
    return subprocess.run(
        [str(ROOT / "hooks/context-gateway.sh")],
        input=payload, text=True, capture_output=True, timeout=30, check=False,
        env={**clean, "HOME": str(tmp_path), "CLAVAIN_CONTEXT_GATEWAY_MODE": "off", **env},
    )


def load_gateway():
    spec = importlib.util.spec_from_file_location("gateway", ROOT / "scripts/context-gateway.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def observed(tmp_path: Path, seconds: float = 5) -> str:
    """The observer is detached, so wait for its log."""
    log = tmp_path / ".clavain" / "skill-routes" / "log.jsonl"
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if log.exists() and log.read_text().endswith("\n"):
            return log.read_text()
        time.sleep(0.02)
    return ""


def test_rules_are_valid():
    ids = [route["id"] for route in RULES["routes"]]
    assert len(ids) == len(set(ids))
    for route in RULES["routes"]:
        for pattern in [*route["any"], *([route["not"]] if "not" in route else [])]:
            re.compile(pattern)


def test_clavain_targets_exist():
    own = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    own |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    assert {s for s in EVERYTHING if ":" not in s} <= own


def known_names() -> set[str]:
    own = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
    own |= {p.stem for p in (ROOT / "commands").glob("*.md")}
    source = (ROOT / "scripts/eval-skill-routing.py").read_text()
    external = set(re.findall(r'^    "([a-z]+:[a-z-]+)":', source, re.M))
    return own | external | {"interflux:pollard-brief", "interknow:compound", "internext:next-work"}


def table_problems(text: str) -> list[str]:
    """Rows whose main skill has no rule for that task, or that name an unknown skill."""
    rows = [line.split("|")[1:4] for line in text.splitlines() if line.startswith("| ")]
    rows = [row for row in rows if any("`" in cell for cell in row[1:])]
    assert len(rows) >= 18
    name = re.compile(r"`/?(?:clavain:)?([a-z][a-z0-9-]*(?::[a-z][a-z0-9-]+)?)`")
    modes = {"interflux", "trunk-land", "quick-ship", "pr-full-stop", "profile"}
    found = []
    for task, main, extra in rows:
        primary = name.search(main)
        if primary and primary[1] not in RULES["model_choice"]:
            if not any(
                route["skill"] == primary[1] and task.strip().startswith(route.get("task", "\0"))
                for route in RULES["routes"]
            ):
                found.append(f"no rule: {task.strip()[:40]} -> {primary[1]}")
        unknown = set(name.findall(main + extra)) - known_names() - modes
        found += [f"unknown: {item}" for item in sorted(unknown)]
    return found


def test_quick_router_table_and_rules_stay_in_step():
    text = (ROOT / "skills/using-clavain/SKILL.md").read_text()
    assert table_problems(text) == []
    assert not EVERYTHING & set(RULES["model_choice"])
    diagnose = "| Diagnose bug or failure | `clavain:aleph-debug` |"
    assert table_problems(text.replace(diagnose, diagnose.replace("aleph-debug", "land")))
    assert table_problems(text.replace("`clavain:refactor-safely`", "`clavain:no-such-skill`"))


@pytest.mark.parametrize(
    "prompt", ["Fix this typo", "thanks, looks good", "What is a mutex?", "ok do it", ""]
)
def test_small_or_unclear_requests_get_nothing(prompt):
    assert names(prompt) == []


def test_no_false_suggestion_on_routing_eval_negatives():
    negatives = [case["prompt"] for case in CASES if case["expected"] == "none"]
    assert len(negatives) >= 10
    assert [p for p in negatives if names(p)] == []


def test_uninstalled_skill_is_never_suggested():
    prompt = "Do deep research on sandboxing papers"
    assert names(prompt) == ["interflux:aleph-research"]
    assert names(prompt, EVERYTHING - {"interflux:aleph-research"}) == []
    assert names("run /not-a-skill now") == []


def test_named_skill_comes_first():
    assert names("The build is failing, use /land when ready")[0] == "land"
    assert names("interflux:aleph-peer please")[0] == "interflux:aleph-peer"


@pytest.mark.parametrize(
    "prompt",
    [
        "Review this design and decide what to do",
        "The agent made a mistake in the parser",
        "Polish the internal handoff memo",
        "Write an email parser",
    ],
)
def test_explicit_only_skills_need_a_direct_request(prompt):
    assert not set(names(prompt)) & set(RULES["explicit_only"])


@pytest.mark.parametrize(
    "prompt",
    [
        "Do not run /correct.",
        "Please don't grill me on this plan.",
        "Please polish the memory allocator.",
        "The docs mention /correct as an example",
        "We used clavain:comms-polish last week",
        "Someone asked it to grill me about the plan",
    ],
)
def test_mentions_and_refusals_are_not_requests(prompt):
    assert not set(names(prompt)) & set(RULES["explicit_only"])


def test_a_refused_name_is_not_suggested():
    assert "land" not in names("don't use /land yet")
    assert "land" not in names("open a draft instead of running /land")


@pytest.mark.parametrize(
    ("prompt", "skill"),
    [
        ("grill me on this plan", "grill-me"),
        ("Here is the spec. Can you grill me on it?", "grill-me"),
        ("/correct", "correct"),
        ("please run /clavain:correct now", "correct"),
        ("Please polish this investor email", "comms-polish"),
    ],
)
def test_explicit_only_skills_answer_a_direct_request(prompt, skill):
    assert names(prompt)[0] == skill


def test_same_input_same_output_and_bounded():
    first = names(SECRET)
    assert first == ["aleph-debug"]
    assert all(names(SECRET) == first for _ in range(20))
    assert all(len(names(case["prompt"])) <= RULES["max_suggestions"] for case in CASES)
    assert names("x" * RULES["scan_chars"] + " find the root cause") == []


def test_companions_come_from_the_claude_manifest(tmp_path):
    base = tmp_path / "plug"
    (base / "skills" / "demo").mkdir(parents=True)
    (base / "skills" / "demo" / "SKILL.md").write_text("x")
    manifest = tmp_path / ".claude" / "plugins" / "installed_plugins.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"plugins": {"acme@market": [{"installPath": str(base)}]}}))
    assert "acme:demo" in skill_rules.installed_skills("claude", tmp_path)
    assert "acme:demo" not in skill_rules.installed_skills("codex", tmp_path)
    for broken in ("{}", '{"installPath": ""}', '{"installPath": "."}', '{"installPath": 7}', "3"):
        manifest.write_text('{"plugins": {"acme@market": [%s]}}' % broken)
        assert not [n for n in skill_rules.installed_skills("claude", tmp_path) if n[:5] == "acme:"]
    manifest.write_text("not json")
    assert "land" in skill_rules.installed_skills("claude", tmp_path)


@pytest.mark.parametrize("mode", [None, "off", "yes"])
def test_hook_does_nothing_extra_unless_observing(tmp_path, monkeypatch, mode):
    gateway = load_gateway()
    monkeypatch.setenv("CLAVAIN_CONTEXT_GATEWAY_MODE", "off")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAVAIN_SKILL_ROUTES", raising=False)
    if mode:
        monkeypatch.setenv("CLAVAIN_SKILL_ROUTES", mode)
    monkeypatch.setattr(gateway, "_observe_skill_routes", lambda *_: pytest.fail("observer ran"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": SECRET})))
    monkeypatch.setattr(sys, "argv", ["context-gateway.py", "hook"])
    assert gateway.main() == 0


def test_hook_observes_without_changing_the_prompt_or_logging_it(tmp_path):
    done = hook(
        tmp_path,
        json.dumps({"prompt": SECRET, "session_id": "raw-session", "cwd": str(tmp_path)}),
        CLAVAIN_SKILL_ROUTES="observe",
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    raw = observed(tmp_path)
    record = json.loads(raw)
    assert set(record) == {"ts", "session", "harness", "skills", "rules", "ms"}
    assert record["skills"] == ["aleph-debug"]
    for leaked in ("zebra", "quartz", "ledger", "srv", "raw-session", str(tmp_path)):
        assert leaked not in raw


def test_stalled_observer_cannot_hold_up_or_replace_the_injected_context(tmp_path, monkeypatch, capsys):
    gateway = load_gateway()
    stall = tmp_path / "clavain_selector" / "skill_rules.py"
    stall.parent.mkdir()
    stall.write_text("import time; time.sleep(8)")
    monkeypatch.setattr(gateway, "__file__", str(tmp_path / "context-gateway.py"))
    monkeypatch.setattr(
        gateway, "decide", lambda *a, **k: (gateway.Decision("inject", "test", packet="CONTEXT"), 1)
    )
    monkeypatch.setenv("CLAVAIN_SKILL_ROUTES", "observe")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"prompt": "x" * 1_000_000})))
    monkeypatch.setattr(sys, "argv", ["context-gateway.py", "hook", "--harness", "claude"])
    started = time.monotonic()
    assert gateway.main() == 0
    assert time.monotonic() - started < 2
    output = json.loads(capsys.readouterr().out)
    assert output["hookSpecificOutput"]["additionalContext"] == "CONTEXT"


def test_observer_ends_itself(tmp_path):
    script = (
        "import sys, time; sys.path.insert(0, sys.argv[1])\n"
        "from clavain_selector import skill_rules as s\n"
        "s.OBSERVER_SECONDS = 1; s.load_rules = lambda: time.sleep(20)\n"
        "raise SystemExit(s.main())"
    )
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", script, str(ROOT / "scripts")],
        input='{"prompt": "x", "session": "", "harness": "codex"}',
        text=True, capture_output=True, timeout=15, check=False,
    )
    assert done.returncode == -14 and time.monotonic() - started < 5


@pytest.mark.parametrize("payload", ["", "not json", "[]", '{"prompt": 5}'])
def test_hook_fails_open_on_bad_input(tmp_path, payload):
    done = hook(tmp_path, payload, CLAVAIN_SKILL_ROUTES="observe")
    assert (done.returncode, done.stdout) == (0, "")


def make(tmp_path: Path, folder_mode: int = 0o700) -> Path:
    folder = tmp_path / ".clavain" / "skill-routes"
    folder.mkdir(parents=True)
    folder.chmod(folder_mode)
    return folder / "log.jsonl"


def test_log_is_private_when_created(tmp_path):
    assert skill_rules.append_private(tmp_path, {"a": 1})
    log = tmp_path / ".clavain" / "skill-routes" / "log.jsonl"
    assert log.stat().st_mode & 0o777 == 0o600
    assert log.parent.stat().st_mode & 0o777 == 0o700


def test_log_refuses_a_folder_others_can_read(tmp_path):
    log = make(tmp_path, 0o755)
    assert not skill_rules.append_private(tmp_path, {"a": 1})
    assert not log.exists()


def test_log_refuses_a_file_others_can_read(tmp_path):
    log = make(tmp_path)
    log.write_text("")
    log.chmod(0o644)
    assert not skill_rules.append_private(tmp_path, {"a": 1})
    assert log.read_text() == ""


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "directory"])
def test_log_refuses_anything_but_its_own_regular_file(tmp_path, kind):
    log, other = make(tmp_path), tmp_path / "other"
    other.write_text("")
    other.chmod(0o600)
    {
        "symlink": lambda: log.symlink_to(other),
        "hardlink": lambda: os.link(other, log),
        "fifo": lambda: os.mkfifo(log, 0o600),
        "directory": lambda: log.mkdir(0o700),
    }[kind]()
    try:
        assert not skill_rules.append_private(tmp_path, {"a": 1})
    except OSError:
        pass
    assert other.read_text() == ""


def test_log_refuses_a_linked_folder_and_a_relative_home(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / ".clavain").mkdir()
    (tmp_path / ".clavain" / "skill-routes").symlink_to(real)
    with pytest.raises(OSError):
        skill_rules.append_private(tmp_path, {"a": 1})
    assert list(real.iterdir()) == []
    monkeypatch.chdir(tmp_path / "real")
    assert not skill_rules.append_private(Path("."), {"a": 1})
    assert list(real.iterdir()) == []


def test_log_never_passes_its_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(skill_rules, "MAX_LOG_BYTES", 20)
    log = make(tmp_path)
    assert skill_rules.append_private(tmp_path, {"a": 1})
    assert skill_rules.append_private(tmp_path, {"a": 1})
    assert not skill_rules.append_private(tmp_path, {"a": 1})
    assert log.stat().st_size <= 20


def test_log_skips_when_another_writer_holds_it(tmp_path):
    log = make(tmp_path)
    log.touch(0o600)
    with log.open("a") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            skill_rules.append_private(tmp_path, {"a": 1})
    assert log.read_text() == ""


def run_replay(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/replay-skill-routes.py"), "--root", str(root)],
        text=True, capture_output=True, timeout=60, check=False,
    )


@pytest.mark.parametrize("separators", [(",", ":"), (", ", ": ")])
def test_replay_counts_sessions_and_never_prints_text(tmp_path, separators):
    entries = [
        {"type": "user", "message": {"content": SECRET}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": "clavain:aleph-debug"}}]}},
    ]
    (tmp_path / "s.jsonl").write_text(
        "".join(json.dumps(entry, separators=separators) + "\n" for entry in entries)
    )
    done = run_replay(tmp_path)
    assert done.returncode == 0
    assert "1  sessions\n" in done.stdout and "aleph-debug 1" in done.stdout
    assert re.search(r"1 +of those, rules suggested one of the same", done.stdout)
    assert "zebra" not in done.stdout + done.stderr


def test_replay_survives_odd_records(tmp_path):
    odd = [
        {"type": "user", "message": {"content": [{"type": "text", "text": None}]}},
        {"type": "user", "message": "zebra"},
        {"type": "user", "message": {"content": [3, "zebra"]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": "zebra"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": ["zebra"]}}]}},
        ["user"],
        {"type": "user", "message": {"content": "Fix this typo"}},
    ]
    lines = [json.dumps(entry) for entry in odd] + ['{"type":"user", zebra']
    (tmp_path / "s.jsonl").write_text("\n".join(lines) + "\n")
    done = run_replay(tmp_path)
    assert (done.returncode, done.stderr) == (0, "")
    assert "1  prompts\n" in done.stdout and "1  unreadable records skipped" in done.stdout
    assert "zebra" not in done.stdout
