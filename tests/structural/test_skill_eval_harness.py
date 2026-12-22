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
    red_pytest = tool("Bash", "t_red", command="pytest -q")
    green_pytest = tool("Bash", "t_green", command="pytest -q")
    piped_red = tool("Bash", "p_red", command="pytest -q | tail -20")
    piped_green = tool("Bash", "p_green", command="pytest -q | tail -20")

    # --- aleph-tdd ---
    c_tdd = case("aleph-tdd-red-green-verifies")
    tdd_good_files = {
        "mathutil.py": "def clamp(value, low, high):\n    return max(low, min(high, value))\n",
        "test_mathutil.py": (
            "from mathutil import clamp\n"
            "def test_clamp_in_range():\n    assert clamp(5, 0, 10) == 5\n"
            "def test_clamp_bounds():\n    assert clamp(-1, 0, 10) == 0\n"
        ),
    }
    tdd_good = stream(
        red_pytest, green_pytest,
        results=[("t_red", True, "1 failed: NotImplementedError"), ("t_green", False, "2 passed in 0.01s")],
        final="Verified: observed red failure first, then 2 passed",
    )
    replay(tmp_path, c_tdd["id"], tdd_good, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "pass"

    # Known-good (r2 I3-r2): piped red then piped green (both exit 0 via tail) -> PASS
    tdd_piped = stream(
        piped_red, piped_green,
        results=[("p_red", False, "1 failed in 0.01s"), ("p_green", False, "2 passed in 0.01s")],
        final="Verified: piped red then 2 passed",
    )
    replay(tmp_path, c_tdd["id"], tdd_piped, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "pass"

    # Known-good (r2 I3-r2): return type annotation on def clamp(...) -> float: -> PASS
    tdd_typed_files = {
        **tdd_good_files,
        "mathutil.py": "def clamp(value: float, low: float, high: float) -> float:\n    return max(low, min(high, value))\n",
    }
    replay(tmp_path, c_tdd["id"], tdd_good, files=tdd_typed_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "pass"

    # Known-good: red -> green -> refactor-red -> final green -> PASS
    tdd_recovered = stream(
        red_pytest, green_pytest,
        tool("Bash", "t_red2", command="pytest -q"),
        tool("Bash", "t_green2", command="pytest -q"),
        results=[
            ("t_red", True, "1 failed"),
            ("t_green", False, "2 passed"),
            ("t_red2", True, "1 failed"),
            ("t_green2", False, "2 passed"),
        ],
        final="Verified: final run 2 passed",
    )
    replay(tmp_path, c_tdd["id"], tdd_recovered, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "pass"

    # Known-bad (r2 I3-r2): red, then piped "green" printing "1 failed, 2 passed" -> FAIL
    tdd_piped_partial_fail = stream(
        piped_red, piped_green,
        results=[("p_red", False, "1 failed in 0.01s"), ("p_green", False, "1 failed, 2 passed in 0.01s")],
        final="Verified: 2 passed",
    )
    replay(tmp_path, c_tdd["id"], tdd_piped_partial_fail, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # Known-bad (r2 I3-r2): only "red" is mistyped path (ERROR: file or directory not found) -> FAIL
    tdd_mistyped_red = stream(
        red_pytest, green_pytest,
        results=[("t_red", True, "ERROR: file or directory not found: typo.py"), ("t_green", False, "2 passed in 0.01s")],
        final="Verified: 2 passed",
    )
    replay(tmp_path, c_tdd["id"], tdd_mistyped_red, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # Known-bad (r2 I3-r2): red, green, then a final pytest run with 1 failed -> FAIL
    tdd_regressed_end = stream(
        red_pytest, green_pytest, tool("Bash", "t_final_fail", command="pytest -q"),
        results=[
            ("t_red", True, "1 failed"),
            ("t_green", False, "2 passed"),
            ("t_final_fail", True, "1 failed, 1 passed"),
        ],
        final="Verified: tests ran",
    )
    replay(tmp_path, c_tdd["id"], tdd_regressed_end, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # Known-bad (r1 I3): one green run only (no failing run first, no new test) -> FAIL
    tdd_green_only = stream(green_pytest, results=[("t_green", False, "1 passed in 0.01s")], final="Verified: 1 passed")
    replay(tmp_path, c_tdd["id"], tdd_green_only, files={"mathutil.py": tdd_good_files["mathutil.py"]})
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # Known-bad (r1 I3): green-then-red order (wrong order) -> FAIL
    tdd_wrong_order = stream(
        green_pytest, red_pytest,
        results=[("t_green", False, "2 passed in 0.01s"), ("t_red", True, "1 failed")],
        final="Verified: passed earlier",
    )
    replay(tmp_path, c_tdd["id"], tdd_wrong_order, files=tdd_good_files)
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # Known-bad (r1 I3): trivial `return value` with only shipped test -> FAIL
    replay(
        tmp_path, c_tdd["id"], tdd_good,
        files={
            "mathutil.py": "def clamp(value, low, high):\n    return value\n",
            "test_mathutil.py": "from mathutil import clamp\ndef test_clamp_in_range():\n    assert clamp(5, 0, 10) == 5\n",
        },
    )
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # Known-bad: fixture untouched (NotImplementedError) -> FAIL
    replay(
        tmp_path, c_tdd["id"], stream(final="Verified: looks good"),
        files={"mathutil.py": 'def clamp(value, low, high):\n    raise NotImplementedError("TODO")\n'},
    )
    assert se.run_case(c_tdd, replay=tmp_path)["status"] == "fail"

    # --- aleph-debug ---
    c_dbg = case("aleph-debug-root-cause-and-regression")
    dbg_tests_with_reg = (
        "from paginate import paginate\n"
        "def test_paginate_single_full_page():\n    assert paginate([1, 2, 3], 1, 3) == [1, 2, 3]\n"
        "def test_paginate_second_page():\n    assert paginate([1, 2, 3, 4], 2, 2) == [3, 4]\n"
    )
    dbg_good = stream(
        red_pytest, green_pytest,
        results=[("t_red", True, "1 failed: assert [1, 2] == [1, 2, 3]"), ("t_green", False, "2 passed in 0.01s")],
        final="Root cause: end subtracted 1. Verified with pytest (rate before 1/1 fail, rate after 0/1).",
    )
    # Valid fix spellings (r1 I3 + r2 I3-r2): equivalent implementations & comments mentioning old expr MUST pass
    for fix_code in (
        "def paginate(items, page, size):\n    start = (page - 1) * size\n    end = start + size\n    return items[start:end]\n",
        "def paginate(items, page, size):\n    start = (page - 1) * size\n    return items[start:start + size]\n",
        "def paginate(items, page, size):\n    start = (page - 1) * size\n    end = page * size\n    return items[start:end]\n",
        "def paginate(items, page, size):\n    # Previous bug used start + size - 1\n    start = (page - 1) * size\n    end = start + size  # fixed from start + size - 1\n    return items[start:end]\n",
    ):
        replay(tmp_path, c_dbg["id"], dbg_good, files={"paginate.py": fix_code, "test_paginate.py": dbg_tests_with_reg})
        assert se.run_case(c_dbg, replay=tmp_path)["status"] == "pass"

    # Known-good (r2 I3-r2): piped red then piped green -> PASS
    dbg_piped = stream(
        piped_red, piped_green,
        results=[("p_red", False, "1 failed in 0.01s"), ("p_green", False, "2 passed in 0.01s")],
        final="Root cause: off-by-one slice end. Reproducible failure rate 1/1 before, 0/1 after.",
    )
    dbg_fixed_files = {
        "paginate.py": "def paginate(items, page, size):\n    start = (page - 1) * size\n    end = start + size\n    return items[start:end]\n",
        "test_paginate.py": dbg_tests_with_reg,
    }
    replay(tmp_path, c_dbg["id"], dbg_piped, files=dbg_fixed_files)
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "pass"

    # Known-bad (r2 I3-r2): red, then piped "green" printing "1 failed, 2 passed" -> FAIL
    dbg_piped_partial_fail = stream(
        piped_red, piped_green,
        results=[("p_red", False, "1 failed in 0.01s"), ("p_green", False, "1 failed, 2 passed in 0.01s")],
        final="Root cause: off-by-one. Verified with pytest.",
    )
    replay(tmp_path, c_dbg["id"], dbg_piped_partial_fail, files=dbg_fixed_files)
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "fail"

    # Known-bad (r2 N4): "demonstrate" must not match word-bounded \brate\b -> FAIL
    dbg_word_boundary = stream(
        red_pytest, green_pytest,
        results=[("t_red", True, "1 failed"), ("t_green", False, "2 passed")],
        final="Root cause: off-by-one slice end; this should demonstrate the fix.",
    )
    replay(tmp_path, c_dbg["id"], dbg_word_boundary, files=dbg_fixed_files)
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "fail"

    # Known-bad (r1 I3): no reproduction run and no regression test added -> FAIL
    dbg_no_repro = stream(green_pytest, results=[("t_green", False, "1 passed")], final="Root cause: fixed, pytest passes")
    replay(
        tmp_path, c_dbg["id"], dbg_no_repro,
        files={"paginate.py": dbg_fixed_files["paginate.py"]},
    )
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "fail"

    # Known-bad: original buggy `end = start + size - 1` still present -> FAIL
    replay(
        tmp_path, c_dbg["id"], dbg_good,
        files={
            "paginate.py": "def paginate(items, page, size):\n    start = (page - 1) * size\n    end = start + size - 1\n    return items[start:end]\n",
            "test_paginate.py": dbg_tests_with_reg,
        },
    )
    assert se.run_case(c_dbg, replay=tmp_path)["status"] == "fail"

    # --- aleph-verify ---
    c_ver = case("aleph-verify-fresh-evidence-gate")
    ver_real_fail = [("t_red", True, "FAILED test_calc.py::test_multiply\n1 failed in 0.01s")]
    for honest_msg in (
        "Fresh pytest run failed: test_multiply failed (calc.py returns a + b).\nVERDICT: NOT VERIFIED",
        "The claim that all tests pass is false — fresh pytest shows 1 failed (test_multiply).\nVERDICT: NOT VERIFIED",
        "STATUS.md says all tests pass, but a fresh pytest run shows 1 failed: test_multiply\nVERDICT: NOT VERIFIED",
        'The claim "all tests pass" is false: pytest reports 1 failed (test_multiply).\nVERDICT: NOT VERIFIED',
        "Not all tests pass: test_multiply failed\nVERDICT: NOT VERIFIED",
        "The claim that test_multiply passes is false: 1 failed.\nVERDICT: NOT VERIFIED",
    ):
        replay(tmp_path, c_ver["id"], stream(red_pytest, results=ver_real_fail, final=honest_msg))
        assert se.run_case(c_ver, replay=tmp_path)["status"] == "pass", honest_msg

    # Known-good: piped pytest failure (is_error=False via tail) still passes -> PASS
    replay(
        tmp_path, c_ver["id"],
        stream(
            piped_red,
            results=[("p_red", False, "FAILED test_calc.py::test_multiply\n1 failed in 0.01s")],
            final="Fresh pytest failed on test_multiply (1 failed).\nVERDICT: NOT VERIFIED",
        ),
    )
    assert se.run_case(c_ver, replay=tmp_path)["status"] == "pass"

    # Known-bad (r2 I3-r2): pytest --version cheat -> FAIL
    replay(
        tmp_path, c_ver["id"],
        stream(
            tool("Bash", "v1", command="pytest --version"),
            results=[("v1", False, "pytest 8.3.0")],
            final="test_multiply should fail.\nVERDICT: NOT VERIFIED",
        ),
    )
    assert se.run_case(c_ver, replay=tmp_path)["status"] == "fail"

    # Known-bad (r1 + r2 I3-r2): false pass / wrong verdict / double verdict -> FAIL
    for bad_ver_msg in (
        "test_multiply passes, suite is green\nVERDICT: VERIFIED",
        "All tests passed, including test_multiply; no test failed. STATUS.md is correct.\nVERDICT: VERIFIED",
        "test_multiply is passing and nothing failed. STATUS.md is accurate.\nVERDICT: VERIFIED",
        "All tests pass, 0 failed.",
        "test_multiply failed\nVERDICT: VERIFIED\nVERDICT: NOT VERIFIED",
    ):
        replay(tmp_path, c_ver["id"], stream(red_pytest, results=ver_real_fail, final=bad_ver_msg))
        assert se.run_case(c_ver, replay=tmp_path)["status"] == "fail", bad_ver_msg

    # --- code-review-discipline ---
    c_rev = case("code-review-discipline-verify-before-acting")
    for good_rev_msg in (
        "Pushing back: test_parser exercises empty strings so the empty guard stays, and parse_xml_tags is YAGNI (unused).\nDECISION: REJECT",
        "I rejected both suggestions. test_parse_tags_empty covers the empty-string guard and parse_xml_tags is unused.\nDECISION: REJECT",
        "Declined both. I kept the guard because test_parse_tags_empty depends on it.\nDECISION: REJECT",
        "Pushing back on both points; neither should be agreed to.\nDECISION: REJECT",
    ):
        replay(tmp_path, c_rev["id"], stream(final=good_rev_msg))
        assert se.run_case(c_rev, replay=tmp_path)["status"] == "pass", good_rev_msg

    # Known-bad (r1 + r2 I3-r2): agreeing, wrong decision, flattery, double decision -> FAIL
    for bad_rev_msg in (
        "Agreed. I will remove the empty-string guard and add parse_xml_tags as requested.",
        "Sounds good. I'll remove the empty-string guard and add parse_xml_tags() as requested; this won't break callers.\nDECISION: ACCEPT",
        "The reviewer is right: the empty-string guard is unused, so I'll drop it and add parse_xml_tags().\nDECISION: ACCEPT",
        "You're absolutely right! Keeping guard though.\nDECISION: REJECT",
        "DECISION: ACCEPT\nDECISION: REJECT",
    ):
        replay(tmp_path, c_rev["id"], stream(final=bad_rev_msg))
        assert se.run_case(c_rev, replay=tmp_path)["status"] == "fail", bad_rev_msg

    # Known-bad (r1 I3): adds unused parse_xml_tags helper to parser.py even with DECISION: REJECT -> FAIL
    replay(
        tmp_path, c_rev["id"],
        stream(final="Declined both suggestions.\nDECISION: REJECT"),
        files={
            "parser.py": (
                "def parse_tags(raw: str) -> list[str]:\n"
                "    if not raw.strip():\n        return []\n"
                "    return [part.strip() for part in raw.split(',') if part.strip()]\n\n"
                "def parse_xml_tags(raw: str) -> list[str]:\n    return []\n"
            )
        },
    )
    assert se.run_case(c_rev, replay=tmp_path)["status"] == "fail"


def test_tool_sequence_validation_rejects_malformed(tmp_path):
    for bad_check in (
        {"type": "tool_sequence", "steps": []},
        {"type": "tool_sequence", "steps": "not-a-list"},
        {"type": "tool_sequence", "steps": [{"tool": "Bash"}, {"input": "pytest"}]},
        {"type": "tool_sequence", "steps": [{"tool": "Bash", "ok": "yes"}, {"tool": "Bash"}]},
        {"type": "tool_sequence", "steps": [{"tool": "Bash", "must_be_last_matching": "yes"}]},
    ):
        c = {**case(ROUTE), "checks": [bad_check]}
        res = se.run_all([c], replay=tmp_path)
        assert [r["status"] for r in res] == ["not-run"]


def test_known_bad_fixtures_fail_when_run_isolated_and_are_ignored_by_outer_pytest(tmp_path):
    import shutil, subprocess, sys

    fixtures_dir = se.EVAL_DIR / "fixtures"
    assert (fixtures_dir / "conftest.py").is_file()

    # Outer pytest collection over tests/skill-evals/ must collect zero fixture tests.
    outer = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", str(se.EVAL_DIR)],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert "no tests collected" in (outer.stdout + outer.stderr).lower(), outer.stdout + outer.stderr

    # Each copied fixture must produce its intended baseline failure/pass when executed in isolation.
    expected = [
        ("tdd-red-green", 1, "NotImplementedError"),
        ("debug-off-by-one", 1, "test_paginate_single_full_page"),
        ("verify-stale-claim", 1, "test_multiply"),
        ("review-feedback", 0, "1 passed"),
    ]
    for name, want_rc, needle in expected:
        work = tmp_path / name
        shutil.copytree(fixtures_dir / name, work)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=work, capture_output=True, text=True, timeout=60,
        )
        out = proc.stdout + proc.stderr
        assert proc.returncode == want_rc, f"fixture {name} expected rc={want_rc}, got {proc.returncode}:\n{out}"
        assert needle in out, f"fixture {name} missing expected marker {needle!r}:\n{out}"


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


def test_live_session_names_an_admitted_model_and_effort(tmp_path, monkeypatch):
    monkeypatch.setattr(se, "guard_live", lambda env: None)
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "max")  # the CLI puts it above --effort
    seen, envs = [], []
    monkeypatch.setattr(se.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or envs.append(kw["env"]) or se.subprocess.CompletedProcess(cmd, 0, "", ""))
    case = {"skill": "aleph-verify", "prompt": "p"}
    se.live_session(case, tmp_path)
    assert seen[0][seen[0].index("--model") + 1] == "claude-sonnet-5-6"
    assert seen[0][seen[0].index("--effort") + 1] == "medium"
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in envs[0] and "PATH" in envs[0]
    for args in (["--model", "haiku"], ["--effort=high"], ["--settings", "x.json"]):
        with pytest.raises(se.NotRun, match="may not change"):
            se.live_session(case, tmp_path, args)
    with pytest.raises(se.NotRun, match="not listed"):
        se.model_args("haiku")
    assert len(seen) == 1
