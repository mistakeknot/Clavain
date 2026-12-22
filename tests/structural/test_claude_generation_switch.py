"""The Claude default is a policy choice: one slot edit moves it, and moves it back."""
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "config/routing.yaml"
ROLLBACK = {
    "anthropic_frontier": "claude-opus-5-5",
    "anthropic_fast": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
}
CLAUDE_ONLY = ["claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5"]
# Previous-release seats that stay until the policy text naming them changes.
PREVIOUS_SEATS = {"validation", "cross-lab-review", "plan-review"}


def rolled_back(tmp_path):
    text = POLICY.read_text()
    for slot, model in ROLLBACK.items():
        text, count = re.subn(rf"(?m)^    {slot}: claude-\S+$", f"    {slot}: {model}", text)
        assert count == 1, slot
    path = tmp_path / "routing.yaml"
    path.write_text(text)
    return path


def resolve_all(policy, tmp_path):
    roles = yaml.safe_load(POLICY.read_text())["dispatch"]["roles"]
    contexts = {}
    for level, reasons in (("routine", []), ("elevated", ["foundational-invariants"])):
        for lanes, models in (("all", None), ("claude-only", CLAUDE_ONLY)):
            context = {"reasons": reasons, "rationale": "generation switch"}
            if models:
                context["available_models"] = models
            contexts[level, lanes] = tmp_path / f"{level}-{lanes}.json"
            contexts[level, lanes].write_text(json.dumps(context))

    def one(case):
        role, key, producer = case
        run = subprocess.run(
            ["ic", "--json", "route", "dispatch", f"--policy={policy}", f"--role={role}",
             f"--context-file={contexts[key]}", *([f"--producer-identity={producer}"] if producer else [])],
            capture_output=True, text=True, timeout=30, cwd=tmp_path)
        if run.returncode:
            return case, None
        receipt = json.loads(run.stdout)
        seats = [receipt["profile"], *[f["profile"] for f in receipt.get("fallback_chain") or []]]
        return case, [seat["model_identity"] for seat in seats]

    cases = [(role, key, producer) for role in roles for key in contexts
             for producer in (None, "gpt-6.3-astra")]
    with ThreadPoolExecutor(8) as pool:
        return dict(pool.map(one, cases))


@pytest.mark.requires_ic
def test_rollback_is_four_slot_edits_and_no_role_loses_its_last_seat(tmp_path):
    current = resolve_all(POLICY, tmp_path)
    previous = resolve_all(rolled_back(tmp_path), tmp_path)
    assert any(current.values())
    # Rolling back never costs a seat. It can add one: Sonnet 5.6 is held to
    # medium effort and Sonnet 5.5 is not, so only 5.5 can meet an effort floor.
    assert not [c for c, seats in current.items() if seats and not previous[c]]
    gained = {c: seats for c, seats in previous.items() if seats and not current[c]}
    assert all(level == "elevated" for _, (level, _), _ in gained)
    assert all(seats == ["claude-sonnet-5-5"] for seats in gained.values()), gained
    assert not [c for c, seats in previous.items() if seats and any("-5-6" in s for s in seats)]
    left = {c[0] for c, seats in current.items() if seats and seats[0].startswith("claude-")
            and seats[0].endswith("-5-5")}
    assert left <= PREVIOUS_SEATS


@pytest.mark.parametrize("left,right,code", [
    ("claude-opus-5-6", "claude-opus-5-5", 3),
    ("claude-opus-5-6-20261220", "claude-opus-5", 3),
    ("claude-opus-5-6", "claude-sonnet-5-6", 3),
    ("opus", "claude-fable-5-2", 3),
    ("gpt-6.3-astra", "gpt-6.1-sol", 3),
    ("claude-opus-5-6", "gpt-6.3-astra", 0),
    ("gemini-3.5-flash", "claude-opus-5-6", 0),
    ("claude-opus-5-6", "Claude Opus 5.6 (High)", 1),
    ("claude-opus-5-6", "mystery-model", 1),
    ("", "claude-opus-5-6", 1),
])
def test_different_lab_never_guesses(left, right, code):
    run = subprocess.run(["python3", str(ROOT / "scripts/model_catalog.py"), "different-lab", left, right],
                         capture_output=True, text=True)
    assert run.returncode == code, run.stderr


def _catalog(*args, bare=False):
    """Run the catalog; `bare` hides pyyaml, as on a host without it."""
    cmd = ["python3", str(ROOT / "scripts/model_catalog.py"), *args]
    if bare:
        code = ("import sys, runpy; sys.modules['yaml'] = None; sys.argv = sys.argv[1:]; "
                "runpy.run_path(sys.argv[0], run_name='__main__')")
        cmd = ["python3", "-c", code, *cmd[1:]]
    return subprocess.run(cmd, capture_output=True, text=True)


@pytest.mark.parametrize("bare", [False, True])
@pytest.mark.parametrize("role,model,producer,ok", [
    ("validation", "claude-opus-5-5", "gpt-6.3-astra", True),
    ("validation", "kimi-code/k3", "claude-sonnet-5-6", True),
    ("cross-lab-review", "gpt-6.3-astra", "claude-opus-5-6", True),
    ("plan-review", "claude-opus-5-5", "gpt-6.3-astra", True),
    # One lab, any version.
    ("validation", "claude-opus-5-5", "claude-sonnet-5-6", False),
    ("cross-lab-review", "gpt-6.3-astra", "gpt-6.1-sol", False),
    # Active and from another lab, but no review seat of this role today.
    ("validation", "claude-opus-5-6", "gpt-6.3-astra", False),
    ("plan-review", "gpt-6.1-sol", "claude-opus-5-6", False),
    # Forbidden, unknown and missing names never pass.
    ("validation", "gpt-6.2-sol", "claude-opus-5-6", False),
    ("validation", "claude-opus-5-5", "mystery-model", False),
    ("validation", "claude-opus-5-5", "", False),
    ("routine-execution", "gpt-6.1-sol", "claude-opus-5-6", False),
])
def test_review_seat_is_checked_against_the_current_policy(role, model, producer, ok, bare):
    run = _catalog("review-seat", role, model, producer, bare=bare)
    assert (run.returncode == 0) is ok, run.stderr
    assert ok or run.stderr.startswith("model_catalog: ")


@pytest.mark.parametrize("bare", [False, True])
def test_every_review_tier_is_named_with_or_without_pyyaml(bare):
    tiers = yaml.safe_load((ROOT / "config/routing.yaml").read_text())["dispatch"]["tiers"]
    for name, tier in tiers.items():
        run = _catalog("tier-role", name, bare=bare)
        assert (run.returncode, run.stdout.strip()) == (0, tier["role"]), name
    assert _catalog("tier-role", "no-such-tier", bare=bare).stdout.strip() == ""
