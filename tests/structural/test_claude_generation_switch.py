"""The Claude default is a policy choice: one slot edit moves it, and moves it back."""
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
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
BEFORE_SWITCH = {"claude-opus-5-6": "claude-opus-5-5", "claude-sonnet-5-6": "claude-sonnet-5-5"}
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
             for producer in (None, "gpt-6.3-astra", *CLAUDE_ONLY)]
    with ThreadPoolExecutor(8) as pool:
        return dict(pool.map(one, cases))


@pytest.mark.requires_ic
def test_rollback_is_four_slot_edits_and_only_a_producer_conflict_costs_a_seat(tmp_path):
    current = resolve_all(POLICY, tmp_path)
    previous = resolve_all(rolled_back(tmp_path), tmp_path)
    assert any(current.values())
    # No model takes work it wrote itself, so the switch moves which Claude
    # author collides with the seat. Rolling back holds exactly the work whose
    # author is the model that the only seats roll back to, and nothing else.
    lost = {c: seats for c, seats in current.items() if seats and not previous[c]}
    assert lost
    for (_, (_, lanes), producer), seats in lost.items():
        assert lanes == "claude-only"
        assert {BEFORE_SWITCH.get(seat) for seat in seats} == {producer}
    # It frees the mirror cases. It also adds Sonnet 5.5 for an elevated effort
    # floor: Sonnet 5.6 is held to medium effort and Sonnet 5.5 is not.
    gained = {c: seats for c, seats in previous.items() if seats and not current[c]}
    freed = {c for c, seats in gained.items() if BEFORE_SWITCH.get(c[2]) in seats}
    assert freed
    for case in gained.keys() - freed:
        assert case[1][0] == "elevated" and gained[case] == ["claude-sonnet-5-5"], case
    for seats in (current, previous):
        assert not [c for c, s in seats.items() if s and c[2] in s]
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


REVIEWER, AUTHOR = "claude-opus-5-5", "gpt-6.3-astra"


def _admit(role="validation", model=REVIEWER, producer=AUTHOR, **changes):
    launch = {"role": role, "model": model, "producer": producer, "effort": "high",
              "decision": {"requested_role": "validation", "producer_identity": AUTHOR,
                           "producer_model": AUTHOR, "policy_hash": sha256(POLICY.read_bytes()).hexdigest(),
                           "profile": {"role": "validation", "model": REVIEWER}}}
    launch["decision"] |= changes.pop("decision", {})
    for key in changes.pop("drop", ()):
        del launch["decision"][key]
    return subprocess.run(["python3", str(ROOT / "scripts/model_catalog.py"), "admit-launch",
                           "--policy", str(POLICY)], input=json.dumps(launch | changes),
                          capture_output=True, text=True)


@pytest.mark.parametrize("launch", [
    {},
    {"producer": "claude-x", "role": "routine-execution",
     "decision": {"requested_role": "routine-execution", "profile": {"role": "routine-execution"}}},
    # Any spelling of one model is that model.
    {"decision": {"producer_model": "openai/gpt-6.3-astra"}},
    # A review role may resolve to another review role's seat.
    {"role": "cross-lab-review", "decision": {"requested_role": "cross-lab-review"}},
    # Every place that names the producer agrees.
    {"profile": {"producer_identity": AUTHOR, "producer_lab": "openai", "profile": {"producer_model": AUTHOR}},
     "decision": {"producer_lab": "openai", "profile": {"role": "validation", "producer_identity": AUTHOR}}},
])
def test_launch_check_admits(launch):
    run = _admit(**launch)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == ("" if launch.get("role") == "routine-execution" else REVIEWER)


@pytest.mark.parametrize("launch,problem", [
    # Each place that can name a review needs the explicit role.
    ({"role": ""}, "--role validation is required"),
    ({"role": "routine-execution"}, "--role validation is required"),
    ({"role": "", "decision": {"requested_role": "", "profile": None}, "profile": {"role": "validation"}},
     "--role validation is required"),
    ({"role": "", "decision": {"requested_role": "", "profile": None}, "profile_ref": "validation-opus"},
     "--role validation is required"),
    # Conflicting roles.
    ({"role": "plan-review"}, "does not match"),
    ({"decision": {"profile": {"role": "routine-execution"}}}, "does not match"),
    # Missing, conflicting or unknown authors.
    ({"producer": ""}, "--producer-identity is required"),
    ({"decision": {"producer_identity": None, "producer_model": ""}}, "does not name a producer"),
    ({"decision": {"producer_identity": "claude-sonnet-5-6"}}, "names another producer"),
    ({"decision": {"producer_model": "claude-sonnet-5-6"}}, "names another producer"),
    ({"profile": {"producer_identity": "claude-sonnet-5-6"}}, "names another producer"),
    ({"decision": {"producer_lab": "anthropic"}}, "another producer lab"),
    # A profile cannot stand in for the decision's own producer, or contradict it.
    ({"drop": ("producer_identity", "producer_model"),
      "profile": {"producer_identity": AUTHOR, "producer_model": AUTHOR}}, "does not name a producer"),
    ({"drop": ("producer_identity", "producer_model"),
      "decision": {"profile": {"role": "validation", "producer_identity": AUTHOR}}}, "does not name a producer"),
    ({"decision": {"profile": {"role": "validation", "producer_model": "claude-sonnet-5-6"}}},
     "names another producer"),
    ({"profile": {"profile": {"producer_identity": "claude-sonnet-5-6"}}}, "names another producer"),
    ({"profile": {"producer_lab": "anthropic"}}, "another producer lab"),
    ({"profile": {"profile": {"producer_lab": "anthropic"}}}, "another producer lab"),
    ({"decision": {"profile": {"role": "validation", "producer_lab": "anthropic"}}}, "another producer lab"),
    # A Claude review counts at one effort only.
    *(({"effort": effort}, "must review at effort high") for effort in ("low", "medium", "xhigh", "max", "")),
    ({"producer": "mystery-model"}, "mystery-model"),
    # One lab, an old policy, no seat, unreadable evidence.
    ({"producer": "claude-sonnet-5-6",
      "decision": {"producer_identity": "claude-sonnet-5-6", "producer_model": "claude-sonnet-5-6"}}, "same lab"),
    ({"decision": {"policy_hash": "0" * 64}}, "policy changed"),
    ({"decision": {"policy_hash": None}}, "policy changed"),
    ({"model": "claude-opus-5-6"}, "no validation seat"),
    ({"profile": ["validation"]}, "could not be read"),
    ({"decision": {"requested_role": ["validation"]}}, "could not be read"),
    # No decision nests a profile this deep, so nothing checks what one says there.
    ({"decision": {"profile": {"role": "validation", "profile": {"producer_model": "claude-sonnet-5-6"}}}},
     "could not be read"),
    ({"profile": {"profile": {"profile": {"role": "plan-review"}}}}, "could not be read"),
])
def test_launch_check_refuses(launch, problem):
    run = _admit(**launch)
    assert run.returncode != 0 and problem in run.stderr, (run.stdout, run.stderr)


@pytest.mark.parametrize("effort", ["", "medium", "xhigh"])
def test_the_exact_effort_rule_is_for_claude_reviewers_only(effort):
    author = {"producer_identity": "claude-opus-5-6", "producer_model": "claude-opus-5-6",
              "profile": {"role": "validation", "model": "gpt-6.1-sol"}}
    run = _admit(model="gpt-6.1-sol", producer="claude-opus-5-6", effort=effort, decision=author)
    assert (run.returncode, run.stdout.strip()) == (0, "gpt-6.1-sol"), run.stderr


def test_every_claude_review_seat_is_routed_at_the_effort_reviews_require():
    policy = yaml.safe_load(POLICY.read_text())
    models, aliases = policy["dispatch"]["models"], policy["dispatch"]["model_aliases"]
    seats = {}
    for name, tier in policy["dispatch"]["tiers"].items():
        model = aliases.get(tier.get("model"), tier.get("model"))
        if tier.get("role") in ("validation", "cross-lab-review", "plan-review") \
                and models.get(model, {}).get("lab") == "anthropic":
            seats[name] = tier["reasoning_effort"]
    assert {"review-opus", "validation-opus", "crosslab-opus"} <= set(seats)
    assert set(seats.values()) == {"high"}, seats
