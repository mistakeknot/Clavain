"""T3 threads run governed work through delegate_task, not dispatch.sh.

Outside the BB account pool, dispatch.sh starts Codex on a separate login, so
every text that sends an agent to dispatch.sh must also carry the T3 rule.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("path", [
    "config/agent-instructions.md",
    "docs/canon/reasoning-routing.md",
    "skills/delegate-work/SKILL.md",
    "skills/delegate-work/SKILL-compact.md",
])
def test_t3_rule_sits_beside_dispatch_guidance(path):
    lines = (ROOT / path).read_text().splitlines()
    assert any("dispatch.sh" in line for line in lines)
    rule = [line for line in lines if "`T3CODE_THREAD_ID` is set" in line]
    assert len(rule) == 1
    assert "`delegate_task`" in rule[0]
    assert "dispatch.sh" in rule[0]
