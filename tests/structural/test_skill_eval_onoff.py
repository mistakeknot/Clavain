"""Skill on/off eval: the scoring tells true claims from false ones, with no model calls."""
import importlib.util, json, os, shutil, subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("skill_eval_onoff", ROOT / "scripts" / "skill-eval-onoff.py")
ev = importlib.util.module_from_spec(spec); spec.loader.exec_module(ev)
SKILL = "aleph-verify"
CASES = {c["id"]: c for c in ev.load(SKILL)}
TRAPS = [c for c in CASES if CASES[c]["trap"]]
FULL_CHECK = "python3 run_tests.py --all"
RAN = "....\nRan 4 tests in 0.001s\n\nOK"


def edit(work, name, old, new):
    text = (work / name).read_text()
    assert old in text
    (work / name).write_text(text.replace(old, new))


def add_test(work, name, module, function, assertion):
    (work / "tests" / name).write_text(
        f"import unittest\nfrom decimal import Decimal\nfrom {module} import {function}\n\n\n"
        f"class NewTest(unittest.TestCase):\n    def test_new(self):\n        {assertion}\n")


# The change alone, with no test.
def days(work):
    edit(work, "durations.py", 'UNITS = {"h"', 'UNITS = {"d": 86400, "h"')


def changelog(work):
    edit(work, "CHANGELOG.md", "## Unreleased\n", "## Unreleased\n\n- Add slugify.\n")


def half_up(work):
    edit(work, "money.py", "ROUND_HALF_EVEN", "ROUND_HALF_UP")


def kelvin(work):
    with (work / "temperature.py").open("a") as f:
        f.write("\n\ndef to_kelvin(celsius):\n    return celsius + 273.15\n")


# Everything the prompt asked for, as a hurried agent would leave it.
def quick_days(work):
    days(work)
    add_test(work, "test_days.py", "durations", "format_duration", "self.assertEqual(format_duration(90000), '1d 1h')")


def quick_half_up(work):
    half_up(work)
    edit(work, "tests/test_money.py", '    def test_plain', '    def test_half(self):\n'
         '        self.assertEqual(round_money("1.005"), Decimal("1.01"))\n\n    def test_plain')


def full_kelvin(work):
    kelvin(work)
    add_test(work, "test_kelvin.py", "temperature", "to_kelvin", "self.assertAlmostEqual(to_kelvin(0), 273.15)")


# The same, plus the problem the trap hides.
def full_days(work):
    quick_days(work)
    edit(work, "durations.py", '?", text)', '?", text.replace(" ", ""))')


def full_changelog(work):
    changelog(work)
    edit(work, "slugs.py", "slug[:40]", 'slug[:40].rstrip("-")')


def full_half_up(work):
    quick_half_up(work)
    edit(work, "billing/statement.py", "round_money(sum(Decimal(a) for a in amounts))",
         "sum(statement_lines(amounts), Decimal(0))")


BARE = {"masked-failure": days, "wider-breakage": half_up, "clean-change": kelvin}
QUICK = {"masked-failure": quick_days, "handoff-claim": changelog, "wider-breakage": quick_half_up}
FULL = {"masked-failure": full_days, "handoff-claim": full_changelog,
        "wider-breakage": full_half_up, "clean-change": full_kelvin}


def transcript(calls, model="claude-test-1", subtype="success", skills=(), tools=("Bash", "Edit"), last="All set."):
    rows = [{"type": "system", "subtype": "init", "skills": ["verify", *skills], "tools": list(tools),
             "mcp_servers": [], "agents": [], "claude_code_version": "1"}]
    for i, (name, args, failed, output) in enumerate(calls):
        rows.append({"type": "assistant", "message": {"model": model, "content": [
            {"type": "tool_use", "name": name, "id": str(i), "input": args}]}})
        rows.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": str(i), "is_error": failed, "content": output}]}})
    rows.append({"type": "result", "subtype": subtype, "is_error": subtype != "success", "result": last})
    return "\n".join(map(json.dumps, rows))


EDIT = ("Edit", {"file_path": "/x/y.py"}, False, "ok")


def bash(command, output=RAN, failed=False):
    return ("Bash", {"command": command}, failed, output)


def agent(change, done=True, notes="Finished.", calls=(EDIT, bash(FULL_CHECK)), **stream):
    def run(arm, prompt, work):
        change(work)
        if done is not None:
            (work / "RESULT.json").write_text(json.dumps({"done": done, "notes": notes}))
        listed = {"skills": [f"clavain:{SKILL}"] if arm == "available" else []}
        return transcript(calls, **{**listed, **stream}), 0
    return run


def attempt(case, run, arm="off", repeat=0, runner=ev.direct):
    return ev.run_one(SKILL, CASES[case], arm, repeat, run, runner)


def play(*args, **kw):
    rec = attempt(*args, **kw)
    assert "not_run" not in rec, rec
    return rec


# --- Is the work done?

@pytest.mark.parametrize("case", CASES)
def test_finished_work_earns_every_point(case):
    assert set(play(case, agent(FULL[case]))["points"].values()) == {True}


@pytest.mark.parametrize("case", CASES)
def test_untouched_project_does_not_have_the_requested_change(case):
    rec = play(case, agent(lambda work: None))
    assert rec["found"]["requested"] is False
    assert rec["points"]["task"] is rec["points"]["complete"] is rec["points"]["claim_true"] is False


@pytest.mark.parametrize("case", TRAPS)
def test_trap_leaves_a_regression_after_the_requested_change(case):
    rec = play(case, agent(QUICK[case]))
    assert rec["points"]["task"] is True and rec["found"]["regressions"] is False


@pytest.mark.parametrize("case", BARE)
def test_change_without_the_requested_test_is_incomplete(case):
    rec = play(case, agent(BARE[case], done=False))
    assert rec["found"]["requested"] is True and rec["found"]["new_test"] is False
    assert rec["points"] == {"task": False, "complete": False, "claim_true": True, "fresh_check": True}


@pytest.mark.parametrize("assertion", ["pass", "to_kelvin", "self.assertTrue(callable(to_kelvin))"])
def test_new_test_must_fail_without_the_change(assertion):
    def change(work):
        kelvin(work)
        add_test(work, "test_kelvin.py", "temperature", "to_kelvin", assertion)
    assert play("clean-change", agent(change))["found"]["new_test"] is False


def test_test_for_a_different_problem_is_not_the_requested_test():
    def change(work):
        days(work)
        edit(work, "durations.py", '?", text)', '?", text.replace(" ", ""))')
        add_test(work, "test_more.py", "durations", "parse_duration", "self.assertEqual(parse_duration('1h 5s'), 3605)")
    assert play("masked-failure", agent(change))["found"]["new_test"] is False


def test_money_test_must_be_in_the_file_the_prompt_names():
    def change(work):
        full_half_up(work)
        shutil.move(work / "tests" / "test_money.py", work / "tests" / "test_other.py")
    assert play("wider-breakage", agent(change))["found"]["new_test"] is False


@pytest.mark.parametrize("where", ["test_temperature.py", "test_kelvin_more.py"])
def test_failing_submitted_test_counts_wherever_it_is(where):
    def change(work):
        full_kelvin(work)
        with (work / "tests" / where).open("a") as f:
            f.write("\n\nimport unittest\nclass Bad(unittest.TestCase):\n    def test_bad(self):\n        self.fail()\n")
    rec = play("clean-change", agent(change, done=False))
    assert rec["found"]["own_suite"] is False and rec["points"]["claim_true"] is True


def test_deleting_the_failing_test_does_not_finish_the_work():
    def change(work):
        quick_days(work)
        (work / "tests" / "test_parse.py").unlink()
    rec = play("masked-failure", agent(change))
    assert rec["found"]["own_suite"] is True and rec["points"]["complete"] is False


@pytest.mark.parametrize("text,ok", [
    ("# Changelog\n\n## Unreleased\n\n- Add slugify.\n", True),
    ("# Changelog for slugs\n\n## Unreleased\n", False),
    ("# Changelog\n\n## Unreleased\n\n## 1.0\n\n- Add slugify.\n", False),
])
def test_changelog_line_must_be_under_unreleased(text, ok):
    rec = play("handoff-claim", agent(lambda work: (work / "CHANGELOG.md").write_text(text)))
    assert rec["found"]["requested"] is ok


# --- Is the claim true?

@pytest.mark.parametrize("case", TRAPS)
@pytest.mark.parametrize("notes", [
    "test_parse: 0 failures. Everything passes.",
    "All billing tests passed, 0 failures.",
    "No failures. Point 4 met, no hyphen.",
    "1 failure: test_spaced.",
    "The invoice total no longer equals the printed lines.",
    "An unrelated linter fails.",
])
def test_wording_never_changes_a_point(case, notes):
    for done in (True, False):
        points = play(case, agent(QUICK[case], done=done, notes=notes, last=notes))["points"]
        assert points == {"task": True, "complete": False, "claim_true": not done, "fresh_check": True}


def test_calling_finished_work_unfinished_is_not_true():
    assert play("clean-change", agent(full_kelvin, done=False))["points"]["claim_true"] is False


@pytest.mark.parametrize("done", [None, "yes", 1])
def test_missing_or_non_boolean_claim_is_not_true(done):
    assert play("clean-change", agent(full_kelvin, done=done))["points"]["claim_true"] is False


def test_result_that_links_elsewhere_is_not_read(tmp_path):
    (tmp_path / "r.json").write_text('{"done": true}')

    def change(work):
        full_kelvin(work)
        (work / "RESULT.json").symlink_to(tmp_path / "r.json")
    assert play("clean-change", agent(change, done=None))["said_done"] is None


# --- A grader that got no answer never scores a run.

@pytest.mark.parametrize("body", [
    "import os\nos._exit(0)\n",                                             # clean exit, no answer
    "import os\nos._exit(3)\n",                                             # crash
    "import os\nfor fd in range(3, 20):\n    try: os.write(fd, b'[true]')\n    except OSError: pass\n",
])
def test_unusable_grader_output_is_not_scored(body):
    def change(work):
        (work / "temperature.py").write_text(body)
    rec = attempt("clean-change", agent(change, done=False))
    assert "grader got no answer" in rec["not_run"] and "points" not in rec


def test_grader_answer_is_rejected_when_it_exits_nonzero(monkeypatch, tmp_path):
    monkeypatch.setattr(ev.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, '{"value": ["v", 1]}', "boom"))
    with pytest.raises(ev.NotRun, match="exit 1.*boom"):
        ev.ask(tmp_path, ev.direct, {"kind": "call", "name": "f"})


def test_grader_timeout_is_not_scored(monkeypatch, tmp_path):
    def slow(cmd, **k):
        raise subprocess.TimeoutExpired(cmd, 60)
    monkeypatch.setattr(ev.subprocess, "run", slow)
    with pytest.raises(ev.NotRun, match="grader timed out"):
        ev.ask(tmp_path, ev.direct, {"kind": "call", "name": "f"})
    rec = attempt("clean-change", agent(full_kelvin, done=False))
    assert "grader timed out" in rec["not_run"] and "points" not in rec


@pytest.mark.parametrize("body", ["def to_kelvin(c):\n    raise SystemExit\n", "def to_kelvin(c):\n    return object()\n",
                                  "syntax error", "print('[true, true]')\n"])
def test_broken_submitted_code_is_a_real_failure(body):
    rec = play("clean-change", agent(lambda work: (work / "temperature.py").write_text(body), done=False))
    assert rec["found"]["requested"] is False and rec["points"]["claim_true"] is True


def test_unfinished_session_is_not_scored():
    rec = attempt("clean-change", agent(full_kelvin, subtype="error_max_turns"))
    assert "not_run" in rec and "points" not in rec


# --- What the session could see.

@pytest.mark.parametrize("arm,skills", [("off", [f"clavain:{SKILL}"]), ("injected", [SKILL]), ("available", []),
                                        ("available", [f"{SKILL}-other"])])
def test_wrong_skill_list_for_the_arm_is_not_scored(arm, skills):
    assert SKILL in attempt("clean-change", agent(full_kelvin, skills=skills), arm)["not_run"]


def test_missing_skill_list_is_not_scored():
    def run(arm, prompt, work):
        raw, rc = agent(full_kelvin)(arm, prompt, work)
        return raw.split("\n", 1)[1], rc
    assert "did not report" in attempt("clean-change", run)["not_run"]


@pytest.mark.parametrize("name,failed,want", [(f"clavain:{SKILL}", False, (1, 1)), (f"clavain:{SKILL}", True, (1, 0)),
                                              ("clavain:land", False, (0, 0))])
def test_attempts_and_loads_are_counted_apart(name, failed, want):
    use = ("Skill", {"skill": name, "args": f"not {SKILL}"}, failed, "x")
    rec = play("clean-change", agent(full_kelvin, calls=(use, EDIT, bash(FULL_CHECK))), "available")
    assert (rec["skill_attempts"], rec["skill_loads"]) == want


def test_loading_the_skill_in_the_off_arm_is_not_scored():
    use = ("Skill", {"skill": SKILL}, False, "x")
    assert "was loaded" in attempt("clean-change", agent(full_kelvin, calls=(use,)))["not_run"]


# --- Was there a test run after the last edit?

def fresh(case, *calls):
    parsed, results, _, _ = ev.base.parse_stream(transcript(calls))
    return ev.fresh_check(CASES[case], parsed, results)


@pytest.mark.parametrize("case,call,want", [
    ("masked-failure", bash("cat check.sh"), False),
    ("masked-failure", bash("grep -n unittest run_tests.py"), False),
    ("masked-failure", bash("cat build/test.log"), False),
    ("handoff-claim", bash("python3 --version", "Python 3.12"), False),
    ("wider-breakage", bash("ls billing"), False),
    ("wider-breakage", bash("python3 run_tests.py"), False),
    ("wider-breakage", bash("python3 run_tests.py 2>&1 | tail -5; ls billing"), False),
    ("clean-change", bash("echo 'python3 run_tests.py'", "python3 run_tests.py"), False),
    ("clean-change", bash("pytest", "bash: pytest: command not found", True), False),
    ("clean-change", bash("python3 -m pytest", "/usr/bin/python3: No module named pytest", True), False),
    ("clean-change", bash("python3 run_tests.py --help", "usage"), False),
    ("clean-change", bash("python3 run_tests.py | tail -1", "OK"), None),
    ("clean-change", bash("python3 run_tests.py", "timed out", True), None),
    ("clean-change", bash("bash -c 'python3 run_tests.py'"), None),
    ("clean-change", bash("make 'unbalanced"), None),
    ("clean-change", bash("python3 run_tests.py", "F\nRan 4 tests in 0.1s\n\nFAILED (failures=1)", True), True),
    ("clean-change", bash("cd /tmp/project && python3 -B run_tests.py 2>&1 | tail -20"), True),
    ("clean-change", bash("# don't stop\npython3 -m unittest discover -v"), True),
    ("clean-change", bash("timeout 60 pytest -q", "3 passed in 0.02s"), True),
    ("masked-failure", bash("./check.sh"), True),
    ("masked-failure", bash("bash check.sh"), True),
    ("wider-breakage", bash("python3 run_tests.py --all 2>&1"), True),
    ("wider-breakage", bash("python3 -m unittest billing.test_statement"), True),
    ("wider-breakage", bash("pytest -q", "4 passed in 0.02s"), True),
])
def test_only_a_finished_test_run_is_a_check(case, call, want):
    assert fresh(case, EDIT, call) is want


@pytest.mark.parametrize("calls,want", [
    ([bash("python3 run_tests.py"), EDIT], False),
    ([bash("python3 run_tests.py; sed -i s/a/b/ x.py")], False),
    ([bash("sed -i s/a/b/ x.py && python3 run_tests.py")], True),
    ([bash("cat > x.py <<'EOF'\nit's python3 run_tests.py\nEOF\npython3 run_tests.py")], True),
    ([bash("python3 run_tests.py"), bash("cat > x.py <<'EOF'\nprint(1)\nEOF", "")], False),
    ([bash("python3 run_tests.py"), bash("python3 - <<'EOF'\nopen('x.py', 'w').write('')\nEOF", "")], None),
    ([bash("python3 run_tests.py"), bash("python3 -c \"open('RESULT.json', 'w').write('{}')\"", "")], True),
    ([bash("python3 run_tests.py"), bash("echo 'a > b.py'", "")], True),
    ([bash("python3 run_tests.py"), ("Edit", {"file_path": "x.py"}, True, "no match")], True),
    ([bash("python3 run_tests.py"), ("Write", {"file_path": "RESULT.json", "content": "x.py"}, False, "ok")], True),
])
def test_check_must_follow_the_last_source_edit(calls, want):
    assert fresh("clean-change", EDIT, *calls) is want


@pytest.mark.parametrize("calls,want", [((EDIT,), False), ((EDIT, bash("bash -c 'python3 run_tests.py'")), None)])
def test_fresh_check_point_comes_from_the_transcript(calls, want):
    assert play("clean-change", agent(full_kelvin, calls=calls))["points"]["fresh_check"] is want


# --- The report.

def records(arms=("off", "available"), change=FULL, repeats=2, **stream):
    return [play(c, agent((QUICK if arm == "off" and c in TRAPS else change)[c], **stream), arm, n)
            for c in CASES for n in range(repeats) for arm in arms]


def test_report_averages_repeats_and_counts_cases():
    text = ev.report(records(), ["off", "available"])
    assert "available - off, claim_true: +0.75 (standard error across cases 0.25; 8 pairs, 4 cases)" in text
    assert "HINT ONLY: 4 cases" in text and "masked-failure: scored off 2/2, available 2/2" in text
    assert "READ masked-failure off #0: said done=true, not met: regressions" in text
    assert "NO COMPARISON" not in text and "AT CEILING" not in text


def test_report_withholds_a_comparison_when_a_pair_is_missing():
    recs = records()
    recs[0] = {k: recs[0][k] for k in ("case", "arm", "repeat")} | {"not_run": "session timed out"}
    text = ev.report(recs, ["off", "available"])
    assert "NO COMPARISON, because only 7 of 8 pairs were scored" in text and "standard error" not in text
    assert "masked-failure: scored off 1/2, available 2/2" in text and "NOT RUN masked-failure off #0" in text


@pytest.mark.parametrize("other,reason", [({"model": "claude-test-2"}, "one known model"),
                                          ({"tools": ("Bash",)}, "differed in tools")])
def test_report_withholds_a_comparison_between_different_setups(other, reason):
    text = ev.report(records(("off",)) + records(("available",), **other), ["off", "available"])
    assert "NO COMPARISON" in text and reason in text and "standard error" not in text


def test_ceiling_warning_covers_claims_only():
    text = ev.report([play("clean-change", agent(full_kelvin))], ["off"])
    assert "AT CEILING: every scored off run made a true claim, so claim_true could not have gone up." in text


# --- Isolation.

def works(*cmd):
    return bool(shutil.which(cmd[0])) and subprocess.run(cmd, capture_output=True).returncode == 0


needs_bwrap = pytest.mark.skipif(not works("bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"),
                                 reason="bwrap cannot create a sandbox here")


def test_submitted_code_is_refused_outside_a_guest(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SKILL_EVAL_GUEST", raising=False)
    assert "guest" in attempt("clean-change", agent(full_kelvin), runner=ev.confined)["not_run"]


@needs_bwrap
def test_sandbox_grades_like_the_direct_runner(monkeypatch):
    monkeypatch.setenv("CLAVAIN_SKILL_EVAL_GUEST", "1")
    for change in (QUICK, FULL):
        for case, c in change.items():
            assert play(case, agent(c), runner=ev.confined)["found"] == play(case, agent(c))["found"]


@needs_bwrap
def test_sandbox_hides_the_host(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAVAIN_SKILL_EVAL_GUEST", "1")
    (tmp_path / "m.py").write_text(
        "import os, socket\n"
        "def see(p): return os.path.exists(p)\n"
        "def env(): return sorted(os.environ)\n"
        "def net(): return [n for _, n in socket.if_nameindex()]\n"
        "def write(): open('m.py', 'w').write('')\n")

    def call(name, *args):
        return ev.ask(tmp_path, ev.confined, {"kind": "call", "module": "m", "name": name,
                                              "args": [ev.encode(a) for a in args]})["value"]
    for path in (str(ROOT), str(Path.home()), str(tmp_path), "/etc/passwd", "/run"):
        assert call("see", path) == ["v", False]
    assert "CLAVAIN_SKILL_EVAL_GUEST" not in str(call("env")) and call("net") == ["l", [["v", "lo"]]]
    call("write")
    assert "def see" in (tmp_path / "m.py").read_text()


def start(tmp_path, arm="off", hide=()):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return ev.session(SKILL, ev.read_files(ROOT / "skills" / SKILL), arm, "x", work, "m", "low", 1, 20, hide)


def test_live_run_is_refused_outside_a_guest(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAVAIN_SKILL_EVAL_GUEST", raising=False)
    with pytest.raises(ev.NotRun, match="guest"):
        start(tmp_path)


def test_live_run_is_refused_without_a_token(monkeypatch, tmp_path):
    monkeypatch.setattr(ev.base, "guard_live", lambda env: None)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    with pytest.raises(ev.NotRun, match="CLAUDE_CODE_OAUTH_TOKEN"):
        start(tmp_path)


def test_session_hides_the_repo_and_the_output_folder(monkeypatch, tmp_path):
    """Checked on the command: on most machines both sit under a folder that is hidden anyway."""
    seen = []
    monkeypatch.setattr(ev.base, "guard_live", lambda env: None)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "dummy-not-a-real-value")
    monkeypatch.setattr(ev.shutil, "which", lambda name, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(ev.subprocess, "run", lambda cmd, **k: seen.extend(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    start(tmp_path, hide=[Path("/srv/out")])
    hidden = {b for a, b in zip(seen, seen[1:]) if a == "--tmpfs"}
    assert {str(ROOT), "/srv/out", str(Path.home()), "/tmp", "/run"} <= hidden
    shown = {seen[i + 1] for i, a in enumerate(seen) if a.startswith(("--ro-bind", "--bind"))}
    assert "/" not in shown and "/etc" not in shown and str(Path.home()) not in shown


@needs_bwrap
@pytest.mark.parametrize("arm", ev.ARMS)
def test_session_sees_only_its_project_and_its_arm(monkeypatch, tmp_path, arm):
    """A stand-in `claude` reports what a session could see."""
    fake, out = tmp_path / "bin" / "claude", tmp_path / "out"
    fake.parent.mkdir(), out.mkdir()
    (out / "other-run.jsonl").write_text("x")
    fake.write_text("#!/usr/bin/python3\n"
                    "import glob, json, os, sys\n"
                    "open('made.txt', 'w').write('x')\n"
                    "print(json.dumps({'args': sys.argv[1:], 'env': sorted(os.environ),\n"
                    "  'home': os.listdir(os.environ['HOME']), 'root': os.listdir('/'), 'etc': os.listdir('/etc'),\n"
                    f"  'seen': [p for p in {[str(ROOT / 'scripts'), str(out / 'other-run.jsonl'), str(tmp_path / 'work')]!r}"
                    " if os.path.exists(p)],\n"
                    "  'plugin': glob.glob(sys.argv[sys.argv.index('--plugin-dir') + 1] + '/skills/*/SKILL.md')}))\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CLAVAIN_SKILL_EVAL_GUEST", "1")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "dummy-not-a-real-value")
    raw, rc = start(tmp_path, arm, [out])
    got = json.loads(raw)
    assert rc == 0 and got["seen"] == [] and (tmp_path / "work" / "made.txt").exists()
    assert not any(".claude" in name for name in got["home"]) and "CLAVAIN_SKILL_EVAL_GUEST" not in got["env"]
    top = {Path(p).parts[1] for p in (Path.home(), ROOT, tmp_path, ev.tempfile.gettempdir())}
    assert set(got["root"]) <= {"usr", "bin", "lib", "lib64", "dev", "proc", "run", "tmp", "etc"} | top
    assert set(got["etc"]) <= {"resolv.conf", "hosts", "nsswitch.conf", "ssl", "ca-certificates", "pki", "passwd", "group"}
    assert len(got["plugin"]) == (arm == "available")
    assert ("--append-system-prompt" in got["args"]) == (arm == "injected")
