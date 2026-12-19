---
name: next-goal
description: Generate a Next-goal block (2-4 leverage-ranked candidates + recommendation + ready-to-paste /goal text) — invoke manually after a /goal completes or whenever you want a fresh set of candidates
argument-hint: "[optional: repo path or bead-prefix to scope candidates to]"
---

# Next Goal
<next_goal_args> #$ARGUMENTS </next_goal_args>

Manual opt-in; always emit 2–4 ranked candidates, a recommendation, and `/goal` text (use Step 4's degraded path if empty). Guide: `docs/reference/next-goal-guide.md`.

## Step 1: Gather candidates
Run `"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-gather.sh" --scope "${ARGUMENTS:-}"` (wraps `scripts/next-goal-candidates.sh` + `scripts/remontoire-attention.sh --format=json`, filtering `remontoire-promotion` and merging via `unique_by(.id)` into JSON with `candidates`, `TRACKER_REACHABLE`/`tracker_reachable`, `LOOKUP_FAILURES`/`lookup_failures`, `roadmap`, `serving`). Also run `ic goal audit --project="$PWD"` (fail-open if `ic` missing); surface defects first.

## Step 2: Rank by leverage
1. **Serving (`serving`):** skip silently if `"missing"`. If `"present"`, read `charter`, `non_goals`, `map` first; rank `map.blocked` (`unserved_streak >= 2` highest), then registered consumers, then others. Quote `map.blocked[].reason`; drop/name `non_goals` violations.
2. **Tracker (`candidates`):** `dependent_count`, `priority` (0 highest), `issue_type`, session proximity, and `remontoire-promotion` (positive signal, **must not automatically win** over priority/blockers/`dependent_count`/risk).
3. **Roadmap (`roadmap`):** rank only when `roadmap.status == "fresh"` — from embedded `generated_at`, never file `mtime` (`stale`/`undated`/`missing` unranked). When fresh, drop `deferred_ids`, note `blocked_ids`.

## Step 3: Verify shortlist at source
Run `"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-verify.sh" --recommend <pick-id> <id1> <id2> --text "/goal <pick> — OUTCOME: ..." --out-of <closed-goal-source> --path <new-artifact-path>` (exits 3 on disqualified). Keep `ok`; use `warn` only to FINISH/UNBLOCK or with `--beat <open-candidate>`; drop `disqualified` (closed/deferred/missing/lineage without `--beat`/matches closed `OUT:` without `--out-override`). If `bd` unreachable (`ok: null`), state unverified.

## Step 4: Degraded path
If `candidates` is empty, never invent bead IDs; emit 2–3 session candidates stating exact degradation:
- `TRACKER_REACHABLE == "false"`: include literal `no tracker reachable` + failing root/reason from `LOOKUP_FAILURES`.
- `TRACKER_REACHABLE == "true"` with 0 ready: include literal `trackers reachable, nothing ready`.

## Step 5: Emit block
Format: `## Next goal` → `1.`–`4.` `**<title>** — <rationale>` → `**Recommendation:** <N> — <why>` → indented `/goal <text>`. Frame as DRAFT CHARTER seeds (`/clavain:goal-form`); run `ic goal lint-condition --text="..."`; follow `docs/guide-goal-shape.md` (include `WHO'S WAITING`; `nobody` is valid).
