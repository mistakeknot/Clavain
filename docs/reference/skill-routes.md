# Skill routes

`config/skill-routes.json` holds the rules that map a request to a skill.
`scripts/clavain_selector/skill_rules.py` applies them. The same prompt always
gives the same answer: no model, network or clock is involved.

**Status: observe only, and off by default.** Agents still route with the
`using-clavain` skill.

## How it decides

1. A skill or command the user names comes first.
2. Then the rules, in file order. Specific requests are listed before general ones.
3. At most two suggestions, from the first 600 characters. No match gives none,
   which is the normal result.

It never suggests a skill that is not installed. `explicit_only` skills need a
direct request. `model_choice` lists skills from the `using-clavain` table that
rules can't pick, and why. A test fails if that table and the rules drift apart.

## Observe

Set `CLAVAIN_SKILL_ROUTES=observe` for one session, or `"mode": "observe"` in
the rules file. `CLAVAIN_SKILL_ROUTES=off` always wins. Each prompt adds one
line to `~/.clavain/skill-routes.jsonl` (owner-only, stops at 5 MB): time,
hashed session id, harness, skill names, rule ids and milliseconds. Prompt text
and paths are never logged. Any error is ignored, so a prompt is never blocked.

## Measure

- `python3 scripts/replay-skill-routes.py --days 30` replays past Claude Code
  sessions and prints counts only.
- `tests/evals/skill-routing.json` has labelled prompts. If you tune rules to
  them, they stop being a fair test, so add new cases first.

## What rules can't do

They see words, not intent. They miss requests phrased in new ways, can't use
the state of the repository, and can't judge how risky or long a task is.
`local_skill_router.py` asks two local models instead and is a candidate for the
requests rules miss. It is also observe-only, and nothing calls it yet.
