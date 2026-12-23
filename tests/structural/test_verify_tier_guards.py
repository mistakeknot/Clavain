"""Fail when a review or model guard is missing from the tier check's named list.

Only a listed guard needs a human merge, so a guard nobody listed would lose
that protection silently. These tests look for guard candidates in the
repository. Each candidate must be listed, or recorded below with the reason it
is not a guard. This file needs a human merge too, so an agent cannot excuse a
guard on its own.
"""

import ast
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import clavain_verify_tier as verify  # noqa: E402

# Candidates that do not decide whether a review counts or which model may run.
NOT_GUARDS = {
    "config/quota/pick-v1.json": "ranks accounts for a model already allowed",
    "config/roster-families.yaml": "names agent families",
    "config/skaffen-adapter.json": "adapter settings",
    "hooks/context-reset-pre.sh": "records context use",
    "hooks/gauge-gate-executor-spawn.sh": "checks plan quality",
    "hooks/guard-plugin-cache.sh": "stops edits to a cached copy",
    "hooks/security-triage-hook.sh": "reports only",
    "scripts/_verification.py": "records routing evidence",
    "scripts/bb-seat.py": "supervises a seat dispatch.sh already chose",
    "scripts/claude-response.py": "prints the final response",
    "scripts/claude_usage.py": "counts tokens",
    "scripts/clavain_selector/learned_router_shadow.py": "observes only",
    "scripts/clavain_selector/quota_picker.py": "ranks accounts for a model already allowed",
    "scripts/codex_pool.py": "picks an account, not a model",
    "scripts/context-gateway.py": "adds context to prompts",
    "scripts/context-reset-verdict.sh": "records context use",
    "scripts/elench-route.py": "optional extra check; dispatch.sh applies its own rules too",
    "scripts/elench/baseline.py": "measures past routing",
    "scripts/elench/engine.py": "optional extra check; dispatch.sh applies its own rules too",
    "scripts/elench/launch.py": "optional extra check; dispatch.sh applies its own rules too",
    "scripts/flere-worker.py": "supervises one worker",
    "scripts/lib-bb.sh": "starts a seat dispatch.sh already chose",
    "scripts/lib-dispatch-audit.sh": "records launches; lib-review-receipt.sh judges reviews",
    "scripts/lib-fleet.sh": "reads the fleet inventory",
    "scripts/lib-ui-review-standards.sh": "adds interface standards to a prompt",
    "scripts/neon-authoring.py": "offers authoring work only",
    "scripts/orchestrate.py": "launches through dispatch.sh",
    "scripts/orchestration-timing.py": "measures timing",
    "scripts/pattern-f-verdict.sh": "records plan checks",
    "scripts/pool-headroom.sh": "reports account headroom",
    "scripts/pool_receipt.py": "records account use",
    "scripts/provider_usage.py": "counts tokens",
    "scripts/read-routing-calibration.py": "reads calibration; lib-routing.sh applies the limits",
    "scripts/receipt-token-report.py": "reports only",
    "scripts/receipt_append.py": "appends launch records",
    "scripts/review-receipt-reclassify.py": "adds notes beside old receipts",
    "scripts/review-round.sh": "wraps the review round guards",
    "scripts/review-trial-report.py": "reports only",
    "scripts/review_exit_shadow.py": "observes only; no gate reads it",
    "scripts/roster/generate.py": "generates agent descriptions",
    "scripts/skill-eval-paired.py": "scores skills",
    "scripts/sync-agent-instructions.py": "copies config/agent-instructions.md",
    "scripts/task-delivery.py": "measures delivery",
    "scripts/token-leak-scan.py": "looks for leaked credentials",
    "scripts/workflow-doctor.py": "reports only",
}

# Words that code deciding on reviewers, producers or allowed models has to use.
VOCABULARY = re.compile(
    r"producer[-_]identity|review_exclusions|forbidden_models|REVIEW_ROLES"
    r"|(?:cross-lab|frontier|plan)-review(?!ed|er)", re.IGNORECASE)
FILE_NAMES = re.compile(r"review|model|verdict|provider|receipt")
SHARED_NAMES = {"README.md", "__init__.py"}


def _sources():
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "scripts", "hooks", "config"], cwd=ROOT)
    found = {}
    for name in names.decode().split("\0"):
        path = ROOT / name
        if not name or "tests" in name.split("/") or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", "replace")
        found[name] = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return found


SOURCES = _sources()


def _listed(name):
    return verify._boundary(name, True)[1]


@lru_cache(maxsize=None)
def _imports(name):
    found = set()
    for node in ast.walk(ast.parse(SOURCES[name])):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
    return found


@lru_cache(maxsize=None)
def _file_names_used(name):
    """File names a source mentions, plus the file each import would load."""
    used = set(re.findall(r"[\w.-]+", SOURCES[name]))
    if name.endswith(".py"):
        used |= {module.split(".")[0] + ".py" for module in _imports(name)}
    return used - SHARED_NAMES


def _candidates():
    found = {name for name, text in SOURCES.items()
             if name.endswith((".py", ".sh")) and (
        VOCABULARY.search(text) or FILE_NAMES.search(name.rsplit("/", 1)[1]))}
    # Prose under config/ is instructions that agents are given.
    found.update(n for n in SOURCES if n.startswith("config/") and n.endswith(".md"))
    for group in json.loads(SOURCES["hooks/hooks.json"])["hooks"]["PreToolUse"]:
        for hook in group["hooks"]:
            found.update(re.findall(r"hooks/[\w./-]+", hook["command"]))
    # Whatever a guard runs, sources, reads or imports can change its answer.
    for guard in SOURCES:
        if (guard.endswith((".py", ".sh")) and _listed(guard)
                and guard != "scripts/clavain_verify_tier.py"):
            used = _file_names_used(guard)
            found.update(n for n in SOURCES if n != guard and n.rsplit("/", 1)[1] in used)
    return found


def test_every_candidate_is_listed_or_explained():
    missing = sorted(n for n in _candidates() if not _listed(n) and n not in NOT_GUARDS)
    assert not missing, (
        "list these in _GUARDS in scripts/clavain_verify_tier.py, or say in NOT_GUARDS "
        f"why each is not a guard: {missing}")


def test_lists_name_real_files_and_do_not_overlap():
    names = verify._GUARDS | set(NOT_GUARDS)
    assert not sorted(n for n in names if n not in SOURCES)
    assert not sorted(n for n in NOT_GUARDS if _listed(n))
    assert all(name == name.casefold() for name in verify._GUARDS)


@pytest.mark.parametrize("guard", sorted(verify._GUARDS))
def test_dropping_a_guard_from_the_list_is_noticed(guard, monkeypatch):
    monkeypatch.setattr(verify, "_GUARDS", verify._GUARDS - {guard})
    monkeypatch.setattr(verify, "_SHADOW_NAMES",
                        verify._SHADOW_NAMES - {Path(guard).stem})
    assert not _listed(guard)
    assert guard in _candidates()


def test_python_guards_import_only_protected_modules():
    # Guards run with their own directory first on the import path.
    for name in SOURCES:
        if name.endswith(".py") and _listed(name):
            for module in _imports(name):
                top = module.split(".")[0]
                assert _listed(f"{name.rsplit('/', 1)[0]}/{top}.py"), (name, module)
