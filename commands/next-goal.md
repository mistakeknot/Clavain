---
name: next-goal
description: Generate a Next-goal block (2-4 leverage-ranked candidates + recommendation + ready-to-paste /goal text) — invoke manually after a /goal completes or whenever you want a fresh set of candidates
argument-hint: "[optional: repo path or bead-prefix to scope candidates to]"
---

# Next Goal

<next_goal_args> #$ARGUMENTS </next_goal_args>

Opt-in, manual invocation (not enforced by any Stop hook). Run whenever a `/goal` completes or a milestone lands to emit 2-4 leverage-ranked candidate goals, a recommendation, and ready-to-paste `/goal` text. Never omit the block when trackers are unavailable — use the honest degraded path in Step 4. Detailed rationale and worked examples live in `docs/reference/next-goal-guide.md`.

## Step 1: Gather ready and promoted candidates

```bash
SCOPE="${ARGUMENTS:-}"

CANDIDATES_HELPER=""
for candidate in \
    "${CLAUDE_PLUGIN_ROOT:-}/scripts/next-goal-candidates.sh" \
    "$HOME/.codex/clavain/scripts/next-goal-candidates.sh" \
    "$HOME/projects/Sylveste/os/Clavain/scripts/next-goal-candidates.sh"
do
    if [[ -f "$candidate" ]]; then
        CANDIDATES_HELPER="$candidate"
        break
    fi
done

CANDIDATES_JSON=""
LOCAL_READY_JSON="[]"
TRACKER_REACHABLE="false"
LOOKUP_FAILURES="[]"
ROADMAP_JSON='{"status":"missing"}'
SERVING_JSON='{"status":"missing"}'
if [[ -n "$CANDIDATES_HELPER" ]]; then
    CANDIDATES_JSON=$(bash "$CANDIDATES_HELPER" "$SCOPE" 2>/dev/null) || CANDIDATES_JSON=""
fi
if [[ -n "$CANDIDATES_JSON" ]] && jq -e . >/dev/null 2>&1 <<<"$CANDIDATES_JSON"; then
    LOCAL_READY_JSON=$(jq -c '.candidates // []'      <<<"$CANDIDATES_JSON")
    TRACKER_REACHABLE=$(jq -r '.tracker_reachable'    <<<"$CANDIDATES_JSON")
    LOOKUP_FAILURES=$(jq -c '.lookup_failures // []'  <<<"$CANDIDATES_JSON")
    ROADMAP_JSON=$(jq -c '.roadmap // {status:"missing"}' <<<"$CANDIDATES_JSON")
    SERVING_JSON=$(jq -c '.serving // {status:"missing"}' <<<"$CANDIDATES_JSON")
fi

REMONTOIRE_HELPER=""
for candidate in \
    "${CLAUDE_PLUGIN_ROOT:-}/scripts/remontoire-attention.sh" \
    "$HOME/.codex/clavain/scripts/remontoire-attention.sh" \
    "$HOME/projects/Sylveste/os/Clavain/scripts/remontoire-attention.sh"
do
    if [[ -f "$candidate" ]]; then
        REMONTOIRE_HELPER="$candidate"
        break
    fi
done

PROMOTIONS_JSON="[]"
if [[ -n "$REMONTOIRE_HELPER" ]] && command -v jq &>/dev/null; then
    REMONTOIRE_JSON=$(bash "$REMONTOIRE_HELPER" --format=json 2>/dev/null) || REMONTOIRE_JSON=""
    PROMOTIONS_JSON=$(jq -ce '
      select(.schema_version == "clavain.remontoire-attention/v1")
      | if .available == true then
          [(.promotions // [])[]
           | select((.labels // []) | index("remontoire-promotion"))]
        else [] end
    ' <<<"$REMONTOIRE_JSON" 2>/dev/null) || PROMOTIONS_JSON="[]"
fi

READY_JSON=$(jq -cn \
    --argjson local "${LOCAL_READY_JSON:-[]}" \
    --argjson promoted "${PROMOTIONS_JSON:-[]}" \
    '$local + $promoted | unique_by(.id)' 2>/dev/null) || READY_JSON="$LOCAL_READY_JSON"
```

Also run `ic goal audit --project="$PWD"` (fail-open if `ic` missing); surface audit defects (dormant goals, stuck closes, missing successors) ahead of new work. Both helpers resolve linked git worktrees back to the main checkout's tracker. `TRACKER_REACHABLE` distinguishes a genuinely empty backlog (`true`) from an unreachable tracker (`false`, inspect `LOOKUP_FAILURES`).

## Step 2: Rank by leverage

1. **Serving axis (`SERVING_JSON`, ranked first above `dependent_count`):**
   - If `.serving.status == "missing"`, skip silently and say nothing about it.
   - If `.serving.status == "present"`, read `.serving.charter`, `.serving.non_goals`, and `.serving.map` BEFORE ranking. Rank: (a) unblocks a row in `.serving.map.blocked` (higher `unserved_streak` ≥ 2 beats a single deferral), (b) reaches a registered consumer/surface, (c) everything else. Quote `.serving.map.blocked[].reason` before listing candidates. Drop and name any candidate violating `.serving.non_goals`.
2. **Tracker signals (`READY_JSON`):**
   - `dependent_count` (unblocks more work = higher leverage), `priority` (0 highest), `issue_type` (prefer active `epic`/`feature` continuations unless an urgent bug blocks), session proximity, and `remontoire-promotion` provenance (positive evidence signal, but a promotion **must not automatically win** over priority, blocker impact, `dependent_count`, risk, and session continuity).
3. **Roadmap & backlog (`ROADMAP_JSON`, `.roadmap.backlog`):**
   - Rank on it **only when `.roadmap.status == "fresh"`** — freshness comes from embedded `generated_at`, never file `mtime`. States: `fresh`, `stale` (note `age_days`; do not rank on it), `undated` (treat as stale), `missing`/`unreadable`.
   - When fresh: **never propose a bead in `deferred_ids`** (drop and state why); note dependencies for `blocked_ids`; prefer higher `module_load` and top-heavy `by_priority`.

Select the **top 2-4** candidates (see `docs/reference/next-goal-guide.md` for detailed rules and caveats).

## Step 3: Verify the shortlist at source

Re-read every candidate via `scripts/next-goal-verify.sh` before emitting (exits 3 if any candidate is disqualified):

```bash
VERIFY_HELPER=""
for candidate in \
    "${CLAUDE_PLUGIN_ROOT:-}/scripts/next-goal-verify.sh" \
    "$HOME/.codex/clavain/scripts/next-goal-verify.sh" \
    "$HOME/projects/Sylveste/os/Clavain/scripts/next-goal-verify.sh"
do
    [[ -f "$candidate" ]] && { VERIFY_HELPER="$candidate"; break; }
done

VERIFY_JSON=$(bash "$VERIFY_HELPER" --recommend <pick-id> <id1> <id2> \
                   --text "/goal <pick> — OUTCOME: ..." --out-of <closed-goal-source> \
                   --path <new-artifact-path> 2>/dev/null)
```

- Verdicts (`.beads[].verdict`): `ok` = usable; `warn` = `in_progress`/`blocked`/lineage (usable only to FINISH or UNBLOCK, or with `--beat <out-of-lineage-open-candidate>` stated in prose); `disqualified` = `closed`, `deferred`, missing, lineage continuation without `--beat`, or matches the just-closed goal's `OUT:` clause without `--out-override "<why>"` → **drop it**.
- Pass `--path` for any candidate proposing to build/create/add an artifact, and check any factual claim about repo state before emitting.
- Both helpers record receipts under `~/.cache/clavain/next-goal-{provenance,verify}/$CLAUDE_SESSION_ID.json` (set `CLAVAIN_PROVENANCE_DISABLE=1` to skip); if `bd` is unreachable (`ok: null`), state candidates are unverified.

## Step 4: Degraded path

If `READY_JSON` is empty, never fabricate bead IDs; build 2-3 candidates from visible session work and state the exact degradation:

- **`TRACKER_REACHABLE == "false"`** — must contain the literal string `no tracker reachable` plus failing root(s) and reason(s) from `LOOKUP_FAILURES`:
  ```
  (no tracker reachable — <root>: <reason>. Candidates below are improvised from this session, not ranked from the backlog.)
  ```
- **`TRACKER_REACHABLE == "true"` with zero candidates**:
  ```
  (trackers reachable, nothing ready — candidates below are new work, not existing beads.)
  ```

## Step 5: Emit the block

Format exactly:

```
## Next goal

1. **<title>** — <one-line leverage rationale>
2. **<title>** — <one-line leverage rationale>
3. **<title>** — <one-line leverage rationale>   (optional 4th)

**Recommendation:** <candidate N> — <why this one, one sentence>

    /goal <ready-to-paste text for the recommended candidate, including bead ID if known>
```

- Frame each candidate as a DRAFT CHARTER seed (`/clavain:goal-form` ratifies it); for Remontoire promotions, name the canonical portfolio backlog.
- Run `ic goal lint-condition --text="..."` before emitting — never assert lint-clean without running it.
- Follow `docs/guide-goal-shape.md`, including `WHO'S WAITING` (`nobody` is valid; omitting the line is not). Keep open calls as questions rather than pre-ruled claims in the user's voice.
