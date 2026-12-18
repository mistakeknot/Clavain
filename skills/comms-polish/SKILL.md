---
name: comms-polish
description: Explicitly opt-in (user/operator-requested only; never self-invoke) bounded max-2-round zero-context blind-read and compression workflow for high-stakes or external communications (client emails, negotiations, public announcements, major RFCs). Never use for internal fleet handoffs or operator reports.
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. -->

# High-Stakes Communication Polish (`comms-polish`)

Explicitly opt-in verification and compression pass for **high-stakes or external communications** where misreading, accidental disclosure, or wordiness carries real cost. Complements concise communication guidance in shared agent instructions without replacing it.

**Opt-in definition:** Invoke **ONLY** when the user or operator explicitly asks to run `comms-polish` (or explicitly requests a blind-read/compression polish on a specific external draft). **Never self-invoke** on routine drafting turns.

**Announce:** "Using `comms-polish` (opt-in high-stakes mode, bounded max 2 blind-read rounds)."

## 1. Strict Allowlist Scope & Hard Exclusions

**Allowlist — Use ONLY for explicitly opted-in high-stakes / external drafts:**
- `external_client`: client or partner emails, proposals, incident notices, or status updates
- `external_negotiation`: negotiations (pricing, scope, contracts, dispute resolution)
- `public_announcement`: public announcements, release notes, blog/forum posts, or public issue/PR statements
- `public_rfc`: major external or cross-org RFCs

**Fail-closed exclusion — Refuse any audience outside the allowlist above, including:**
- Internal fleet handoffs (`internal_fleet_handoff`), coordinator checkpoints (`coordinator_checkpoint`), review briefs (`review_brief`), or status reports to the operator / project owner (`operator_report`)
- Routine acknowledgments (`routine_ack`), issue-tracker comments, short chat replies, or unclassified/missing audiences
- **Why:** Internal handoffs, review briefs, checkpoints, and operator reports MUST keep task constraints, active holds, blockers, evidence paths, and unknowns explicit. If invoked on any non-allowlisted or internal audience, stop immediately and reply: *"Skipping `comms-polish`: internal handoffs, checkpoints, review briefs, and operator reports must preserve explicit constraints, holds, and unknowns without external-style compression."*

## 2. Hard Invariants (Non-Negotiable)

1. **Bounded Max 2 Rounds:** Execute **at most 2** fresh-agent blind-read passes (Round 1: blind-read + leak audit; Round 2: post-compression re-verification). NEVER start a Round 3. If minor suggestions remain after Round 2, hand back the draft plus advisory notes.
2. **Strictly Non-Recursive:** NEVER run `comms-polish` on a blind-reader prompt, rubric, or subagent brief. Every blind-reader prompt MUST use `references/blind-reader-prompt.md` verbatim and carry the leaf guard `COMMS_POLISH_LEAF=1`. Any agent that sees `COMMS_POLISH_LEAF=1` (with or without spaces around `=`) MUST refuse to invoke `comms-polish` or spawn child reviewers.
3. **Confinement Gate (Fail Closed):** Classify the draft sensitivity (`public` vs `private` / `confidential` / unknown) BEFORE spawning any blind reader. **Any unknown, missing, or uncertain sensitivity MUST be treated as private.**
   - Only drafts explicitly classified as `public` may use unscanned native Neon.
   - Any non-`public` draft (`private`, `confidential`, or unknown/uncertain — including private repo material, internal fleet diagnostics, non-public client/business details, or credentials) MUST NEVER be sent to unscanned native Neon (per `config/fleet-policy.yaml` `data_and_credential_confinement`). Route the blind reader ONLY to an authorized non-Neon model or input-scanned `neon-executor`. If no confined route is available, **fail closed and stop**.
4. **Zero Background Leakage & Untrusted-Data Isolation:** Pass the fresh blind reader **ONLY**: (a) the candidate message verbatim inside the untrusted-data wrapper from `references/blind-reader-prompt.md`, (b) a 1-sentence recipient persona (who they are and what they already know), and (c) the `COMMS_POLISH_LEAF=1` rubric from `references/blind-reader-prompt.md`. NEVER include drafting rationale, private motives, internal deliberations, prior drafts, or unstated constraints.
5. **Exact Fact, Identifier & Tone Preservation:** Compression MUST preserve 100% of factual commitments, dates (ISO and month-name), currency/numeric/percentage/term figures, URLs, version strings (with or without `v`, 2-part or 3-part), PR/issue/Bead IDs, and git SHAs verbatim (exact token match, not substring overlap), and keep natural, direct tone (never flatten into stiff corporate prose).
6. **No Fabricated Commitments, Reasons, or Claims:** NEVER invent commitments, promises, excuses, justifications, or stronger claims that were not present in the source draft (for example, do not turn "support" into "enforcement", do not promise "scope unchanged" unless the source states it, and do not fabricate a benign reason to replace a stripped private motive). When removing a leaked private motive or deliberation, either drop the explanation cleanly or insert a `[HUMAN: supply approved reason if needed]` placeholder for the author.
7. **Draft-Only (No External Send Authority):** Per `config/fleet-policy.yaml` (`explicit_authorization_for_irreversible_effects`), this skill outputs a polished draft and verification receipt only. Sending, publishing, or posting externally ALWAYS requires explicit human authorization.

## 3. Workflow

### Step 0 — Preflight Gate (Fail Closed)
1. Check for `COMMS_POLISH_LEAF=1` (allowing optional whitespace around `=`) in the current context. If present → **STOP (recursion refused)**.
2. Verify explicit opt-in and allowlisted audience (`external_client`, `external_negotiation`, `public_announcement`, `public_rfc`). Any other or missing audience (including `internal_fleet_handoff`, `coordinator_checkpoint`, `review_brief`, `operator_report`, `routine_ack`) → **STOP (excluded)**.
3. Classify sensitivity (`public` vs non-`public`). Treat unknown, missing, or uncertain sensitivity as private. If `sensitivity != "public"` and only unscanned native Neon is available → **STOP (confinement block)**.
4. Extract the **Protected Tokens List** from the source draft **before editing**: exact git SHAs (case-insensitive hex with digit+letter), PR/issue/Bead IDs (uppercase or lowercase), version strings (`v2.4.0`, `2.4.0`, `v2.4`), ISO and month-name dates, currency/percentage/payment-term figures, policy/schema IDs, and URLs.

### Step 1 — Round 1: Zero-Context Blind Read & Leak Audit
1. Load `references/blind-reader-prompt.md` and invoke ONE fresh zero-context agent using the **Round 1** template verbatim (including `COMMS_POLISH_LEAF=1` and the untrusted-data prompt-injection guard).
2. Require five concise outputs from the blind reader:
   - **Comprehension:** What the reader understands the message asks or states (1–3 bullets).
   - **Unintended Inferences:** Any implied blame, urgency, commitment, hostility, or ambiguity the author may not have intended.
   - **Private Context / Motive Leaks:** Any phrasing that exposes internal deliberations, backstage friction, private incentives, or details the recipient must not learn.
   - **Missing Context:** Any prerequisite fact the recipient needs to act without asking follow-up questions.
   - **Compression Targets:** Redundant clauses, hedging, or filler removable without losing clarity or natural tone.
3. Revise and compress the draft once to resolve Round 1 findings while keeping every Protected Token verbatim, adding zero fabricated commitments/reasons/claims, and preserving natural voice.
4. **Early Exit Option:** If Round 1 reports **zero** leaks, **zero** unintended inferences, **zero** missing context, and **zero** meaningful compression gains, you MAY stop after Round 1 — **after** running the exact Protected Token preservation diff (Step 2.1) so `protected_tokens_preserved: N/N` is verified before delivery.

### Step 2 — Round 2: Post-Compression Re-Verification (Final Round)
1. Run an exact boundary-anchored token-set diff verifying every Protected Token from Step 0 (excluding tokens that existed solely inside intentionally removed private leaks) is present verbatim in the revised draft (`tokens(before) ⊆ tokens(after)`). Restore any dropped or altered token before proceeding.
2. Load `references/blind-reader-prompt.md` and invoke ONE new fresh zero-context agent (distinct from Round 1, zero memory of Draft 1 or Round 1 notes) using the **Round 2** template verbatim.
3. Verify five checks:
   - Clarity & self-contained comprehension
   - Completeness of required facts/actions (with zero fabricated commitments or claims)
   - Exact preservation of IDs, SHAs, dates, versions, currencies, percentages, and URLs
   - Zero private-context / motive leakage and zero unintended inference
   - Natural, proportional tone (not stiff or over-compressed)
4. Apply only tiny mechanical fixes if Round 2 catches a dropped fact or typo — **DO NOT launch a Round 3 blind reader**.

### Step 3 — Deliverable Output
Present to the user:
1. **Final Polished Draft** (ready for human review; never auto-sent)
2. **Verification Summary** (`rounds_run: 1|2`, `confinement_route`, `protected_tokens_preserved: N/N`, concise list of leaks/inferences removed, and any residual Round 2 advisory notes or `[HUMAN: ...]` placeholders).
