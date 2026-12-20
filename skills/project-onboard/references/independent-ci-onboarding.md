# Independent CI Onboarding Reference

Reproducible checklist for onboarding a repository to independently scheduled CI automation without ambient host state or premature trigger cutover.

## 1. Bind by Immutable Repository ID

- Identify every repository by its **immutable forge repository ID** (for example, the numeric repository ID from the hosting API), never by a mutable local directory name, repository slug, or `git remote` alias.
- Record the immutable ID alongside `owner/repo` in onboarding metadata so renames or transfers cannot silently orphan or misroute CI checks.
- If the fleet registry or onboarding service is unreachable or unauthenticated, report an explicit prerequisite failure — never mark the repository as onboarded or migrated.

## 2. Reproducible Baseline Checks from Declared Manifests

- Derive build, lint, static-analysis, and test commands from documented project commands and declared manifests/lockfiles (`pyproject.toml`, `package.json`, `go.mod`, `Cargo.toml`, `Makefile`).
- Execute checks in a clean isolated environment provisioned solely from declared project dependencies:
  - Never rely on ambient user-site packages (for example, isolate Python via `python3 -I` or a fresh project virtualenv), global host tools, or cached mutable fixtures from prior runs.
  - Pin toolchains and lockfiles so any fresh isolated guest reproduces the same result at the same commit.
- Never add a vendor-coupled CI runner dependency for Linux checks; preserve required macOS/Windows jobs, production destinations, signing trust, and human review/publication approvals.

## 3. Two Fresh-Guest Passes at the Exact Same Commit SHA

- Before disabling legacy triggers or marking a workflow class transferred, require **two** independent successful executions of every required check in **fresh isolated guests** at the **exact same commit SHA**.
- A retry after a fix commit — or passes at different commit SHAs — **does not count**; any new commit resets the pass count to zero for that workflow class.
- Complete real canary evidence for release, AI-automation, or deployment classes before transferring their triggers. Disable only the verified class's former triggers; keep blocked migrations open.

## 4. Preserve Results and Evidence Even If Cleanup Fails

- Persist check verdicts, commit SHA, command logs, exit codes, and test summary counts to a durable evidence path **before** post-run scratch cleanup.
- Treat cleanup as best-effort: if scratch teardown or guest cleanup fails, times out, or is refused, **preserve all CI/test results and evidence intact** and report cleanup failure separately without discarding the verification record.

## 5. Explicit Doc-Only Disposition & No Weakened Tests

- For documentation-only repositories with no executable checks, record an explicit **doc-only (`no-applicable-automation`) disposition** instead of hollow green placeholders or silent omission.
- **Never weaken tests to get green:** do not delete assertions, skip failing cases, or replace verification with synthetic green status.
- Registration creates a **review proposal**, not execution or merge authority; keep rollback safe by stopping new scheduling and restoring compatible prior triggers while retaining queued evidence.
