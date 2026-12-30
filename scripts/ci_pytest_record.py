"""Pytest plugin for ci-test-parts.py: which tests were chosen, which finished.

Exit status 0 is not proof of a complete run: pytest.exit(..., returncode=0) and
os._exit(0) both stop early with it. This writes the IDs of all chosen tests and
one outcome for each test that got through its teardown. A run that dies
before the end writes nothing.
"""
import json
import os
from pathlib import Path

OUT = Path(os.environ.pop("CI_PYTEST_RECORD"))
# ci-test-parts.py set PYTHONPATH only so that pytest could find this file.
_before = os.environ.pop("CI_PYTEST_OLD_PYTHONPATH", None)
if _before is None:
    os.environ.pop("PYTHONPATH", None)
else:
    os.environ["PYTHONPATH"] = _before

chosen: list[str] = []
deselected: list[str] = []
skipped_files: list[str] = []
finished: list[list[str]] = []
_phases: dict[str, list[str]] = {}


def pytest_deselected(items):
    deselected.extend(item.nodeid for item in items)


def pytest_collectreport(report):
    if report.skipped:
        skipped_files.append(report.nodeid)


def pytest_collection_finish(session):
    chosen.extend(item.nodeid for item in session.items)


def pytest_runtest_logreport(report):
    phases = _phases.setdefault(report.nodeid, [])
    phases.append(report.outcome)
    if report.when == "teardown":
        outcome = next((o for o in ("failed", "skipped") if o in phases), "passed")
        finished.append([report.nodeid, outcome])
        del _phases[report.nodeid]


def pytest_sessionfinish():
    OUT.write_text(json.dumps({
        "chosen": chosen, "finished": finished,
        "deselected": deselected, "skipped_files": skipped_files,
    }))
