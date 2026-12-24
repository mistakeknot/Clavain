---
name: distill
description: Synthesize accumulated docs into categorized solutions and generate missing SKILL-compact.md files
argument-hint: "[--mode interactive|batch] [--scope compound|reflect|research|skills|all]"
disable-model-invocation: true
---

# Knowledge Distillation

<input_args> #$ARGUMENTS </input_args>

- `--mode`: `interactive` (default, guided with approvals) or `batch` (automated, gate at end)
- `--scope`: `compound` | `research` | `skills` | `all` (default)

## Phase 1: Discovery

```bash
echo "Compound/reflect docs: $(grep -rL 'synthesized_into' docs/solutions/ --include='*.md' | wc -l)"
echo "Research docs: $(find docs/research -name '*.md' | wc -l)"
echo "Skills without compact: $(for d in os/clavain/skills/*/; do [ ! -f "${d}SKILL-compact.md" ] && [ -f "${d}SKILL.md" ] && echo "$d"; done | wc -l)"
```

Candidates: solutions docs lacking `synthesized_into` AND created >7 days ago; research docs sharing topics with existing solutions; SKILL.md files without companion SKILL-compact.md.

In interactive mode: ask which categories to proceed with.

## Phase 2: Clustering (compound/research)

1. Extract keywords from title, tags, first 5 lines
2. Grep for docs sharing 2+ keywords
3. Present clusters:
   ```
   Cluster 1: "Plugin Loading" (3 docs)
     - docs/solutions/integration-issues/plugin-loading-failures-interverse-20260215.md
     - docs/solutions/patterns/plugin-validation-errors-20260222.md
     - docs/solutions/integration-issues/synthesis-plugin-cache-session-lifecycle.md
   ```
4. Interactive: approve/edit clusters. Batch: proceed on clusters with 2+ docs.

## Phase 3: Synthesis (compound/research)

Every spawn names a model — execution `model: sonnet`, validation `model: opus`, frontier-in-the-loop `model: inherit` (routing doctrine, commands/model-routing.md). Unpinned spawns inherit the session model.

For each approved cluster:
1. `Task(subagent_type="pollard:synthesize-documents", model="haiku")` with the cluster contents, the approved cluster topic, and the paths of existing `docs/solutions/` entries with overlapping tags (for deduplication)
2. Interactive: per-doc approval. Batch: collect all, batch approval.
3. Write to `docs/solutions/[category]/`
4. Update source frontmatter: `synthesized_into: [new doc path]`

## Phase 4: SKILL Compact Generation (skills)

For each SKILL.md lacking companion SKILL-compact.md:
1. Read SKILL.md. Skip if <60 lines.
2. Generate compact: keep core steps + key rules + quick commands; remove examples/edge cases/detail; add footer `*For [details removed], read SKILL.md.*`; target 30-60 lines (70-85% reduction)
3. Write to `[skill-dir]/SKILL-compact.md`
4. Interactive: present each for approval.

## Phase 5: Summary + Commit

```
=== Distillation Complete ===
Synthesized: N clusters → N new docs/solutions/ entries
Archived: N source docs marked with synthesized_into
Compacted: N new SKILL-compact.md files
```

Batch mode: present all changes for final approval before committing.

```bash
git add docs/solutions/ os/clavain/skills/*/SKILL-compact.md
git commit -m "docs: distill accumulated knowledge into solutions and compact skills"
```
