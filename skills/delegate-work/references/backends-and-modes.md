# Delegation Backends, Modes & Telemetry Reference

On-demand prompt templates, backend matrices (`--to`, `--via zaka`, `--class`), verdict rules, and Interspect telemetry snippet for `skills/delegate-work/SKILL.md`.

## Single-Task Role Selection, OODARC Prompt, Reflect Telemetry & Memory

### Role Selection Table

| Category (`CATEGORY`) | Role | Sandbox |
|-----------------------|------|---------|
| `exploration`, `doc-update` | `scout` | `read-only` |
| `implementation`, `test-generation` | `deep-execution` (`routine-execution` only for bounded routine edits) | `workspace-write` |
| `review` | `validation` (add `--producer-identity` from the producer's receipt) | `read-only` |

### Resolving `dispatch.sh`

`$CLAUDE_PLUGIN_ROOT` is not exported to Bash. Resolve `dispatch.sh` with:

```bash
DISPATCH=$(find ~/.claude/plugins/cache -path '*/clavain/*/scripts/dispatch.sh' 2>/dev/null | head -1)
[ -z "$DISPATCH" ] && DISPATCH=$(find ~/projects/Clavain -name dispatch.sh -path '*/scripts/*' 2>/dev/null | head -1)
```

If not found, report failure — do not call `codex` directly.

### Writing the Single-Task Prompt

Save to `/tmp/codex-delegate-$(date +%s).md` and frame as one OODARC **Act** leg (the dispatched agent also receives an Orient briefing when `--inject-docs` is used):
- **Orient:** name the relevant files/conventions and what "done right" looks like for this task class — be specific about file paths.
- **Act:** one clear objective per dispatch; include scoped build/test commands for code changes.
- **Reflect:** end with `VERDICT: CLEAN | NEEDS_ATTENTION` + one-line summary so you can Reflect on the outcome and Compound any lesson.

### Step 5: Interspect Outcome Recording

Record outcomes in the existing Interspect `evidence` table (keeping `source='codex-delegate'` for compatibility with `hooks/auto-stop-actions.sh`; skip silently if DB is missing):

```bash
_db="$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.clavain/interspect/interspect.db"
if command -v sqlite3 &>/dev/null && [ -f "$_db" ]; then
  _ts=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
  _session="${CLAUDE_SESSION_ID:-unknown}"
  _project="$(basename "$(git rev-parse --show-toplevel 2>/dev/null || pwd)")"
  _seq=$(sqlite3 "$_db" "SELECT COALESCE(MAX(seq),0)+1 FROM evidence WHERE session_id='$_session';" 2>/dev/null || echo "1")
  # oodarc_phase tags which leg this evidence is about, so cross-session
  # learning can attribute by leg. The dispatch performed the Act leg.
  _ctx="{\"category\":\"$CATEGORY\",\"role\":\"$ROLE\",\"verdict\":\"$VERDICT\",\"retry_needed\":$RETRY,\"duration_s\":$DURATION,\"oodarc_phase\":\"act\"}"
  sqlite3 "$_db" "INSERT INTO evidence (ts,session_id,seq,source,event,override_reason,context,project) VALUES ('$_ts','$_session',$_seq,'codex-delegate','delegation_outcome','','$_ctx','$_project');" 2>/dev/null || true
fi
```

### Per-Project Memory

Track per-project: which patterns succeed/fail, scope issues, preferred role/sandbox, and build/test commands.

---

## Multi-Task Prerequisites & Wrong `codex` Forms

```bash
command -v codex              # Codex CLI installed (when routing to Codex backend)
[ -f ~/.codex/config.toml ]   # Config exists
git rev-parse --git-dir       # Inside git repo
```

If the required external CLI is unavailable, fall back to `clavain:executing-plans` (Subagent-Driven or Native mode).

**NEVER call `codex` directly.** Common wrong forms:
- `codex --approval-mode full-auto` — flag does not exist (correct: `codex exec --full-auto`)
- `codex --file task.md` — no `--file` flag; use `dispatch.sh --prompt-file`
- Bare `codex "prompt"` — opens interactive mode; always `codex exec "prompt"`

See [cli-reference.md](cli-reference.md) for the full flag reference.

## Executor Class (Phase 1 — Shadow Wiring)

Unenrolled legacy interserve dispatch passes `--to auto --class <class>` so executor routing observes it:
- `interserve-fast` — read-only, administrative, exploration, verification, quick reviews (tasks sent with `--tier fast`)
- `interserve-deep` — implementation, complex reasoning, debates, generative work (`--tier deep`)

Both classes are intentionally unmapped in `config/routing.yaml` (`executor_routing.classes`), falling through to `default: [codex]` with unchanged behavior while appending a shadow row to `~/.clavain/executor-routing-shadow.jsonl` for parity evaluation. Do not map these classes by hand.

## Model Tiers

`--tier fast|deep` reads the `dispatch` section of `config/routing.yaml`, mapping capability slots (`openai_fast`, `openai_frontier`, etc.) to active models and marking forbidden models (`gpt-6.2-astra`, `gpt-6.2-sol`) as `status: forbidden` per `config/fleet-policy.yaml`. Both `ic` and `dispatch.sh` (`--role` and `--tier`, including the no-PyYAML fallback) refuse forbidden seats fail-closed:

| Tier | Policy-compliant target (verify resolved model) | Use for |
|------|------------------------------------------------|---------|
| `fast` | Policy-compliant fast seat (e.g., `gpt-6.1-sol`; never forbidden `gpt-6.2-*`) | Read-only exploration, verification, quick reviews |
| `deep` | Policy-compliant deep seat (e.g., `gpt-6.3-astra`; never forbidden `gpt-6.2-*`) | Implementation, complex reasoning, debates |

For elevated effort: set `CLAVAIN_DISPATCH_PROFILE=interserve` and verify the resolved model is policy-compliant. `--tier` and `-m` are mutually exclusive. Missing `routing.yaml` degrades gracefully.

## Backend Selection (`--to`)

`dispatch.sh --to <codex|kimi>` selects the dispatch backend (`codex` is default):

| Backend | Command built | Use for |
|---------|---------------|---------|
| `codex` (default) | `codex exec -s <sandbox> -C <dir> -o <file> "prompt"` | Primary implementation/exploration — full sandbox, JSONL statusline, verdict pipeline |
| `kimi` | `kimi [-m alias] -p "prompt"` | Second opinions from a different model family (Kimi k3 / kimi-for-coding), cross-checking a Codex result, or when Codex is rate-limited |

**Kimi specifics:**
- **Never** use bare interactive `kimi` or `kimi "prompt"` — non-interactive mode is `kimi -p "prompt"` (`dispatch.sh` builds this; `--prompt-file` inlines the file into `-p`).
- Do **not** add `--auto` or `--yolo` to prompt mode (`kimi` v0.29 rejects `Cannot combine --prompt with --auto`); `kimi -p` is already non-interactive.
- Tiers map to kimi model aliases (`fast` → `kimi-code/kimi-for-coding`, `deep` → `kimi-code/k3`); if missing from `~/.kimi-code/config.toml`, `dispatch.sh` warns and falls back to `default_model`.
- Codex-only options (`-s/--sandbox`, `-i/--image`, codex passthrough flags) are dropped with a warning; `-C` uses `cd`, `-o` tees stdout, and no JSONL statusline updates are emitted.
- Prereqs: `command -v kimi` and `~/.kimi-code/config.toml` (preflighted).

```bash
bash "$DISPATCH" --to kimi --tier deep \
  --prompt-file "$REVIEW_TASK" \
  -C "$PROJECT_DIR" \
  -o "/tmp/kimi-review-$(date +%s).md"
```

## Steerable Sessions (`--via zaka`)

`dispatch.sh --via zaka` spawns a **steerable tmux session** (`zaka spawn` + `zaka steer <session> <prompt>`), prints the session name, and returns immediately (no verdict sidecars, no output file, no waiting). Use for long-running or exploratory work you want to watch, steer, or kill; use one-shot exec for fire-and-forget tasks with verdicts.

- Without `--to`, defaults to `claude-code` adapter; `--to codex|kimi|claude-code` map to the same-named zaka adapters (`zaka agents`).
- `-s`, `-i`, `-o`, `--name`, and codex passthrough flags are dropped with a warning; `-C` becomes `zaka spawn --workdir`, `-m` becomes `--model`.
- Drive afterward with `zaka steer <session> "..."`, `tmux attach -t <session>`, `zaka kill <session>`. Prereqs: `zaka` and `tmux` (preflighted).

```bash
bash "$DISPATCH" --via zaka --to kimi -C "$PROJECT_DIR" "Long-running refactor — I'll steer as you go"
```

## Megaprompt Template & Verdict Overrides

Save to `/tmp/codex-task-$(date +%s).md`. **CRITICAL — Scope test commands:** use `-run TestPattern`, `-short`, `-timeout=60s`. NEVER `go test ./... -v`.

```markdown
Fix the timeout bug in the auth handler.

Files: internal/auth/handler.go, internal/auth/middleware.go

Change timeout from 5s to 30s in handler.go and add retry with exponential backoff.

Build: go build ./internal/auth/...
Test: go test ./internal/auth/... -run TestLogin -short -timeout=60s

When done, report:
VERDICT: CLEAN | NEEDS_ATTENTION [reason]
FILES_CHANGED: [list]
```

**Verdict handling (`cat /tmp/codex-result-*.md.verdict`):**
- `STATUS: pass` → report success.
- `STATUS: warn` + `NEEDS_ATTENTION` → retry once max with a tighter prompt and error context.
- `STATUS: error` or missing `.verdict` → read full output; fall back to [split-mode.md](split-mode.md), direct edit, or skip.
- **Read full output (override verdict)** for: first dispatch in a new session, critical paths (auth/billing/data), or any `warn`/`fail` status.

## Parallel Delegation Classification & Template

| Classification | Executor |
|---------------|----------|
| Independent implementation (clear files + tests) | Delegated worker (`dispatch.sh`) |
| Exploratory/research | Primary orchestrator / Claude subagent |
| Architecture-sensitive | Primary orchestrator / Claude subagent |
| Sequential dependency | Delegated worker (ordered) |

Present the classification table → **AskUserQuestion** (Approve / Edit / Cancel). If two tasks touch the same file, combine into one prompt or run sequentially. Launch all parallel Bash calls **in a single message** (`timeout: 600000` each):

```bash
CLAVAIN_DISPATCH_PROFILE=interserve bash "$DISPATCH" \
  --prompt-file /tmp/task1.md \
  -C "$PROJECT_DIR" \
  --name fix-auth -o /tmp/codex-{name}.md \
  -s workspace-write \
  --to auto --class interserve-deep \
  --tier deep
```

After completion, for each agent: read output → build → run scoped tests → review diff → proportionality check → finish via `clavain:land`.
