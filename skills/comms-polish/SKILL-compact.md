# `comms-polish` (Compact)

Explicitly opt-in polish (**user/operator-requested only; never self-invoke**) for **high-stakes/external** messages (`external_client`, `external_negotiation`, `public_announcement`, `public_rfc`).

## Hard Rules (Stop & Read Full `SKILL.md` if Uncertain)
1. **Allowlist Scope & Hard Exclusions (Fail Closed):** Run ONLY on allowlisted external/high-stakes audiences. Refuse any other or missing audience — including internal fleet handoffs, coordinator checkpoints, review briefs, operator status reports, routine acknowledgments, and issue comments (constraints, holds, and unknowns must stay explicit).
2. **Strictly Non-Recursive:** Refuse immediately if `COMMS_POLISH_LEAF=1` (with or without spaces around `=`) is present; never polish a blind-reader prompt.
3. **Confinement Gate (Fail Closed):** Classify `public` vs non-`public`; treat unknown/missing/uncertain sensitivity as private. NEVER send non-`public` (`private`/`confidential`/unknown) drafts to unscanned native Neon (`config/fleet-policy.yaml` `data_and_credential_confinement`); require authorized non-Neon or input-scanned `neon-executor`, else fail closed.
4. **Pre-Edit Protected Tokens & No Fabrication:** Extract Protected Tokens (git SHAs, PR/issue/Bead IDs, versions, dates, currencies/percentages/terms, URLs) **before editing**. Never invent commitments, reasons, or stronger claims not in the source (when removing a leaked motive, drop it cleanly or leave a `[HUMAN: ...]` placeholder).
5. **Max 2 Rounds Hard Cap (Use `references/blind-reader-prompt.md` Verbatim):**
   - **Round 1:** Load `references/blind-reader-prompt.md` and run the Round 1 template verbatim on a fresh zero-context reader (draft + 1-sentence persona + `COMMS_POLISH_LEAF=1` + untrusted-data guard; zero background/motives). Revise & compress once. (May stop early if Round 1 is clean, after running the exact Protected Token diff.)
   - **Round 2 (Final):** Run exact token-set check (`tokens(before) ⊆ tokens(after)`) verifying every Protected Token survived verbatim. Load `references/blind-reader-prompt.md` and run the Round 2 template verbatim on a new fresh zero-context reader checking clarity, completeness, exact IDs/SHAs, zero leakage, zero fabrication, and natural tone. **NEVER run Round 3.**
6. **Draft-Only:** Output final draft + verification summary (`rounds_run`, `confinement_route`, `protected_tokens_preserved: N/N`, residual notes). Never auto-send or publish externally without explicit human authorization (`config/fleet-policy.yaml` `explicit_authorization_for_irreversible_effects`).
