# Skill routes

`config/skill-routes.json` holds rules that map a request to a skill.
`scripts/clavain_selector/skill_rules.py` applies them. The same prompt always
gives the same answer: no model, network or clock is involved.

**Status: offline measurement only.** Nothing live calls it. Agents still route
with the `using-clavain` skill.

## How it decides

- It reads the first 600 characters and splits them at line breaks and after
  `.`, `!`, `?` or `;`. A rule must match within one piece.
- A match is ignored if a listed refusal word, such as "don't" or "without",
  comes before it in that piece. A refusal word inside the matched words doesn't
  count, so "run tests without the quality gates" still suggests a skill.
- It returns at most two skills, in file order. Specific requests are listed
  before general ones. No match gives none, which is the normal result.
- Skills that must be asked for (`grill-me`, `correct`, `comms-polish`) have no
  rule.

`quick_router` records the main skill of each row in the `using-clavain` table,
with the rule that covers it or the reason none does. A test fails if a row, its
main skill or its entry changes on one side only, or a rule is missing. It doesn't check the table's
"Add when relevant" column.

## Measure

- `python3 scripts/replay-skill-routes.py --days 30` runs the rules over recently
  changed Claude Code session files. It prints counts and names of suggested
  skills, never session text. Only Skill calls with a successful result count as
  loads. The script's header lists what else is and isn't counted.
- `tests/evals/skill-routing.json` has labelled prompts. If you tune rules to
  them, they stop being a fair test, so add new cases first.

## What rules can't do

They see words, not intent. They miss requests phrased in new ways, can't use
the state of the repository, and can't judge how risky or long a task is.
`local_skill_router.py` asks two local models instead and is a candidate for the
requests rules miss. Nothing calls it yet either.
