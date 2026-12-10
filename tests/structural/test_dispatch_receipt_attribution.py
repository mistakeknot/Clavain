import json
from pathlib import Path
import subprocess
import sys

from jsonschema import Draft202012Validator
import pytest


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "schemas/dispatch-receipt-attribution.v1.schema.json").read_text())
LEGACY = ROOT / "tests/fixtures/dispatch-receipt-main-held-false.jsonl"


@pytest.mark.parametrize("fields", [
    {"project": "Widget Suite", "repository": "Example/Widget", "pr_number": 7},
    {"project": None, "repository": None, "pr_number": None},
])
def test_schema_and_existing_reader_accept_legacy_and_attributed_receipts(tmp_path, fields):
    validator = Draft202012Validator(SCHEMA)
    legacy = json.loads(LEGACY.read_text())
    current = legacy | fields
    validator.validate(legacy)
    validator.validate(current)
    attributed = tmp_path / "attributed.jsonl"
    attributed.write_text(json.dumps(current) + "\n")
    report = [sys.executable, str(ROOT / "scripts/receipt-token-report.py"), "--json", "--days", "10000"]
    assert subprocess.check_output([*report, "--file", str(LEGACY)]) == subprocess.check_output(
        [*report, "--file", str(attributed)]
    )


@pytest.mark.parametrize("fields", [
    {"project": "Widget"},
    {"project": "Widget", "repository": "https://github.com/Example/Widget", "pr_number": None},
    {"project": "Widget", "repository": None, "pr_number": 7},
    {"project": "Widget", "repository": "Example/Widget", "pr_number": "7"},
    {"project": "Widget", "repository": "Example/Widget", "pr_number": 0},
])
def test_schema_rejects_partial_or_invalid_attribution(fields):
    assert not Draft202012Validator(SCHEMA).is_valid(fields)


def test_failure_metadata_does_not_change_token_reporting(tmp_path):
    failed = json.loads(LEGACY.read_text()) | {"outcome": "failed", "exit_code": 7}
    classified = failed | {"failure_class": "unknown", "reason": "No recognized failure signal"}
    report = [sys.executable, str(ROOT / "scripts/receipt-token-report.py"), "--json", "--days", "10000"]
    ledger = tmp_path / "failed.jsonl"
    ledger.write_text(json.dumps(failed) + "\n")
    before = subprocess.check_output([*report, "--file", str(ledger)])
    ledger.write_text(json.dumps(classified) + "\n")
    Draft202012Validator(SCHEMA).validate(classified)
    assert subprocess.check_output([*report, "--file", str(ledger)]) == before
