"""The split run may never pass with a Bats test missing, repeated or failed, or a failed pytest run."""
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ci_test_parts", ROOT / "scripts/ci-test-parts.py")
parts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parts)

# What the workflow ran before the split, kept apart from the script on purpose.
BEFORE_THE_SPLIT = [
    "cd tests && uv run pytest structural/ -v --tb=short",
    "cd tests && uv run pytest test_task_delivery.py test_flere_worker.py -v --tb=short",
]
SHELL_PARTS = [p for p in parts.PARTS if p != "structural"]


def count(root, f):
    return (root / f).read_text().count("@test")


def source(n):
    return "".join(f'@test "case {i}" {{\n  true\n}}\n' for i in range(1, n + 1))


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "tests/shell/nested").mkdir(parents=True)
    for i in range(9):
        name = f"nested/f{i}" if i == 8 else f"f{i}"
        (tmp_path / f"tests/shell/{name}.bats").write_text(source(i + 1))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], cwd=tmp_path, check=True)
    return tmp_path


def tap(n):
    return f"1..{n}\n" + "".join(f"ok {i} case {i}\n" for i in range(1, n + 1))


@pytest.fixture
def records(repo):
    """What five healthy machines report."""
    head = parts.commit(repo)
    out = [{"part": "structural", "commit": head, "pytest": {n: {"exit_code": 0} for n in parts.PYTEST_RUNS}}]
    for part, files in parts.assign(parts.shell_files(repo), {}).items():
        out.append({"part": part, "commit": head,
                    "files": {f: {"exit_code": 0, "tap": tap(count(repo, f))} for f in files}})
    return out


def problems(repo, records, result="success"):
    return parts.combine(repo, records, result, count)[0]


def record(records, part):
    return next(r for r in records if r["part"] == part)


def test_healthy_parts_combine_into_one_numbered_suite(repo, records):
    found, text, status = parts.combine(repo, records, "success", count)
    assert (found, status) == ([], 0)
    parsed = parts.load_suite_report().parse_tap(text)
    assert parsed.planned == 45
    assert parsed.numbers == list(range(1, 46))


@pytest.mark.parametrize("part", SHELL_PARTS)
def test_one_failing_test_in_any_group_fails(repo, records, part):
    result = next(iter(record(records, part)["files"].values()))
    result["tap"] = result["tap"].replace("ok 1 ", "not ok 1 ")
    result["exit_code"] = 1
    found, text, status = parts.combine(repo, records, "success", count)
    assert found and status == 1
    assert parts.load_suite_report().parse_tap(text).failed == 1


@pytest.mark.parametrize("part", parts.PARTS)
def test_a_part_left_out_or_sent_twice_fails(repo, records, part):
    one = record(records, part)
    assert problems(repo, [r for r in records if r is not one])
    assert problems(repo, [*records, one])


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_any_result_but_success_fails(repo, records, result):
    assert problems(repo, records, result)


def test_a_file_no_part_ran_fails(repo, records):
    (repo / "tests/shell/new.bats").write_text(source(1))
    assert problems(repo, records) == ["tests/shell/new.bats has 0 sets of results, not 1"]


def test_a_file_run_by_two_groups_fails(repo, records):
    f, result = next(iter(record(records, "shell-1")["files"].items()))
    record(records, "shell-2")["files"][f] = result
    assert problems(repo, records) == [f"{f} has 2 sets of results, not 1"]


@pytest.mark.parametrize("text", [
    "", "1..3\nok 1 case 1\nok 2 case 2\n", "1..2\nok 1 case 1\nok 2 case 2\n",
    "1..3\nok 1 case 1\nok 2 case 2\nok 2 case 2\n",
    "1..3\nok 1 case 1\nok 2 case 2\nok 3 case 3\nok 3 case 3\n",
])
def test_missing_or_repeated_tests_fail(repo, records, text):
    f = "tests/shell/f2.bats"
    next(r for r in records if f in r.get("files", {}))["files"][f]["tap"] = text
    assert len(problems(repo, records)) == 1


def test_results_from_another_commit_fail(repo, records):
    record(records, "shell-3")["commit"] = "0" * 40
    assert problems(repo, records)


@pytest.mark.parametrize("text", [
    "1..3\nok 1 case 1\nok 2 case 1\nok 3 case 3\n",  # one result stands in for another
    "1..3\nok 1 case 1\nok 2 case 22\nok 3 case 3\n",
    "1..3\nok 1 case 1\nok 2 other # skip why\nok 3 case 3\n",
])
def test_a_result_under_another_name_fails(repo, records, text):
    f = "tests/shell/f2.bats"
    shell_only = [r for r in records if r["part"] != "structural"]
    before = problems(repo, shell_only)
    next(r for r in records if f in r.get("files", {}))["files"][f]["tap"] = text
    assert len(problems(repo, shell_only)) == len(before) + 1


def test_bats_names_are_read_as_bats_reads_them(tmp_path):
    (tmp_path / "a.bats").write_text(
        "@test \"plain\" {\n@test 'single' {\n  @test \"say \\\"hi\\\" { x\" { true; }\n"
        "as_function() { # @test\n# @test \"comment\" {\n@test \"plain\" {\n"
    )
    assert parts.bats_names(tmp_path, "a.bats") == [
        "plain", "single", 'say "hi" { x', "as_function", "plain"]


def test_every_bats_test_here_has_a_readable_name():
    for f in parts.shell_files(ROOT):
        names = parts.bats_names(ROOT, f)
        assert names and not [n for n in names if not n], f


def test_files_under_linked_directories_are_found(repo):
    (repo / "elsewhere").mkdir()
    (repo / "elsewhere/x.bats").write_text(source(1))
    (repo / "tests/shell/linked").symlink_to("../../elsewhere")
    assert "tests/shell/linked/x.bats" in parts.shell_files(repo)


def test_shell_parts_install_the_test_python_before_any_bats_test(repo, tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in ("uv", "bats"):
        (tools / tool).write_text(f'#!/bin/sh\necho "{tool} $1 $(basename "$PWD")" >> "{tmp_path}/calls"\n')
        (tools / tool).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    (repo / "tests/fixtures").mkdir()
    (repo / parts.SECONDS).write_text("{}")
    assert parts.cmd_run(repo, "shell-1", tmp_path / "out") == 0
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls[0] == "uv sync tests"
    assert len(calls) > 1 and all(c.startswith("bats ") for c in calls[1:])


FAKE_UV = """#!/bin/sh
name=$(basename "$3")
{ pwd; echo "$PWD $*"; env | sort; } > "$CALLS/$name"
[ "$name" != "$FAIL" ]
"""


@pytest.mark.parametrize("fail", ["", "structural/", "test_task_delivery.py"])
def test_both_pytest_commands_run_as_before_the_split(repo, tmp_path, monkeypatch, fail):
    """Same words, directory and environment. The second runs even if the first fails."""
    calls = tmp_path / "calls"
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/uv").write_text(FAKE_UV)
    (tmp_path / "tools/uv").chmod(0o755)
    fail = fail.strip("/")
    for name, value in {"PATH": f"{tmp_path}/tools:{os.environ['PATH']}", "CALLS": str(calls), "FAIL": fail,
                        "PYTHONPATH": "/a:/b c", "PYTEST_ADDOPTS": "-k 'x or y'"}.items():
        monkeypatch.setenv(name, value)
    outputs = []
    for run in ("before", "now"):
        calls.mkdir()
        if run == "before":
            for command in BEFORE_THE_SPLIT:
                subprocess.run(["bash", "-c", command], cwd=repo)
        else:
            assert parts.cmd_run(repo, "structural", tmp_path / "out") == (1 if fail else 0)
        outputs.append({f.name: f.read_text() for f in calls.iterdir()})
        calls.rename(tmp_path / run)
    assert outputs[0] == outputs[1]
    assert sorted(outputs[1]) == ["structural", "test_task_delivery.py"]
    for line in ("PYTHONPATH=/a:/b c", "PYTEST_ADDOPTS=-k 'x or y'"):
        assert line in outputs[1]["structural"].splitlines()
    written = json.loads((tmp_path / "out/structural.json").read_text())["pytest"]
    assert written == {"structural": {"exit_code": int(fail == "structural")},
                       "task-delivery": {"exit_code": int(fail == "test_task_delivery.py")}}


@pytest.mark.parametrize("name", parts.PYTEST_RUNS)
@pytest.mark.parametrize("bad", [
    {"exit_code": 1}, {"exit_code": 5}, {"exit_code": -9}, {"exit_code": None}, {"exit_code": False},
    {"exit_code": "0"}, {"exit_code": 0.0}, {"exit_code": 0, "more": 1}, {}, None, 0, [], "exit_code",
], ids=repr)
def test_a_failed_or_malformed_pytest_run_fails(repo, records, name, bad):
    record(records, "structural")["pytest"][name] = bad
    assert len(problems(repo, records)) == 1


@pytest.mark.parametrize("name", parts.PYTEST_RUNS)
def test_a_missing_pytest_run_fails(repo, records, name):
    del record(records, "structural")["pytest"][name]
    assert problems(repo, records) == [f"pytest {name} did not report"]


@pytest.mark.parametrize("bad", [None, [], "structural", 0], ids=repr)
def test_malformed_pytest_results_fail(repo, records, bad):
    record(records, "structural")["pytest"] = bad
    assert len(problems(repo, records)) == 1


def test_extra_or_misplaced_pytest_results_fail(repo, records):
    record(records, "structural")["pytest"]["another"] = {"exit_code": 0}
    record(records, "shell-1")["pytest"] = {}
    assert problems(repo, records) == [
        "unknown pytest run another", "part shell-1 reported pytest results"]


@pytest.mark.parametrize("bad", [1, None, False, "0"], ids=repr)
def test_a_bats_file_that_did_not_exit_0_fails(repo, records, bad):
    record(records, "shell-1")["files"]["tests/shell/f0.bats"]["exit_code"] = bad
    assert problems(repo, records)


def test_every_file_lands_in_exactly_one_group_and_new_files_need_no_listing():
    seconds = json.loads((ROOT / parts.SECONDS).read_text())
    files = [*parts.shell_files(ROOT), "tests/shell/brand_new.bats"]
    assert sorted(sum(parts.assign(files, seconds).values(), [])) == sorted(files)
    assert parts.assign(files, seconds) == parts.assign(files[::-1], seconds)


def test_workflow_runs_every_part_and_the_check_cannot_be_skipped():
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert jobs["parts"]["strategy"]["matrix"] == {"part": parts.PARTS}
    assert jobs["parts"]["strategy"]["fail-fast"] is False
    assert "continue-on-error" not in json.dumps([jobs["parts"], jobs["structural-and-shell"]])
    check = jobs["structural-and-shell"]
    assert (check["needs"], check["if"]) == ("parts", "always()")
    final = check["steps"][-1]
    assert re.search(r'ci-test-parts\.py combine .*--parts-result "\$PARTS_RESULT"$', final["run"])
    assert final["env"] == {"PARTS_RESULT": "${{ needs.parts.result }}"}
