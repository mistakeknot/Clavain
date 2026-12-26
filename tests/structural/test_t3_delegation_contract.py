"""T3 threads run governed work through delegate_task, not dispatch.sh.

Outside the BB account pool, dispatch.sh starts Codex on a separate login, so
every text that sends an agent to dispatch.sh must also carry the T3 rule.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = "config/agent-instructions.md"
CANON = "docs/canon/reasoning-routing.md"
SKILL = "skills/delegate-work/SKILL.md"
COMPACT = "skills/delegate-work/SKILL-compact.md"

# The direction matters: naming both tools is not enough.
DIRECTION = {
    CONTRACT: "through `delegate_task`, not `scripts/dispatch.sh`",
    CANON: "through `delegate_task`, not `scripts/dispatch.sh`",
    SKILL: "with `delegate_task`, run the resolved role through it, not `dispatch.sh`",
    COMPACT: "where `delegate_task` is available, resolve the role, "
             "then use `delegate_task` instead of `dispatch.sh`",
}


def t3_rule(path):
    lines = (ROOT / path).read_text().splitlines()
    rules = [line for line in lines if "`T3CODE_THREAD_ID` is set" in line]
    assert len(rules) == 1
    return rules[0]


@pytest.mark.parametrize("path", DIRECTION)
def test_t3_rule_prefers_delegate_task(path):
    assert DIRECTION[path] in t3_rule(path)


def test_contract_and_canon_carry_the_same_rule():
    assert t3_rule(CONTRACT) == t3_rule(CANON)


@pytest.mark.parametrize("clause", [
    "where `delegate_task` is available",
    "replaces only the launch step wherever packaged instructions or examples name",
    "except for enrolled measured work",
    "Resolve the role first, with `available_models` in the decision context",
    "Set provider, model and effort in `target`",
    "leave `runtimeMode` unset",
    "if the target is unavailable, stop and say so",
    '`role="review"`',
    "`Review: bead=<id> round=<n> class=prototype|live|protected`",
    "`stage=plan`",
    "`approved=`",
    "`replaces=`",
    "The task ID is attribution, not a receipt",
    "count failed rounds there",
    "do not fall back to `dispatch.sh`",
])
def test_rule_keeps_the_review_and_evidence_duties(clause):
    assert clause in t3_rule(CONTRACT)


def test_compact_skill_has_no_unconditional_dispatch_rule():
    assert "always use `dispatch.sh`" not in (ROOT / COMPACT).read_text()
