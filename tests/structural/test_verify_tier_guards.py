"""Fail when a file is neither a named guard nor labelled as something else.

Only a listed guard needs a human merge, so a guard nobody listed would lose
that protection silently. Searching for guards by keyword misses some, so every
file beside the guards needs an entry: in _GUARDS in
scripts/clavain_verify_tier.py, or in config/not-guards.json under the reason it
is not a guard. These tests cannot tell whether a reason is true. The
independent reviewer checks that.
"""

import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import clavain_verify_tier as verify  # noqa: E402

LABELS = json.loads((ROOT / "config/not-guards.json").read_text())
LABELLED = [name for names in LABELS.values() for name in names]
TESTS = re.compile(r"(^|/)(tests?|testdata)/|(^|/)test[_-][^/]*$|[_-]test\.(go|py|sh)$")
# Python source, or Python inside a shell script. An indented import can run too.
IMPORT = re.compile(r"^\s*(?:import\s+([\w., ]+)|from\s+(\w+)[\w.]*\s+import\b)", re.MULTILINE)
INLINE = re.compile(r"python3?\s[^\n]*?-c\s+['\"]\s*import\s+([\w, ]+)")

# Guards that an earlier version of the list missed or excused.
ONCE_MISSED = """
cmd/clavain-cli/prepare_worker.go cmd/clavain-cli/review_usage.go
config/default-policy.yaml config/fleet-registry.yaml config/host-adapters.json
scripts/bb-seat.py scripts/claude_usage.py scripts/codex_pool.py scripts/flere-worker.py
scripts/lib-dispatch-audit.sh scripts/lib-fleet.sh scripts/lib-ship-class.sh
scripts/neon-authoring.py scripts/orchestrate.py scripts/pool-headroom.py
scripts/pool-headroom.sh scripts/quality-gates-gate.sh scripts/review-round.sh
scripts/route-only-recovery.py scripts/sync-agent-instructions.py
""".split()


def _files():
    """List files to check, including new ones not yet added to git."""
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
         "--", "scripts", "hooks", "config", "cmd"], cwd=ROOT)
    return [n for n in names.decode().split("\0")
            if n and not TESTS.search(n) and (ROOT / n).exists()]


FILES = _files()


def _human_owned(name):
    return verify._boundary(name, True)[1]


def _unlabelled():
    return sorted(n for n in FILES if not _human_owned(n) and n not in LABELLED)


def test_every_file_is_a_guard_or_labelled():
    assert not _unlabelled(), (
        "add each to _GUARDS in scripts/clavain_verify_tier.py, or to config/not-guards.json "
        "under the reason it is not a guard")


def test_labels_and_guards_are_real_and_do_not_overlap():
    assert not sorted((verify._GUARDS | set(LABELLED)) - set(FILES))
    assert not sorted(n for n in LABELLED if _human_owned(n))
    assert len(LABELLED) == len(set(LABELLED))
    assert all(reason.strip() for reason in LABELS)
    assert all(name == name.casefold() for name in verify._GUARDS)


@pytest.mark.parametrize("name", ONCE_MISSED)
def test_guards_missed_before_stay_listed(name):
    assert name in verify._GUARDS


@pytest.mark.parametrize("guard", sorted(verify._GUARDS))
def test_dropping_a_guard_from_the_list_is_noticed(guard, monkeypatch):
    monkeypatch.setattr(verify, "_GUARDS", verify._GUARDS - {guard})
    monkeypatch.setattr(verify, "_SHADOW_NAMES", verify._SHADOW_NAMES - {Path(guard).stem})
    assert guard in _unlabelled()


def test_guards_import_only_protected_modules():
    # Python searches a script's own directory first. Inline Python searches the
    # current directory, which may be the repository root.
    seen = set()
    for name in FILES:
        if not name.endswith((".py", ".sh")) or not _human_owned(name):
            continue
        text = (ROOT / name).read_text()
        folder = name.rsplit("/", 1)[0] + "/" if name.endswith(".py") else ""
        found = [a or b for a, b in IMPORT.findall(text)] + INLINE.findall(text)
        for group in found:
            for item in group.split(","):
                words = item.split()
                module = words[0].split(".")[0] if words else ""
                if module.isidentifier():
                    seen.add(module)
                    assert _human_owned(f"{folder}{module}.py"), (name, module)
    assert {"json", "yaml", "model_catalog"} <= seen
