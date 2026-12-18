---
name: land
description: Run the unified land workflow (trunk-land, quick-ship, or pr-full-stop)
argument-hint: "[change set, PR, branch, or mode: trunk-land | quick-ship | pr-full-stop]"
allowed-tools: Skill(land)
disable-model-invocation: true
---

Invoke the `land` skill for: $ARGUMENTS

**After the skill pushes to the base branch**, register the landed artifact (skip it for a PR, kept branch, local commit or discard):
```bash
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "landed" "$(git rev-parse HEAD)" 2>/dev/null || true
```
