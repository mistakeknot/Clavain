# Next Goal — Full Ranking, Verification & Provenance Guide

Detailed rationale, worked examples, and historical incident notes extracted from `commands/next-goal.md` to keep the slash command under 10 KB.

## Step 2: Rank by leverage

### The serving axis — ranked first, above `dependent_count`

`SERVING_JSON` carries what the project is FOR, which the tracker does not know.
Every other signal in this step ranks work against the backlog's own shape. This
one ranks it against who is waiting for it.

**When `.serving.status == "missing"`, skip this subsection entirely and rank
exactly as the rest of Step 2 says.** Say nothing about it in the emitted block.
Most of the fleet has no charter and no serving map; absence here is the common
case, not a defect to report. A repo with no serving documents must produce the
same Next-goal block it produced before this axis existed. Do not stop, do not
ask for a charter to be written, do not note the gap as a finding. A signal that
fails closed on a missing file gets switched off, and then it is not carrying
anything at all.

When `.serving.status == "present"`, read it BEFORE ranking, and state what it
says before the candidate list. The order is load-bearing: a serving position
discovered after the shortlist is drawn only ever gets used to justify the
shortlist.

**What is in it:**

- `.serving.charter.headline` — what the project is for, in its own words.
  Quoted by the helper, not summarised. Read `.serving.charter.path` in full if
  the ranking turns on it.
- `.serving.non_goals.constraints` — standing constraints, by heading.
- `.serving.map.blocked[]` — the live answer. One entry per `status: deferred`
  artifact version, carrying `blocked_by`, the ledger's own `reason` for the
  deferral, and `is_consumer` to tell an external repo from one of this
  project's own surfaces.
- `.serving.map.unserved_streak` — trailing deferrals per surface.
  `{"uncrancher": 2}` means the last two releases shipped that consumer nothing
  it could use.
- `.serving.map.schema` — `recognized` means the three keys were found.
  `unrecognized` or `unparsed` means a file was there and did not answer; rank
  without it rather than guessing at its shape.

**The rank rule.** A candidate that names a blocked consumer sorts above one
that cannot. In descending order:

1. Unblocks a row in `.serving.map.blocked` — names its `blocked_by`, or moves
   the artifact that row says is not moving.
2. Reaches a registered consumer or surface at all, with no blocked row.
3. Everything else.

Inside a tier, fall through to `dependent_count`, `priority`, `issue_type` and
session proximity exactly as before. The serving axis re-orders the tiers; it
does not replace what orders candidates within one.

A streak beats a single row. One deferral is a decision someone made on purpose
and usually reads as healthy. `unserved_streak` at 2 or more is a consumer that
has gone unserved across consecutive releases, and a candidate that ends a
streak outranks one that unblocks a fresh single row.

**State the position before the list.** When any row is blocked, the block opens
with a line or two naming what the serving map says — which consumer, on what,
for how many releases — and only then ranks. Quote the ledger's `reason` rather
than paraphrasing; it is the project's own writing, and the paraphrase is where
the fact goes missing.

It is worth being concrete about what this catches, because the failure is
quiet. On 2026-09-19 jawnomicon's map carried four deferred rows over two
registered consumers, both at `unserved_streak: 2`, every one `blocked_by:
jawnomicon-ilgq`, and their reasons said canon was byte-identical across v34,
v35 and v36 and that neither consumer renders the archetype tier. Three releases
had shipped nothing any consumer could use. A block that ranked `dependent_count`
first had no way to see that and did not mention it.

**Non-goals bind the shortlist, not only the drafting.** A candidate that
crosses a line in `.serving.non_goals` is dropped and named as dropped, with the
constraint it crosses — the same treatment `deferred_ids` gets below, for the
same reason: the decision was already made, and re-proposing it silently
re-opens it. If the constraint now looks wrong, that is a question for the user,
never a tiebreak for this block. jawnomicon's first non-goal is the worked
example and reads straight off this axis — it caps measuring an interpretive
claim on there being a registered consumer that renders the thing measured, so
`.serving.map` is what says whether a measurement candidate is admissible at
all.

### The tracker signals

For each candidate in `READY_JSON`, leverage signals available directly from
the `bd ready --json` schema:
- `dependent_count` — how many other issues this unblocks (higher = more leverage)
- `priority` — lower number = higher priority (bd convention: 0 is highest)
- `issue_type` — prefer `epic`/`feature` continuations of work already in
  motion this session over unrelated `task`/`bug` entries, unless a bug is
  blocking something urgent
- Proximity to what this session just shipped — candidates that share a
  label, parent epic, or title keyword with the just-completed goal are
  higher leverage (continuing momentum) than a cold-start elsewhere
- `remontoire-promotion` provenance — a bounded experiment produced evidence
  that this item is worth considering. That evidence is a positive leverage
  signal, but the promotion **must not automatically win**: compare it with
  priority, blocker impact, `dependent_count`, risk, and session continuity.

### The roadmap signal (`ROADMAP_JSON`)

`docs/roadmap.json` carries `modules`, `open_beads`, and `blocked` — portfolio
shape that `bd ready` alone does not show. Use it to break ties: a candidate in
a module the roadmap marks blocked, or one that closes out a module already
near-complete, outranks an isolated task of equal priority.

**Rank on it only when `.roadmap.status == "fresh"`.** The four states:

- `fresh` — generated within `stale_after_days` (default 7). Usable.
- `stale` — older than that. Do **not** rank on it; mention the staleness and
  the `age_days` if a candidate would otherwise have been justified by it.
- `undated` — no `generated_at` field, so freshness is unknowable. Treat as
  stale. Unknown is not healthy.
- `missing` / `unreadable` — no roadmap at this root. Rank without it.

Freshness comes from the embedded `generated_at`, never the file's mtime. On
2026-08-07 Sylveste's roadmap.json had an mtime of 2026-07-21 and a
`generated_at` of 2026-07-13: a rebase had touched the file without
regenerating it, and any mtime-based check would have called a 25-day-old
artifact eight days fresher than it was. Regeneration is
`scripts/sync-roadmap-json.sh`, scheduled daily by the
`com.arouth.sylveste-roadmap` LaunchAgent; a `stale` verdict therefore usually
means that scheduler has been down, which is worth saying out loud.

### The backlog signal (`.roadmap.backlog`)

Same object, same freshness gate — `backlog` rides inside `roadmap`, so if
`.roadmap.status` is not `fresh`, this is not usable either.

- **`deferred_ids` / `deferred`** — work that was explicitly parked. **Never
  propose a deferred bead as a next goal.** Deferring was a decision; putting
  it back up for selection silently reopens it. If a candidate from `bd ready`
  appears in `deferred_ids`, drop it and say why.
- **`blocked_ids` / `blocked`** — real dependency edges, not merely items whose
  own status says blocked. A blocked candidate can still be the right goal when
  the goal is *unblocking* it, but say what it is waiting on.
- **`module_load`** — open items per module, highest first. Use it for leverage:
  a candidate in a module carrying most of the backlog compounds more than an
  equal-priority task in a module with two items.
- **`by_priority`** — P0..P4 distribution, for whether the backlog is
  top-heavy.

Derived from `roadmap.json`, not from `docs/backlog.md`. The markdown is itself
generated from the JSON — a filtered rendering with no field the JSON lacks and
no timestamp of its own — so parsing it would add a parser and lose precision.

One caveat worth carrying: `deferred` was only ever computable after
interpath#1. The generator had no `deferred` branch, so all 18 deferred beads
read as ordinary open work. A roadmap generated before that fix reports
`deferred: 0` — which is indistinguishable from a tracker with nothing parked.
If `deferred` is 0 and the roadmap predates 2026-08-07, treat it as unknown
rather than as a real zero.

Rank and select the **top 2-4** candidates. Do not just take the top 2-4 by
`bd`'s default sort — apply the leverage lens above; a `--sort hybrid` or
`--explain` pass can help surface why something is ready if the ranking
isn't obvious from the JSON fields alone.

## Step 3: Verify the shortlist at source

Ranking picked 2-4 candidates. Before any of them is written into a block,
**re-read each one at source.** This is a command, not an act of recall:

```bash
VERIFY_HELPER=""
for candidate in \
    "${CLAUDE_PLUGIN_ROOT:-}/scripts/next-goal-verify.sh" \
    "$HOME/.codex/clavain/scripts/next-goal-verify.sh" \
    "$HOME/projects/Sylveste/os/Clavain/scripts/next-goal-verify.sh"
do
    [[ -f "$candidate" ]] && { VERIFY_HELPER="$candidate"; break; }
done

# Every bead ID the block will cite, with --recommend naming the pick. Add
# --path for anything a candidate proposes to CREATE, --beat when the pick
# continues the lineage of the goals just closed, and ALWAYS --text with the
# /goal line you are about to emit plus --out-of naming where the just-closed
# goal's condition lives (all below). Exits 3 if any candidate is disqualified.
VERIFY_JSON=$(bash "$VERIFY_HELPER" --recommend solwend-abcd solwend-abcd solwend-1234 \
                   --text "/goal solwend-abcd — OUTCOME: ..." --out-of solwend-epic \
                   --path apps/web/components/thing/ 2>/dev/null)
```

A free-text pick (no bead) still goes through the verifier: pass `--text`
alone. The pick can also be minted first (`bd create`) so the block cites an
ID the next session can read back.

`.beads[].verdict` is per candidate, and they are not interchangeable:

| verdict | when | what to do |
|---|---|---|
| `ok` | open | usable |
| `warn` | `in_progress` / `blocked`, or in the lineage of the goals just closed | usable only if the goal is to FINISH or UNBLOCK it — and the block must say which, and name what it waits on. For lineage, see `--beat` below |
| `disqualified` | `closed`, `deferred`, no such bead, the `--recommend` pick continues the lineage without a `--beat`, or the pick is named in the OUT clause of the goal that just closed without an `--out-override` | **drop it.** Do not cite it, not even with a caveat |

**Any candidate whose verb is build / create / add must assert the artifact's
absence** with `--path`. A bead's status cannot catch this: an epic can be
legitimately open while the thing you propose building is already on disk.

### The pick must be chosen, not inherited: `--recommend` and `--beat`

Run the verifier with `--recommend <the pick>`. It reads the last 4 closed
goals from `ic goal list` in every reachable root and takes each one's
lineage — the root epics of its own bead and of every bead labeled
`ic_goal_id:<goal>`. A pick whose root epic sits in the lineage of 2 of those
4 is **disqualified**; the refusal reads `continues the lineage of 2 of the
last 4 closed goals (<goal ids>, epic <root>) — name the open out-of-lineage
candidate it beat with --beat, or recommend that one`. When the pick really
did beat an open candidate outside that lineage, pass `--beat <that
candidate>` in the same run: the refusal becomes a warning and the override is
on the receipt. `--beat` is refused when the named candidate is closed, in the
same lineage, or missing, and a run with no `--recommend` whose every candidate
is in the lineage is refused as a whole. The override is a claim, and the block
must make it in prose too: name the candidate the pick beat and say why. Three
consecutive goals (1b53da77, c60de386, c4cda02c) each recommended the next
under one epic, and the fourth passed provenance, freshness, and shape before
anything asked this. No `ic` on the host, or no goal store that answers, makes
`.lineage.available` false and leaves the rest of the verdict standing.

### The pick must not be what the last goal excluded: `--text` and `--out-of`

A goal's `OUT:` clause is the user's decision about what this goal will not
do. On 2026-09-04 the block that closed `jawnomicon ia-preview` recommended
"export currency 646 to 694" — the second item of that goal's own OUT clause,
excluded by the user in the text they had ratified. Nothing caught it: the pick
was free text, so no bead was read back, and no check compared a
recommendation against the exclusion list. The user asked "is that really the
best next goal?" for the second time in the session.

Run the verifier with `--text "<the /goal line>"` and `--out-of <where the
just-closed goal's condition lives>`: a bead whose description carries the
goal text (the epic, usually), a file, or the literal condition. `--out-of`
repeats. When `ic goal list` answers, the most recently closed goal's
`ConditionText` is read as a source automatically; on a host where goals are
not minted into the store, `--out-of` is the only source, so pass it. A pick
that names an item of any OUT clause is **disqualified**; the receipt's
`.out_clause.matched` says which item and which source. If the exclusion has
genuinely lapsed (the blocker landed, the user lifted the hold), pass
`--out-override "<why>"`: the refusal becomes a warning, the reason is on the
receipt, and the block must say it in prose — name the OUT item and why it is
now in. Matching is by words, not exact phrase: every word of the OUT item must
appear in the pick, by shared prefix, and numbers ride free — "family and
kind naming pass" matches "families v31 naming", and "export-currency at
canon 694" matches "export currency 646 to 694". The pick's own OUT clause
is not judged, since a successor restates what it inherits.

### Worktrees read the main checkout's tracker

Both helpers resolve a `.beads` found inside a linked git worktree (`git
worktree add`, `bd worktree create`) to the main checkout. A worktree carries
its own copy of the tracker that nothing syncs, so from inside one the beads a
session created from the main checkout read as "no such bead" and `bd ready`
is whatever was copied at creation — an empty result that is not a fact about
the backlog. Two days of improvised blocks came from exactly that.

### Why this exists, and why provenance did not already cover it

Step 1's receipt answers *did a tracker answer at all*. On 2026-08-14 a block
passed that check and was still wrong: it cited `solwend-w46q` — a real ID, from
a reachable tracker, correctly formed — and recommended continuing it. The epic
had been **CLOSED as "all steps complete" for two weeks**, and the deliverables
it proposed building were already on disk: eight components, a 337-line token
sheet, a `/plan` page. The recommendation was to build what existed.

Provenance asks whether you looked. This asks whether what you cited is still
true. A stale ID and a live one are byte-identical in a block, so the reader
cannot tell them apart either — which is the same argument that put the
provenance receipt here, one level in.

The failure is context-RICH, not context-poor. The longer a session runs, the
more fluently it can name a bead from memory, and the likelier that memory
predates the close. Continuity is what makes it convincing. That is why the
check is mechanical rather than a reminder to be careful: it must not depend on
the judgement of the thing whose judgement is compromised.

### Assertions in the /goal text are claims until verified

The same discipline applies to the prose you draft. On 2026-08-14 a `/goal` also
asserted a "compounding rebase cost" across a PR stack and that its versions
"conflicted"; the stack was strictly linear and the version ladder already
consistent. One command each would have settled it. Anything phrased as a fact
about repo state — *X does not exist*, *these conflict*, *no rebase is needed* —
must either be checked before emission or rewritten as an instruction to check.
A wrong fact in a `/goal` is worse than a missing one: it arrives pre-approved
and the next session builds on it.

### Verification leaves a receipt

`scripts/next-goal-verify.sh` leaves a receipt at
`~/.cache/clavain/next-goal-verify/$CLAUDE_SESSION_ID.json` recording whether
each candidate is still open. No Stop hook reads this receipt (the
`hooks/lib-next-goal-provenance.sh` audit that used to compare it against the
emitted block was removed on 2026-09-28, along with the structural
goal-cadence tier) — running the verify step and honoring its result is on
you, not mechanically enforced.

If bd is unreachable the helper reports `ok: null`, never `true` — an unrun
check is not a passed one, and the block is then required to say the candidates
are unverified.

## Step 4: Degraded path — and which degradation it is

If `READY_JSON` is empty, do not fabricate bead IDs. Build candidates from what
is actually in front of you this session: open TODOs mentioned in conversation,
the natural next phase of the epic just completed, obvious follow-on work
visible in the repo (failing tests, stubbed functions, a CHANGELOG "Unreleased"
item without a corresponding bead). Present 2-3 in the same format with
`/goal <free-text description>` instead of a bead ID.

Then state which degradation produced them. This is not optional garnish — it
is the whole reason the caller can trust or distrust the block:

**`TRACKER_REACHABLE == "false"`** — the block **must** contain the literal
string `no tracker reachable`, followed by the failing root and its reason from
`LOOKUP_FAILURES`. For example:

```
(no tracker reachable — /path/to/project:
no beads database found. Candidates below are improvised from this session,
not ranked from the backlog.)
```

**`TRACKER_REACHABLE == "true"` with zero candidates** — the trackers answered
and there is genuinely nothing ready. Say that instead; it is a real and useful
fact, not a failure:

```
(trackers reachable, nothing ready — candidates below are new work, not
existing beads.)
```

Never emit an improvised block that reads as though it were tracker-ranked. A
reader cannot audit the difference after the fact, which is exactly how five
consecutive goals went out unlinted from this path.

### Provenance is recorded, not mechanically enforced

`scripts/next-goal-candidates.sh` leaves a receipt at
`~/.cache/clavain/next-goal-provenance/$CLAUDE_SESSION_ID.json` recording
whether any tracker answered. No Stop hook reads this receipt (the
`hooks/lib-next-goal-provenance.sh` audit that compared it against the
emitted block was removed on 2026-09-28, along with the structural
goal-cadence tier) — a block that omits the degradation disclosure when it
applies is still wrong, just not mechanically caught. Emit the disclosure
honestly regardless of enforcement: it is the whole reason a reader can trust
the block.

Set `CLAVAIN_PROVENANCE_DISABLE=1` to skip writing the receipt.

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

Keep rationales to one line each — this block closes out the message, it
does not reopen a planning discussion. If the recommended candidate has a
bead ID, the `/goal` line should reference it (e.g. `/goal Continue
sylveste-abcd — <short description>`); if degraded (Step 3), it should be a
self-contained free-text goal description. When the recommendation is a
Remontoire promotion, identify it as coming from the canonical portfolio
backlog in the `/goal` text so the next session does not assume the bead is
stored in the current repository's tracker.

Frame each candidate as a DRAFT CHARTER seed: the recommendation's /goal text
must be lint-clean (`ic goal lint-condition`) and the block should note that
`/clavain:goal-form` turns a candidate into a ratified charter (KD 7).

**Lint-clean is a command you RUN, not a property you assert.** Pipe the
drafted text through `ic goal lint-condition --text="..."` before emitting the
block. Five consecutive goals shipped unlinted from this path because the
requirement read as advice; the shape rules it now checks (ventriloquism,
plan detail, pre-ruled calls) are exactly the defects that got through.

The /goal text follows `docs/guide-goal-shape.md`, including its `WHO'S
WAITING` line — the consumer whose capability changes when this lands, or
`nobody` written out. When the serving axis above answered, that line names the
consumer and the `blocked_by` it waits on and needs no further thought. When
`.serving.status` was `missing`, answer it from the session anyway; `nobody` is
a complete answer and an absent line is not. The lint does not check it.

The rule that bites most often here: you are drafting for the user to paste, so a ruling written in
their voice arrives pre-approved as canon. State open calls as questions and
keep your recommendation in the prose above the block, where it reads as your
recommendation.
