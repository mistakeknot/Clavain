# Orchestration timing

Bead mk-3uyp.14.8 calls for a seven-day measurement of build, review, seat or quota wait, and operator wait. Run `scripts/orchestration-timing.py` from a checkout. Use a private ledger on the reporting host throughout the window.

- Start an observed stage with `python3 "$capture" --events "$ledger" begin "$bead" build`. Save the printed interval ID and use `python3 "$capture" --events "$ledger" end "$interval"` when the stage ends. Add `--pr "$pr"` at the start if a PR exists. Use `review` for local reviews. The report also reads dispatch runs with a structured review verdict.
- Start `seat_or_quota_wait` when work is observed waiting for capacity. End it when capacity is available or the wait is abandoned. A quota error by itself supplies no wait duration.
- Link an operator decision with `python3 "$capture" --events "$ledger" link-card "$bead" "$decision"`. Use the exact decision ID for the generation. Add `--pr "$pr"` where applicable. The report reads the original filing and actual pick timestamps from Citadel. For a direct request outside Citadel, capture explicit `mk_wait` boundaries.
- Use `python3 "$capture" --events "$ledger" observe-pr "$pr" --head "$head" --user-visible yes` (or `no`) to record the author's assessment of whether a user can see the change. Repeat after a head change. Capture the GitHub merger with `observe-pr "$pr"` after merge. GitHub supplies the merge actor's identity. It does not establish how that actor initiated the merge.

Here `capture` is the path to the script and `pr` is `OWNER/REPO#NUMBER`. Dispatch intervals include dispatch overhead. Linking a dispatch interval to a PR requires matching the attempt and head in both receipts. Same-stage observations are unioned. Conflicts between different stages and gaps contribute unknown time. Intervals are clipped to the bead or PR lifetime. A missing interval endpoint contributes no duration.

## Day-seven coverage check

Set `window_start` and `window_end` to timezone-aware timestamps seven days apart. Set `export_start` earlier than the reporting start and `export_end` later than the reporting end. From the canonical Beads hub, export the full closed cohort and run the report.

```bash
bd list --status closed --closed-after "$export_start" --closed-before "$export_end" --limit 0 --json > "$closed_export"
python3 "$capture" --events "$ledger" report \
  --closed "$closed_export" --start "$window_start" --end "$window_end" \
  --home-db "$citadel_database" --dispatch "$dispatch_ledger" --reviews "$review_receipts" \
  > "$timing_report"
```

Keep the source exports and report together. The check uses the half-open interval `[start, end)` and includes every closed bead in it regardless of whether there is any timing evidence. Exit 0 means at least 90% of a nonempty cohort has a fully observed split. Exit 1 means the cohort is empty or coverage is below 90%. Exit 2 means the check could not read or interpret an input. A missing duration is JSON null. An absent stage counts as zero only for a fully observed lifetime. The output includes exact denominators, cards filed or picked in the window, and missing attributes for observed merged PRs. Compare the observed PR list and card decisions against their inventories before making a fleet-wide coverage claim.
