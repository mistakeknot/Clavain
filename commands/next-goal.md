---
name: next-goal
description: Generate a Next-goal block (2-4 leverage-ranked candidates + recommendation + ready-to-paste /goal text) — invoke manually after a /goal completes or whenever you want a fresh set of candidates
argument-hint: "[optional: repo path or bead-prefix to scope candidates to]"
---

# Next Goal
<next_goal_args> #$ARGUMENTS </next_goal_args>

Manual opt-in; emit 2–4 ranked candidates, recommendation, and `/goal` text (Step 4 degraded path if empty). Guide: `docs/reference/next-goal-guide.md`.

## Step 1: Gather candidates
Run `"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-gather.sh" --scope "$ARGUMENTS"` (wraps `scripts/next-goal-candidates.sh` + `scripts/remontoire-attention.sh --format=json`, filters `remontoire-promotion`, merges `unique_by(.id)` into compact JSON with `TRACKER_REACHABLE`/`tracker_reachable`, `LOOKUP_FAILURES`/`lookup_failures`, `serving`, `roadmap`, `roots`, then `candidates`; if truncated, read the saved output file). Also run `ic goal audit --project="$PWD"` (fail-open); surface defects first.

## Step 2: Rank by leverage
1. **Serving:** skip if `"missing"`. If `"present"`, read `charter`, `non_goals`, `map`; rank `map.blocked` (`unserved_streak >= 2` first), then consumers, then others. Quote `map.blocked[].reason`; drop/name `non_goals` violations.
2. **Tracker:** `dependent_count`, `priority` (0 highest), `issue_type`, proximity, and `remontoire-promotion` (positive signal, **must not automatically win** over priority/blockers/`dependent_count`/risk).
3. **Roadmap:** rank only when `roadmap.status == "fresh"` — from `generated_at`, never file `mtime` (`stale`/`undated`/`missing` unranked). Drop `deferred_ids`, note `blocked_ids`.

## Step 3: Verify shortlist at source
Run `"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-verify.sh" --recommend <pick> <id1> <id2> --text "/goal <pick> — OUTCOME: ..." --out-of <closed-source>` (add `--path <new-artifact>` ONLY for candidates creating an artifact; exits 3 on disqualified). Keep `ok`; use `warn` only to FINISH/UNBLOCK or with `--beat <open-id>`; drop `disqualified` (closed/deferred/missing/existing `--path`/lineage without `--beat`/matches `OUT:` without `--out-override`). Verify factual repo claims before emitting; if `bd` unreachable (`ok: null`), state unverified.

## Step 4: Degraded path
If `candidates` is empty, never invent IDs; emit 2–3 session candidates stating exact degradation:
- `TRACKER_REACHABLE == "false"`: literal `no tracker reachable` + root/reason from `LOOKUP_FAILURES`.
- `TRACKER_REACHABLE == "true"` & 0 ready: literal `trackers reachable, nothing ready`.

## Step 5: Emit block
Format: `## Next goal` → `1.`–`4.` `**<title>** — <rationale>` → `**Recommendation:** <N> — <why>` → indented `/goal <text>`. Frame as DRAFT CHARTER seeds (`/clavain:goal-form`); name canonical portfolio backlog for Remontoire promotions; run `ic goal lint-condition --text="..."`; follow `docs/guide-goal-shape.md` (`WHO'S WAITING`; `nobody` valid).
