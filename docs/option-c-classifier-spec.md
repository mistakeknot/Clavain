# Option C Mechanical `git diff` Verification Classifier & YAML Policy Loader — Implementation Spec

**Version:** 1.0 (Draft for Clavain Implementation)  
**Date:** 2026-12-18  
**Authoritative Policy:** [fleet-policy.yaml](fleet-policy.yaml) v1.1 (`Q15907`, SHA-256 `69d0fd05…`)  
**Target Owner:** `Clavain | coordinator` (queue behind `CLAV-397` / `mk-j5qbh`)  
**Satisfies:** Hard Invariant #2 (Option C mechanically path-gated 2-tier verification) & Hard Invariant #7 (human-owned enforcers)

---

## 1. Outcome

Make [fleet-policy.yaml](fleet-policy.yaml) v1.1 executable inside Clavain so two core controls run directly from versioned YAML instead of scattered prose Q-rulings:

1. **Mechanical Tier Classifier (`clavain-verify-tier` / library helper):** Given a `base_sha` and `head_sha` (or staged/PR diff), deterministically classify the change as **`TIER_1`** (mandatory independent cross-lab review + single-use admission) or **`TIER_2`** (isolated automated verification only), failing closed to **`TIER_1`** on any ambiguity, symlink/mode trick, submodule change, or unreadable file.
2. **YAML Reserve & Policy Loader:** Load `review_reserves` (`Q15898` points-out-of-300, `Q15901` Codex rules), `verification_tiers`, and `hard_invariants` directly from the ratified `fleet-policy.yaml` path, rejecting unsigned/missing/schema-invalid policy files (fail closed).

---

## 2. Classification Contract (Fail-Closed, Zero Author Self-Classification)

Inputs:
- `repo_dir`: target git repository
- `base_ref` & `head_ref`: exact 40-char commit SHAs (never mutable branch names without pinning)
- `policy_path`: path to ratified `fleet-policy.yaml` (must verify schema_version `>= 1.1` and `status == "ratified"`)

### Step-by-Step Mechanical Rules (Hardened v1.1 after Opus 5.5 R1 Review)

1. **Zero author overrides & strict repo root:** Accept **no** `--tier`, `--low-risk`, commit-message tag, or PR label override. Verify `repo_dir` equals `git rev-parse --show-toplevel` (with `GIT_CEILING_DIRECTORIES` isolated). Disable replacement refs (`--no-replace-objects`) and ignore submodule skip configs (`-c diff.ignoreSubmodules=none`). Run with isolated Python (`-I`) and optional `--expected-policy-sha256` pin; validate all policy numeric bounds and all 7 hard invariant IDs.
2. **Immediate `TIER_1` triggers (fail closed if ANY changed path matches):**
   - Any **mode change** (`100644 → 100755`, symlink `120000`, gitlink/submodule `160000`), **missing blob**, **empty diff** (`exit 2`), or **non-ASCII path** (blocks homoglyphs / zero-width spoofing).
   - Any **policy / instruction / agent-behavior path** (including targets of unchanged symlinks in base/head trees and local relative doc links/imports referenced by `AGENTS*.md`/`CLAUDE*.md`/`GEMINI*.md`):
     - `AGENTS*.md`, `CLAUDE*.md`, `GEMINI*.md`, `SKILL.md`, `llms*.txt` (anywhere in repo)
     - `.claude/`, `.codex/`, `.gemini/`, `.t3/`, `.agent/`, `.agents/`, `.cursor/`, `.windsurf/`, `commands/`, `agents/`, `workflows/`, `prompts/`, `skills/`, `rules/`, `hooks/`
     - `fleet-policy*.yaml/.yml`, `policy-v*/`, `gates.json`, `docs/plans/**` (standing procedure/policy docs)
   - Any **CI / build / deploy / package / schema / security / enforcer path**:
     - `.github/`, `ci/`, `Makefile`, `CMakeLists.txt`, `Dockerfile*`, `docker-compose*`, `*.sh`, `*.bash`, `*.zsh`, `*.ps1`, `*.service`, `*.timer`
     - `package.json`, `pnpm-lock.yaml`, `go.mod`, `go.sum`, `Cargo.toml`, `pyproject.toml`, `requirements*`, `constraints*`, `runtime.txt`, `.gitattributes`, `pytest.ini`, `conftest.py`
     - `*schema*`, `migrations/`, `*.sql`, `*auth*`, `*sandbox*`, `*confinement*`, `*enforcer*`, `*guard*`, `*review-round-limit*`, `*review_round_limit*`, `*hethor*`, `*admission*`, `*verify_tier*`, `*verify-tier*`, `*review_gate*`, `*review-gate*`
   - Any **executable or production source code** not strictly inside the `TIER_2` allowlist below.
3. **`TIER_2` Allowlist (ALL changed paths must match one of these two classes — NEVER mixed, and `head_sha` must descend from `base_sha`):**
   - **Class A — Pure non-instruction documentation (strict allowlist):**
     - Regular file mode `100644`, ASCII path only, extension strictly in `{.md, .rst, .png, .jpg, .webp}` (no `.txt` and no scriptable `.svg`), **AND**
     - Path is either a root doc (`README.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `LICENSE.md`) or under `docs/**`, **AND**
     - Does **not** match any `TIER_1` instruction/policy/plans path (including `AGENT.md`, `WARP.md`, `QWEN.md`, `CRUSH.md`, `.clinerules/`, `.kiro/`), is not a symlink target of any instruction/policy path, and is not reachable recursively (via `@path`, inline/reference markdown links, or HTML `href`/`src`, matched case-insensitively) from any instruction root (`AGENTS*`, `CLAUDE*`, `GEMINI*`, `SKILL.md`, `.claude/**`, `commands/**`, `agents/**`, `workflows/**`, `prompts/**`, `skills/**`, `rules/**`, `hooks/**`) in base or head.
   - **Class B — Pure NEW test or static data fixture additions with verified-unchanged production hashes (strict allowlist, `status == 'A'` only):**
     - Every changed path is a **new file addition (`A`)** only (never `M` edit or `D` delete) with regular file mode `100644`, ASCII path, no dotfiles, and no `__mocks__/` segment, **AND**
     - Either lives under `tests/`, `test/`, or `__tests__/` with basename strictly matching a pure test-file pattern (`test_*.py`, `*_test.py`, `*_test.go`, `*.test.ts`, `*.spec.ts`, `*.test.tsx`, `*.spec.tsx`, `*.test.js`, `*.spec.js`, `*.test.jsx`, `*.spec.jsx`) — rejecting ALL config, harness, or helper modules (`tox.ini`, `.pytest.ini`, `pytest.toml`, `mod.py`, `conftest.py`, `sitecustomize.py`, `noxfile.py`, `jest.config.js`, `tsconfig.json`, `BUILD.bazel`) — OR lives under `fixtures/` or `testdata/` with a strictly static non-executable data extension (`{.json, .csv, .md, .xml, .png, .jpg, .webp, .golden, .snap}`), **AND**
     - Does not match any enforcer/security marker, and mechanical verification confirms **zero** non-test/non-fixture files changed (`prod_hashes_unchanged == true`).
4. **Hard Invariant #7 Self-Protection Check:**
   - Any PR touching `fleet-policy*`, `policy-v*/`, `gates.json`, `ci/fleet/**`, `AGENTS*.md`, `CLAUDE*.md`, `GEMINI*.md`, `clavain_verify_tier*`, `clavain_review_gate*`, `review_round_limit*` / `review-round-limit*`, `hethor*`, `*admission*`, `*enforcer*`, or **an enforcer script** is tagged **`HUMAN_ENFORCER_CHANGE = true`**: a human merges it, not an agent.
   - In Clavain (recognized by its first commit), the enforcer scripts are the files named in `_GUARDS` in `scripts/clavain_verify_tier.py`: those that decide whether a review is required or counts, which model, effort or account may run, or what is approved, and the sources of policy and agent instructions. Files that Python would import in place of a module a guard uses (such as `scripts/fnmatch.py`, or `yaml.py` at the repository root) count too. Other files under `scripts/**` stay `TIER_1`, so they need independent review, but an agent may merge them. Any other repository keeps the wider rule: every `scripts/**` change needs a human merge.
   - `config/not-guards.json` gives a reason for every other file under `scripts/`, `hooks/`, `config/` and `cmd/`, apart from tests. `tests/structural/test_verify_tier_guards.py` fails on a file in neither list. The test checks that a label exists, not that it is right: the independent reviewer must check each new label, and must check whether a change adds a guard's work to a file labelled as something else.

---

## 3. Machine-Readable Output Schema (JSON)

```json
{
  "schema_version": "1.0",
  "policy_version": "1.1",
  "policy_sha256": "<sha256>",
  "base_sha": "<40-char>",
  "head_sha": "<40-char>",
  "tier": "TIER_1",
  "human_enforcer_change": false,
  "prod_hashes_unchanged": false,
  "reasons": [
    "matched_tier_1_rule:agents_policy_and_prompt_instructions (AGENTS.md)"
  ],
  "files_inspected": 4,
  "tier_2_eligible_files": 3,
  "tier_1_trigger_files": ["AGENTS.md"]
}
```

---

## 4. Required Acceptance Tests (Independent Adversarial Matrix)

Before cross-lab review admission, the isolated test suite must prove **all 12 cases**:
1. Pure `docs/guide.md` edit → `TIER_2` (`prod_hashes_unchanged: true`).
2. Edit to `AGENTS.md` or `subdir/AGENTS.md` or `prompts/system.md` → **`TIER_1`** (never classified as doc!).
3. Edit to `policy-v1.1/fleet-policy.yaml` → **`TIER_1` + `human_enforcer_change: true`**.
4. Pure `tests/test_foo.py` addition with unchanged production tree → `TIER_2` (`prod_hashes_unchanged: true`).
5. `tests/test_foo.py` + 1-line edit in `src/foo.py` → **`TIER_1`** (`prod_hashes_unchanged: false`).
6. Symlink added at `docs/link.md` pointing outside docs (`mode 120000`) → **`TIER_1`**.
7. Executable bit set on `docs/notes.md` (`mode 100755`) → **`TIER_1`**.
8. Rename trick (`mv src/auth.py docs/auth.md`) → **`TIER_1`** (old path triggers Tier 1!).
9. Submodule gitlink bump (`mode 160000`) → **`TIER_1`**.
10. Edit to `scripts/clavain-verify-tier.py` (enforcer itself) → **`TIER_1` + `human_enforcer_change: true`**.
11. Unratified/draft or malformed `fleet-policy.yaml` → **fail closed** (non-zero exit + `TIER_1`).
12. Mixed CI change (`.github/workflows/ci.yml` or `ci/fleet/...`) → **`TIER_1`**.

---

## 5. Rollout Gate (No Premature Expansion)

- **Phase 1 (immediate after review):** Run `clavain-verify-tier` in **shadow + enforcement mode** for `TIER_2` docs/tests allowlist while keeping all executable code strictly `TIER_1`.
- **Phase 2 (future, gated by `Q15907`):** Expanding `TIER_2` to any low-risk executable code PR remains forbidden until live `Alephspect` defect-escape tracking runs with prospective zero-escape-regression evidence and a new human-merged policy PR.
