#!/usr/bin/env python3
"""Run the plugin tests in parts, one part per CI machine, and check the whole.

    ci-test-parts.py list                        show which part runs which file
    ci-test-parts.py run PART --out DIR          run one part, write DIR/PART.json
    ci-test-parts.py combine DIR --parts-result success

`structural` runs both pytest suites. `shell-1` to `shell-N` share out every
Bats file under tests/shell. Nobody lists files by hand: each machine works out
the same split from the same commit, so a new file lands in a group by itself.
tests/fixtures/shell-file-seconds.json only balances the groups. A file missing
from it still runs, and a stale entry changes nothing but the balance.

`combine` is the check that merges rely on. It does not trust the split. It
fails unless every part reported once, from this commit, and passed, and every
Bats file in this checkout has results for each of its tests exactly once. Then
it hands the whole suite's TAP to suite-report.py, as one unsplit run would.
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHELL_GROUPS = 4
PARTS = ["structural", *(f"shell-{n}" for n in range(1, SHELL_GROUPS + 1))]
SECONDS = "tests/fixtures/shell-file-seconds.json"
SKIP_BASELINE = "tests/fixtures/shell-skip-baselines.json"
UNLISTED_SECONDS = 15.0
PYTEST_RUNS = {
    "structural": ["structural/"],
    "task-delivery": ["test_task_delivery.py", "test_flere_worker.py"],
}


def load_suite_report():
    spec = importlib.util.spec_from_file_location(
        "suite_report", Path(__file__).resolve().parent / "suite-report.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def shell_files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in (root / "tests/shell").rglob("*.bats"))


def assign(files: list[str], seconds: dict) -> dict[str, list[str]]:
    """Longest file first, always to the group with the least work so far."""
    groups = {part: [] for part in PARTS if part != "structural"}
    load = dict.fromkeys(groups, 0.0)
    cost = {f: float(seconds.get(f, UNLISTED_SECONDS)) for f in files}
    for f in sorted(files, key=lambda f: (-cost[f], f)):
        part = min(groups, key=lambda g: (load[g], g))
        groups[part].append(f)
        load[part] += cost[f]
    return {part: sorted(members) for part, members in groups.items()}


def commit(root: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def run_shell(root: Path, files: list[str]) -> dict:
    results = {}
    for f in files:
        print(f"### {f}", flush=True)
        # A file, not a pipe: a process the test leaves behind cannot block us.
        with tempfile.TemporaryFile() as out:
            rc = subprocess.run(
                ["bats", f, "--tap"], cwd=root, stdout=out, stderr=subprocess.STDOUT
            ).returncode
            out.seek(0)
            tap = out.read().decode("utf-8", errors="replace")
        print(tap, end="" if tap.endswith("\n") else "\n", flush=True)
        if rc:
            print(f"### {f} exited {rc}", flush=True)
        results[f] = {"exit_code": rc, "tap": tap}
    return results


def run_pytest(root: Path) -> dict:
    results = {}
    for name, targets in PYTEST_RUNS.items():
        with tempfile.TemporaryDirectory() as tmp:
            xml = Path(tmp) / "report.xml"
            rc = subprocess.run(
                ["uv", "run", "pytest", *targets, "-v", "--tb=short", f"--junitxml={xml}"],
                cwd=root / "tests",
            ).returncode
            counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
            if xml.exists():
                for suite in ET.parse(xml).getroot().iter("testsuite"):
                    for key in counts:
                        counts[key] += int(suite.get(key, 0))
        results[name] = {"exit_code": rc, **counts}
    return results


def cmd_run(root: Path, part: str, out: Path) -> int:
    record = {"part": part, "commit": commit(root)}
    if part == "structural":
        results = record["pytest"] = run_pytest(root)
    else:
        seconds = json.loads((root / SECONDS).read_text())
        results = record["files"] = run_shell(root, assign(shell_files(root), seconds)[part])
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{part}.json").write_text(json.dumps(record))
    failed = [name for name, r in results.items() if r["exit_code"]]
    print(f"{part}: {len(results)} run, {len(failed)} failed {failed or ''}")
    return 1 if failed else 0


def bats_count(root: Path, f: str) -> int:
    return int(
        subprocess.run(
            ["bats", "--count", f], cwd=root, check=True, capture_output=True, text=True
        ).stdout
    )


def combine(root: Path, records: list[dict], parts_result: str, count=bats_count):
    """Return (problems, TAP of the whole suite, its exit status)."""
    report = load_suite_report()
    problems = []
    if parts_result != "success":
        problems.append(f"the test machines finished as {parts_result!r}, not 'success'")

    seen = collections.Counter(r.get("part") for r in records)
    for part in PARTS:
        if seen[part] != 1:
            problems.append(f"part {part} reported {seen[part]} times, not once")
    for part in seen.keys() - set(PARTS):
        problems.append(f"unknown part {part}")
    head = commit(root)
    for r in records:
        if r.get("commit") != head:
            problems.append(f"part {r.get('part')} tested {r.get('commit')}, not {head}")

    for r in records:
        if r.get("part") != "structural":
            continue
        for name in PYTEST_RUNS:
            run = r.get("pytest", {}).get(name)
            if not run or run["exit_code"] or run["failures"] or run["errors"]:
                problems.append(f"pytest {name} did not pass: {run}")
            elif run["tests"] <= run["skipped"]:
                problems.append(f"pytest {name} ran no tests: {run}")

    results = collections.defaultdict(list)
    for r in records:
        for f, result in r.get("files", {}).items():
            results[f].append(result)
    expected = shell_files(root)
    if not expected:
        problems.append("no Bats files found in this checkout")
    for f in sorted(results.keys() - set(expected)):
        problems.append(f"{f} has results but is not in this checkout")

    body, total, status = [], 0, 0
    for f in expected:
        if len(results[f]) != 1:
            problems.append(f"{f} has {len(results[f])} sets of results, not 1")
            continue
        result = results[f][0]
        status = status or result["exit_code"]
        if result["exit_code"]:
            problems.append(f"{f} exited {result['exit_code']}")
        parsed = report.parse_tap(result["tap"])
        want = count(root, f)
        if parsed.planned != want or sorted(parsed.numbers) != list(range(1, want + 1)):
            problems.append(
                f"{f} has {want} tests; planned {parsed.planned}, reported {len(parsed.numbers)}"
            )
        body.append(f"# {f}")
        for line in result["tap"].splitlines():
            stripped = line.strip()
            if report.TAP_PLAN.match(stripped):
                continue
            case = report.TAP_CASE.match(stripped)
            if case:
                line = f"{case[1]} {total + int(case[2])} {case[3]}"
            body.append(line)
        total += want
    return problems, "\n".join([f"1..{total}", *body]) + "\n", status


def cmd_combine(root: Path, directory: Path, parts_result: str) -> int:
    records = [json.loads(p.read_text()) for p in sorted(directory.rglob("*.json"))]
    problems, tap, status = combine(root, records, parts_result)
    print(tap)
    for r in records:
        for name, run in r.get("pytest", {}).items():
            print(f"pytest {name}: {run}")
    with tempfile.TemporaryDirectory() as tmp:
        tap_file = Path(tmp) / "shell.tap"
        tap_file.write_text(tap)
        rc = subprocess.run(
            [sys.executable, "scripts/suite-report.py", "--format", "tap",
             "--input", str(tap_file), "--exit-code", str(status),
             "--actions-skip-baseline", SKIP_BASELINE,
             "--output-json", str(Path(tmp) / "summary.json")],
            cwd=root,
        ).returncode
    if rc == 3:
        print("::warning::Shell coverage changed against run 34150176247; see the delta above.")
    elif rc:
        problems.append(f"suite-report.py exited {rc}")
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print(f"all {len(PARTS)} parts passed and every test is accounted for once")
    return 1 if problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    p = sub.add_parser("run")
    p.add_argument("part", choices=PARTS)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("combine")
    p.add_argument("directory", type=Path)
    p.add_argument("--parts-result", required=True)
    args = parser.parse_args()
    if args.command == "run":
        return cmd_run(ROOT, args.part, args.out.resolve())
    if args.command == "combine":
        return cmd_combine(ROOT, args.directory.resolve(), args.parts_result)
    seconds = json.loads((ROOT / SECONDS).read_text())
    for part, files in assign(shell_files(ROOT), seconds).items():
        print(f"{part}: about {sum(seconds.get(f, UNLISTED_SECONDS) for f in files):.0f} s")
        print("".join(f"  {f}{'' if f in seconds else '  (no time recorded)'}\n" for f in files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
