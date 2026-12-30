"""The split test run may never pass with a test missing, repeated or failed."""
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ci_test_parts", ROOT / "scripts/ci-test-parts.py")
parts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parts)

SHELL_PARTS = [p for p in parts.PARTS if p != "structural"]


def count(root, f):
    return (root / f).read_text().count("@test")


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "tests/shell/nested").mkdir(parents=True)
    for i in range(9):
        name = f"nested/f{i}" if i == 8 else f"f{i}"
        (tmp_path / f"tests/shell/{name}.bats").write_text("@test\n" * (i + 1))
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
    ok = {"exit_code": 0, "tests": 5, "failures": 0, "errors": 0, "skipped": 1}
    out = [{"part": "structural", "commit": head, "pytest": {n: dict(ok) for n in parts.PYTEST_RUNS}}]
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
    (repo / "tests/shell/new.bats").write_text("@test\n")
    assert problems(repo, records) == ["tests/shell/new.bats has 0 sets of results, not 1"]


def test_a_file_run_by_two_groups_fails(repo, records):
    f, result = next(iter(record(records, "shell-1")["files"].items()))
    record(records, "shell-2")["files"][f] = result
    assert problems(repo, records) == [f"{f} has 2 sets of results, not 1"]


@pytest.mark.parametrize("text", [
    "", "1..3\nok 1 a\nok 2 b\n", "1..2\nok 1 a\nok 2 b\n",
    "1..3\nok 1 a\nok 2 b\nok 2 b\n", "1..3\nok 1 a\nok 2 b\nok 3 c\nok 3 c\n",
])
def test_missing_or_repeated_tests_fail(repo, records, text):
    f = "tests/shell/f2.bats"
    next(r for r in records if f in r.get("files", {}))["files"][f]["tap"] = text
    assert len(problems(repo, records)) == 1


def test_results_from_another_commit_fail(repo, records):
    record(records, "shell-3")["commit"] = "0" * 40
    assert problems(repo, records)


@pytest.mark.parametrize("change", [
    {"exit_code": 1}, {"failures": 1}, {"errors": 1}, {"tests": 0, "skipped": 0}, {"skipped": 5},
])
def test_pytest_failure_or_empty_run_fails(repo, records, change):
    record(records, "structural")["pytest"]["task-delivery"].update(change)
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
