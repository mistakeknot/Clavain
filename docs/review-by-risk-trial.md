# Review by risk: two-week trial

Window: two weeks starting on the actual merge date in America/Los_Angeles.
The merge step sets the single `reasoning.review_policy.merge_day` config value
to that Pacific calendar date (`YYYY-MM-DD`). It is null until then, which keeps
full review active. The last day is derived as `merge_day + 13 days`, inclusive;
on day 14 the trial expires. No separately maintained end date is needed.
The policy lives in
`config/routing.yaml` under `reasoning.review_policy`; the decision helper is
`scripts/review_policy.py` and the round limit is enforced in
`scripts/review-round-limit.py` (called by `scripts/dispatch.sh` before any
review seat starts).

| Change class | Review |
|---|---|
| doc-only, when every path is a named safe path | none; the author's check, tests and CI carry it |
| routine: all paths and file modes outside the protected deny-list | one independent review at the exact head; a second requires a high-severity finding |
| protected: keep-list paths, tests, harnesses, protected file modes or incomplete evidence | full review with the 3+1 cap |

The protected deny-list supersedes the two-file allow-list under bead
mk-3uyp.14.9. It covers sensitive paths such as credentials, gates and
instructions, as well as symlinks, submodules and executable file modes.
Full review applies outside the original trial window ending December 8,
2026 PST.

Packaged PR receipts include the complete Git path list and mode risk. Freeze
the first passing head and send it to the registrar once its other gates pass.
File non-blocking findings as follow-up beads. Instruction PRs go to the repository owner for
merge. The receipt and handoff rules apply after the trial.

## Roll back

- Set `enabled: false` in `review_policy` (one line), or revert the commit that added the block.
- Export `CLAVAIN_REVIEW_POLICY=off` for a single dispatch.
- Do nothing: 14 days after `merge_day` the policy reports `full` for every change.

## Measure

`scripts/review-trial-report.py` reads review receipts, `agent-cli outcomes` and `gh`, and writes one JSON
report per window on the same definitions (rounds per change, findings that changed code per round, review
tokens as a share of tokens, reverts and fix PRs within 7 days of merge).

Read the start date from `reasoning.review_policy.merge_day`; derive the last day
by adding 13 days. Pass those dates as `--since` and `--until` to
`scripts/review-trial-report.py --label trial --out trial.json` on the last day
(Pacific). The token window counts back from the day it runs, so a later first
run shifts it off the trial. Take a matching two-week baseline immediately before
that start date. Compare with `--compare baseline.json trial.json`.

Merges in the final week lack seven follow-up days at the first report. They stay
`merged_follow_up_incomplete` and outside the escape rate. Run again eight days
after the last day with the same `--since` and `--until`, plus
`--tokens-from trial.json --out trial-final.json`, to retain the original token share.

Run `git diff --no-relative --no-ext-diff --no-textconv --no-renames --ignore-submodules=none --raw -z BASE HEAD | python3 scripts/review_policy.py decide --raw`. The helper reads the raw diff, because a rename hides its old path
(a protected file renamed to a `.md` name would otherwise look like a doc). A path it cannot trust
(backslash, absolute, `.` or `..` segment, control character) is keep-list. An incomplete or invalid
`review_policy` block means no trial: full review. The trial date can only come from the clock, read in
Pacific time (America/Los_Angeles); if that zone cannot be read there is no trial.
Limits: receipts before plugin 0.6.334 carry no `changed_paths` or findings, so they report as `no-paths`
and cannot be split by class; "findings that changed code" is a proxy (a later round ran on a new head); the
token share covers dispatch-recorded roles on closed beads only.
