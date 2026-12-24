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

It never suggests a skill whose files are missing. Present files don't prove
that the harness offers a command, and outside Claude Code only Clavain's own
files are counted. `explicit_only` skills need a direct request that opens a
sentence, such as "please grill me on this". A name after "don't" or "instead
of" is ignored.

A test checks each row of the `using-clavain` table: its main skill must have a
rule marked with that row's task, or be listed under `model_choice` with a
reason, and every other skill it names must exist.

## Observe

Set `CLAVAIN_SKILL_ROUTES=observe`. Unset or any other value means off, and the
prompt hook then does nothing extra. When on, the hook finishes its normal work
first, then hands the first 2,000 characters to a separate process that ends
itself after two seconds. The hook doesn't wait for it.

Each prompt adds one line to `~/.clavain/skill-routes/log.jsonl`: time, hashed
session id, harness, skill names, rule ids and milliseconds, never prompt text
or paths. Nothing is written if the folder or file is a link, isn't a normal
file, belongs to someone else or is readable by others, or if the file would
pass 5 MB. If two prompts write at once, one record may be dropped.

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
