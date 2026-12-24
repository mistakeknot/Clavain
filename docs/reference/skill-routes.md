# Skill routes

`config/skill-routes.json` holds rules that map a request to a skill.
`scripts/clavain_selector/skill_rules.py` applies them. The same prompt always
gives the same answer: no model, network or clock is involved.

**Status: offline measurement only.** Nothing live calls it. Agents still route
with the `using-clavain` skill.

## How it decides

- It reads the first 600 characters, one sentence at a time. A rule must match
  within one sentence.
- A match after a word such as "don't" or "without" in that sentence is ignored.
- It returns at most two skills, in file order. Specific requests are listed
  before general ones. No match gives none, which is the normal result.
- Skills that must be asked for (`grill-me`, `correct`, `comms-polish`) have no
  rule.

`quick_router` records the main skill of each row in the `using-clavain` table,
with the rule that covers it or the reason none does. A test fails if a row, its
main skill or its entry changes on one side only. It doesn't check the table's
"Add when relevant" column.

## Measure

- `python3 scripts/replay-skill-routes.py --days 30` runs the rules over
  finished Claude Code sessions. It prints counts and names of suggested skills,
  never session text.
- `tests/evals/skill-routing.json` has labelled prompts. If you tune rules to
  them, they stop being a fair test, so add new cases first.

## What rules can't do

They see words, not intent. They miss requests phrased in new ways, can't use
the state of the repository, and can't judge how risky or long a task is.
`local_skill_router.py` asks two local models instead and is a candidate for the
requests rules miss. Nothing calls it yet either.
