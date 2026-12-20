# Defect & Security-Boundary Test Patterns

Load on demand when writing tests (`aleph-tdd`) or auditing a diff (`code-review-discipline`) across high-risk defect classes.

## 1. Logic Bugs & Spec Drift

- **Clause-to-line traceability:** Trace every acceptance clause and metric definition to a code line and test assertion before declaring done; expose silent defaults early.
- **Boundary & fallback tests:** Cover off-by-one, N+1, overflow, empty/single/max boundaries, and fallback paths — not only the happy path.
- **Exhaustive variant enumeration:** When adding a status, enum, or union variant, enumerate every `match`/`switch` site across the codebase and test handling at each site.
- **Measured numeric bars:** Derive thresholds, budgets, and timeouts from measured baselines rather than arbitrary guesses, recording the measurement basis with the test.

## 2. Security & Access Boundaries

- **Table-driven boundary tests:** Start from one known-allowed request, mutate **one condition per case**, and assert fail-closed refusal *before* reading protected data or mutating state:
  - Caller, role, or tenant identity mismatch.
  - Path traversal, extra path components, and symlink escapes — test both a final-component and a parent-directory symlink (`O_NOFOLLOW` on *every* path component, or `openat2` with `RESOLVE_BENEATH`/`RESOLVE_NO_SYMLINKS`; `O_NOFOLLOW` on the full path checks only the last component).
  - Header/token parsing: accept only legal HTTP-grammar whitespace (space/tab) and reject whitespace outside HTTP grammar (NBSP `\u00a0`, non-ASCII, control characters) as well as unpermitted quoted or valued header forms.
- **Scrub before truncation:** Scrub secrets from full unclipped strings *before* length truncation so clipping cannot split patterns or leak partial credentials.
- **Audit raw-error surfaces:** Check every raw-error return surface (HTTP responses, CLI stderr, logs, serialized exceptions) so internal failures never leak secrets or protected paths.
- **Read-only admin views stay read-only:** Assert admin/inspection read-only views never create directories, write files, or call `chmod`.
- **Implicit executables in read-only Git wrappers:** Account for and disable/isolate executables that read-only `git` wrappers can invoke (hooks, smudge/clean filters, `core.fsmonitor`, diff/textconv drivers).
- **Mandatory security-scan guardrail:** Any missing, failed, timed-out, or partial security scan is **`INCOMPLETE`**, never **`PASS`**. Run scans static/local by default (active testing requires a named target and explicit owner authorization); never emit secret values in logs, diffs, or PRs.

## 3. Shared State & Concurrency

- **Two-surface race tests:** Use deferred promises or controlled barriers so the older operation finishes *last*. Assert after a settle window that the latest allowed state persists and refused operations leave zero durable side effects.
- **Request/run-ID binding:** Bind async completions to a request/run ID (or generation token) and drop stale completions on arrival.
- **Enumerate every writer:** When adding a guard or invariant to a record, enumerate *every* writer of that record and verify none bypasses the guard.
- **Fence in-flight uploads before sweeping:** Fence or drain in-flight uploads/writes before sweeping reservations or temp blobs so cleanup cannot race with active commits.

## 4. Docs Claims, Missing Tests & Data Contracts

- **Executable proof for docs claims:** Every documented flag, command, env var, and path has an executable test or proof; fix or remove drift.
- **Schema & serialization contracts:** Cover unknown fields, missing required fields, and empty/null values across JSON/YAML/wire boundaries.

## 5. Money, Quota & Spend Boundaries

- **Arithmetic & limit edges:** Test zero, negative, ceiling, just-over-ceiling, and overflow amounts (including unit/currency rounding).
- **Idempotency & fail-closed spend gates:** Verify idempotency keys prevent double-charging on retries, and assert fail-closed refusal when spend or quota limits are hit or unreadable.

## 6. Failure Paths & Input Ranges

- **Open-time and iteration-time I/O fixtures:** Build unreadable-input fixtures covering both open errors (missing, `EACCES`, directory path) and iteration-time I/O errors (mid-read failure, truncated stream, bad encoding).
- **State-machine validators:** Test required fields, forbidden fields per state, invalid transitions, and premature terminal phases.
- **Fail on empty targets & propagate writes:** Fail verification on empty or missing targets (no vacuous passes) and propagate write/flush/close failures instead of swallowing them.
