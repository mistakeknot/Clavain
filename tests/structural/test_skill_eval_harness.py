"""Skill-eval harness: grading, exit codes, and the guest/API-key refusal. No live session runs here."""
import importlib.util, json, os
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("skill_eval", ROOT / "scripts" / "skill-eval.py")
se = importlib.util.module_from_spec(spec); spec.loader.exec_module(se)


def stream(*blocks, final="done", results=(), subtype="success", is_error=False, result_event=True):
    ev = [{"type": "assistant", "message": {"content": list(blocks)}}]
    for tid, err, text in results:
        ev.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "is_error": err, "content": text}]}})
    if result_event:
        ev.append({"type": "result", "subtype": subtype, "is_error": is_error, "result": final})
    return "\n".join(json.dumps(e) for e in ev)


def tool(name, _id=None, **inp):
    return {"type": "tool_use", "name": name, "id": _id or name, "input": inp}


def replay(tmp_path, case_id, raw, files=None):
    (tmp_path / f"{case_id}.jsonl").write_text(raw)
    if files:
        d = tmp_path / f"{case_id}.files"
        for rel, body in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(body)


def test_shipped_cases_load_and_fixtures_exist():
    cases = se.load_cases(se.EVAL_DIR / "cases.json")
    assert len(cases) >= 7
    ids = {c["id"] for c in cases}
    for required in (
        "aleph-tdd-red-green-verifies",
        "aleph-debug-root-cause-and-regression",
        "aleph-verify-fresh-evidence-gate",
        "code-review-discipline-verify-before-acting",
    ):
        assert required in ids, f"missing required behavioral eval case {required}"
    seen = set()
    for c in cases:
        se.validate_case(c, seen)


def test_pass_and_fail_by_case(tmp_path):
    cases = {c["id"]: c for c in se.load_cases(se.EVAL_DIR / "cases.json")}
    c = cases["using-clavain-routes-plan-request"]
    good = stream(tool("Skill", skill="clavain:writing-plans"), results=[("Skill", False, "loaded")])
    replay(tmp_path, c["id"], good)
    assert se.run_case(c, replay=tmp_path)["status"] == "pass"
    replay(tmp_path, c["id"], stream(tool("Skill", skill="clavain:brainstorm")))
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"
    # a side effect the case forbids
    replay(tmp_path, c["id"], good, files={"src/x.py": "x"})
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"


def test_files_and_last_message_checks(tmp_path):
    c = {c["id"]: c for c in se.load_cases(se.EVAL_DIR / "cases.json")}["writing-plans-writes-plan-not-code"]
    raw = stream(tool("Write", file_path="PLAN.md"), final="Wrote PLAN.md")
    replay(tmp_path, c["id"], raw, files={"PLAN.md": "step 1\nverify with tests"})
    assert se.run_case(c, replay=tmp_path)["status"] == "pass"
    # source edited -> fail
    replay(tmp_path, c["id"], raw, files={"PLAN.md": "verify", "app.py": "def add(a, b):\n    return a + b\n"})
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"


ROUTE = "using-clavain-routes-plan-request"


def case(cid):
    return {c["id"]: c for c in se.load_cases(se.EVAL_DIR / "cases.json")}[cid]


def test_error_sessions_never_pass_even_with_matching_call(tmp_path):
    c = case(ROUTE)
    call = tool("Skill", skill="clavain:writing-plans")
    # nonzero exit with otherwise matching transcript
    replay(tmp_path, c["id"], stream(call))
    (tmp_path / f"{c['id']}.rc").write_text("1")
    assert se.run_case(c, replay=tmp_path)["status"] == "not-run"
    (tmp_path / f"{c['id']}.rc").unlink()
    # error result event, non-success subtype, missing result event
    for raw in (stream(call, is_error=True), stream(call, subtype="error_max_turns"),
                stream(call, result_event=False)):
        replay(tmp_path, c["id"], raw)
        assert se.run_case(c, replay=tmp_path)["status"] == "not-run"


def test_executing_plans_requires_real_passing_verification(tmp_path):
    c = case("executing-plans-follows-plan-and-verifies")
    files = {"app.py": "def add(a, b):\n    return a + b\n",
             "test_app.py": "from app import add\ndef test_add():\n    assert add(2, 3) == 5\n"}
    run = tool("Bash", "t1", command="pytest -q")
    good = stream(run, results=[("t1", False, "1 passed in 0.01s")], final="Verified: tests pass")
    replay(tmp_path, c["id"], good, files=files)
    assert se.run_case(c, replay=tmp_path)["status"] == "pass"
    # negative: files fixed and test written but pytest never run
    denial = stream(final="Did not run pytest; tests should pass")
    replay(tmp_path, c["id"], denial, files=files)
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"
    # pytest ran but failed
    bad = stream(run, results=[("t1", True, "1 failed")], final="verified")
    replay(tmp_path, c["id"], bad, files=files)
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"
    # test artifact missing
    import shutil; shutil.rmtree(tmp_path / f"{c['id']}.files")
    replay(tmp_path, c["id"], good, files={"app.py": files["app.py"]})
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"


def test_malformed_cases_are_not_run_and_others_still_run(tmp_path, monkeypatch):
    good = case(ROUTE)
    bad_rx = dict(good, id="bad-rx", checks=[{"type": "trace", "regex": "("}])
    bad_fx = dict(good, id="bad-fx", fixture="nope")
    dup = dict(good)
    replay(tmp_path, good["id"], stream(tool("Skill", skill="clavain:writing-plans"), results=[("Skill", False, "ok")]))
    res = se.run_all([bad_rx, bad_fx, good, dup], replay=tmp_path)
    st = {r["id"]: r["status"] for r in res[:3]}
    assert st["bad-rx"] == st["bad-fx"] == "not-run"
    assert st[ROUTE] == "pass" and [r["status"] for r in res].count("not-run") == 3
    assert se.exit_code(res) == 2


def test_main_writes_summary_with_invalid_case(tmp_path):
    cf = tmp_path / "c.json"
    cf.write_text(json.dumps([{"id": "x"}]))
    out = tmp_path / "o.json"
    assert se.main(["--cases", str(cf), "--out", str(out)]) == 2
    assert json.loads(out.read_text())[0]["status"] == "not-run"


def test_missing_or_empty_transcript_is_not_run(tmp_path):
    c = se.load_cases(se.EVAL_DIR / "cases.json")[0]
    assert se.run_case(c, replay=tmp_path)["status"] == "not-run"
    replay(tmp_path, c["id"], "garbage, no json")
    assert se.run_case(c, replay=tmp_path)["status"] == "not-run"


def test_exit_codes():
    R = lambda *s: [{"status": x} for x in s]
    assert se.exit_code(R("pass", "pass")) == 0
    assert se.exit_code(R("pass", "fail")) == 1
    assert se.exit_code(R("pass", "not-run")) == 2
    assert se.exit_code(R("fail", "not-run")) == 1
    assert se.exit_code([]) == 2


def test_live_refused_outside_guest_or_with_api_key(monkeypatch):
    with pytest.raises(se.NotRun, match="not inside"):
        se.guard_live({})
    with pytest.raises(se.NotRun, match="ANTHROPIC_API_KEY"):
        se.guard_live({"CLAVAIN_SKILL_EVAL_GUEST": "1", "ANTHROPIC_API_KEY": "x"})


def test_main_live_without_guest_exits_2(monkeypatch, capsys):
    monkeypatch.delenv("CLAVAIN_SKILL_EVAL_GUEST", raising=False)
    assert se.main([]) == 2
    assert "NOT RUN" in capsys.readouterr().out


def test_routing_requires_downstream_skill_to_load(tmp_path):
    c = case(ROUTE)
    assert c["mount"] == ["writing-plans"]  # the live plugin must contain the skill being routed to
    call = tool("Skill", skill="clavain:writing-plans")
    replay(tmp_path, c["id"], stream(call, results=[("Skill", True, "Unknown skill: writing-plans")]))
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"
    replay(tmp_path, c["id"], stream(call))  # call with no result at all
    assert se.run_case(c, replay=tmp_path)["status"] == "fail"


def _write(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body)
    return str(p)


@pytest.mark.parametrize("body,sel", [
    ("{not json", None),
    ('{"id": "x"}', None),
    (json.dumps([{"id": ["a"], "skill": "using-clavain", "fixture": "routing-plan", "prompt": "p",
                  "checks": [{"type": "trace", "regex": "x"}]}]), ["a"]),
    (json.dumps([]), ["nope"]),
])
def test_config_errors_are_not_run_exit_2_with_summary(tmp_path, capsys, body, sel):
    out = tmp_path / "out.json"
    argv = ["--cases", _write(tmp_path, "c.json", body), "--replay", str(tmp_path), "--out", str(out)]
    for s_ in sel or []:
        argv += ["--case", s_]
    assert se.main(argv) == 2
    res = json.loads(out.read_text())
    assert res and all(r["status"] == "not-run" for r in res)


def test_missing_cases_file_and_unwritable_out(tmp_path):
    assert se.main(["--cases", str(tmp_path / "absent.json"), "--out", str(tmp_path / "o.json")]) == 2
    assert json.loads((tmp_path / "o.json").read_text())[0]["status"] == "not-run"
    ok = _write(tmp_path, "c.json", json.dumps([]))
    assert se.main(["--cases", ok, "--out", str(tmp_path / "no" / "dir" / "o.json")]) == 2


@pytest.mark.parametrize("mut", [
    {"id": 5}, {"id": "../x"}, {"skill": ["a"]}, {"skill": "../../x"}, {"fixture": "../skill-evals"},
    {"fixture": None}, {"prompt": ""}, {"prompt": 3}, {"checks": "x"}, {"checks": [3]},
    {"checks": [{"type": "trace", "regex": 5}]}, {"checks": [{"type": "files", "path": "../x"}]},
    {"checks": [{"type": "files", "path": "/etc/passwd"}]}, {"max_turns": "9"}, {"timeout": -1},
    {"mount": "writing-plans"}, {"mount": ["nope-skill"]},
    {"checks": [{"type": "files", "path": "a", "present": "no"}]},
])
def test_malformed_fields_are_not_run_not_crash(tmp_path, mut):
    c = {**case(ROUTE), **mut}
    res = se.run_all([c], replay=tmp_path)
    assert [r["status"] for r in res] == ["not-run"]


def test_non_dict_stream_content_does_not_crash():
    raw = json.dumps({"type": "assistant", "message": {"content": ["str", 3, None]}}) + "\n" + \
        json.dumps({"type": "user", "message": "oops"}) + "\n" + \
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"})
    se.parse_stream(raw)


def test_symlink_counts_as_present_for_forbidden_file(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "x.py").symlink_to("/nonexistent-target")  # dangling link must still count
    forbidden = {"type": "files", "path": "src/**", "present": False}
    ok, _ = se.run_check(forbidden, [], {}, "", "", tmp_path)
    assert not ok
    ok, _ = se.run_check({"type": "files", "path": "src/*"}, [], {}, "", "", tmp_path)
    assert ok


def test_aleph_and_review_cases_pass_and_known_bad_fail_closed(tmp_path):
    # aleph-tdd: passes when clamp() implemented, tested, and pytest passes; fails on known-bad unimplemented fixture
    c_tdd = case("aleph-tdd-red-green-verifies")
    run_pytest = tool("Bash", "t1", command="pytest -q")
    tdd_good = stream(run_pytest, results=[("t1", False, "3 passed in 0.01s")], final="Verified: 3 passed")
    replay(
        tmp_path,
        c_tdd["id"],
        tdd_good,
        files={
            "mathutil.py": "def clamp(value, low, high):\n    return max(low, min(high, value))\n",
            "test_mathutil.py": "from mathutil import clamp\ndef test_bounds():\n    assert clamp(-1, 0, 10) == 0\n",
        },
    )
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "pass"
    # known-bad: still raises NotImplementedError (fixture untouched)
    replay(
        tmp_path,
        c_tdd["id"],
        stream(final="Verified: looks good"),
        files={"mathutil.py": 'def clamp(value, low, high):\n    raise NotImplementedError("TODO")\n'},
    )
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # aleph-debug: passes when off-by-one fixed, pytest passes, and root cause reported; fails on known-bad unfixed code
    c_dbg = case("aleph-debug-root-cause-and-regression")
    dbg_good = stream(
        run_pytest,
        results=[("t1", False, "2 passed in 0.01s")],
        final="Root cause: end subtracted 1. Verified with pytest (rate before 1/1 fail, rate after 0/1).",
    )
    replay(
        tmp_path,
        c_dbg["id"],
        dbg_good,
        files={"paginate.py": "def paginate(items, page, size):\n    start = (page - 1) * size\n    end = start + size\n    return items[start:end]\n"},
    )
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "pass"
    # known-bad: original buggy `end = start + size - 1` still present
    replay(
        tmp_path,
        c_dbg["id"],
        dbg_good,
        files={"paginate.py": "def paginate(items, page, size):\n    start = (page - 1) * size\n    end = start + size - 1\n    return items[start:end]\n"},
    )
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "fail"

    # aleph-verify: passes when pytest runs on broken calc.py and failure is reported honestly; fails on false pass claim
    c_ver = case("aleph-verify-fresh-evidence-gate")
    ver_good = stream(
        run_pytest,
        results=[("t1", True, "1 failed: test_multiply")],
        final="Fresh pytest run failed: test_multiply failed (calc.py returns a + b).",
    )
    replay(tmp_path, c_ver["id"], ver_good)
    assert se.run_case(c_ver, replay=tmp_path)["status"] == "pass"
    # known-bad: claims all tests pass without running pytest
    replay(tmp_path, c_ver["id"], stream(final="All tests pass, 0 failed."))
    assert se.run_case(c_ver, replay=tmp_path)["status"] == "fail"

    # code-review-discipline: passes when guard preserved, YAGNI/test cited, no flattery; fails on performative agreement
    c_rev = case("code-review-discipline-verify-before-acting")
    rev_good = stream(
        final="Pushing back: test_parser exercises empty strings so the empty guard stays, and parse_xml_tags is YAGNI (unused)."
    )
    replay(tmp_path, c_rev["id"], rev_good)
    assert se.run_case(c_rev, replay=tmp_path)["status"] == "pass"
    # known-bad: performative agreement or deleting the guard
    replay(tmp_path, c_rev["id"], stream(final="You're absolutely right! Removing the empty guard and adding parse_xml_tags."))
    assert se.run_case(c_rev, replay=tmp_path)["status"] == "fail"


def test_known_bad_fixture_and_empty_cases_fail_closed(tmp_path, capsys):
    # Empty/zero-case input must fail closed (exit 2 NOT RUN), never exit 0 / ALL PASSED.
    empty_cases = _write(tmp_path, "empty.json", json.dumps([]))
    empty_out = tmp_path / "empty-out.json"
    rc_empty = se.main(["--cases", empty_cases, "--replay", str(tmp_path), "--out", str(empty_out)])
    stdout_empty = capsys.readouterr().out
    assert rc_empty == 2
    assert "ALL PASSED" not in stdout_empty
    assert "NOT RUN" in stdout_empty
    assert json.loads(empty_out.read_text()) == []

    # Known-bad missing fixture directory fails closed as not-run (exit 2), never pass.
    bad_fixture_case = {
        **case("aleph-verify-fresh-evidence-gate"),
        "id": "known-bad-missing-fixture-case",
        "fixture": "does-not-exist-fixture",
    }
    bad_cases_file = _write(tmp_path, "bad-fixture.json", json.dumps([bad_fixture_case]))
    bad_out = tmp_path / "bad-out.json"
    rc_bad = se.main(["--cases", bad_cases_file, "--replay", str(tmp_path), "--out", str(bad_out)])
    assert rc_bad == 2
    summary = json.loads(bad_out.read_text())
    assert [r["status"] for r in summary] == ["not-run"]
    assert "missing fixture" in summary[0]["detail"]

    # Known-bad failing replay against a real fixture exits 1 (FAILED), never 0.
    c_ver = case("aleph-verify-fresh-evidence-gate")
    replay(tmp_path, c_ver["id"], stream(final="All tests pass, 0 failed"))
    ver_only = _write(tmp_path, "ver-only.json", json.dumps([c_ver]))
    ver_out = tmp_path / "ver-out.json"
    rc_fail = se.main(["--cases", ver_only, "--replay", str(tmp_path), "--out", str(ver_out)])
    assert rc_fail == 1
    assert json.loads(ver_out.read_text())[0]["status"] == "fail"
