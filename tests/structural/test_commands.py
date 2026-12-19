"""Tests for command markdown files."""

import re
from pathlib import Path

import pytest

from helpers import parse_frontmatter as _parse_frontmatter


def _get_command_files():
    """Get all command .md files at collection time."""
    commands_dir = Path(__file__).resolve().parent.parent.parent / "commands"
    return sorted(commands_dir.glob("*.md"))


COMMAND_FILES = _get_command_files()


def test_prototype_is_discoverable_and_wayfind_links_to_it(project_root, plugin_json):
    """Prototype tickets have a registered build command users can find."""
    assert "./commands/prototype.md" in plugin_json["commands"]
    assert (project_root / "commands/prototype.md").is_file()
    assert "/prototype" in (project_root / "README.md").read_text()
    for name in ("clavain-help", "wayfind"):
        assert "/clavain:prototype" in (
            project_root / "commands" / f"{name}.md"
        ).read_text()


def test_command_count(commands_dir, plugin_json):
    """Command count on filesystem matches plugin.json manifest."""
    files = sorted(commands_dir.glob("*.md"))
    expected = len(plugin_json.get("commands", []))
    assert len(files) == expected, (
        f"plugin.json lists {expected} commands, filesystem has {len(files)}: {[f.stem for f in files]}"
    )


@pytest.mark.parametrize("cmd_file", COMMAND_FILES, ids=lambda p: p.stem)
def test_command_has_frontmatter(cmd_file):
    """Each command .md has YAML frontmatter."""
    fm, _ = _parse_frontmatter(cmd_file)
    assert fm is not None, f"{cmd_file.name} is missing YAML frontmatter"


@pytest.mark.parametrize("cmd_file", COMMAND_FILES, ids=lambda p: p.stem)
def test_command_frontmatter_required_fields(cmd_file):
    """Frontmatter has 'name' and 'description'."""
    fm, _ = _parse_frontmatter(cmd_file)
    assert fm is not None, f"{cmd_file.name} has no frontmatter"
    for field in ("name", "description"):
        assert field in fm, (
            f"{cmd_file.name} frontmatter missing: {field}"
        )


@pytest.mark.parametrize("cmd_file", COMMAND_FILES, ids=lambda p: p.stem)
def test_command_name_matches_filename(cmd_file):
    """Frontmatter 'name' matches filename without .md extension."""
    fm, _ = _parse_frontmatter(cmd_file)
    assert fm is not None, f"{cmd_file.name} has no frontmatter"
    expected = cmd_file.stem
    actual = fm.get("name", "")
    assert actual == expected, (
        f"Name mismatch in {cmd_file.name}: "
        f"frontmatter says {actual!r}, filename says {expected!r}"
    )


@pytest.mark.parametrize("cmd_file", COMMAND_FILES, ids=lambda p: p.stem)
def test_command_filenames_kebab_case(cmd_file):
    """Command filenames follow kebab-case convention."""
    stem = cmd_file.stem
    assert re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", stem), (
        f"Command filename {cmd_file.name!r} is not kebab-case"
    )


@pytest.mark.parametrize("cmd_file", COMMAND_FILES, ids=lambda p: p.stem)
def test_command_body_nonempty(cmd_file):
    """Body after frontmatter is at least 10 characters."""
    _, body = _parse_frontmatter(cmd_file)
    body_stripped = body.strip()
    assert len(body_stripped) >= 10, (
        f"{cmd_file.name} body is too short ({len(body_stripped)} chars)"
    )


def test_next_goal_merges_remontoire_promotions_without_forcing(project_root):
    """Measured Remontoire promotions enter ranking but never bypass it."""
    content = (project_root / "commands" / "next-goal.md").read_text()

    assert "remontoire-attention.sh" in content
    assert "--format=json" in content
    assert "remontoire-promotion" in content
    assert "unique_by(.id)" in content
    assert "must not automatically win" in content
    assert "dependent_count" in content


def test_next_goal_reads_candidates_through_the_helper(project_root):
    """Cross-tracker lookup is code, not an instruction to go looking.

    The prose version of this ("if you know of other reachable bead roots...
    merge results before ranking") was what bead mk-fx3 closed on, and it never
    ran: bd resolves from $PWD and stops at the nearest git root, so from a
    Sylveste subproject the command saw no tracker at all.
    """
    content = (project_root / "commands" / "next-goal.md").read_text()
    helper = project_root / "scripts" / "next-goal-candidates.sh"

    assert helper.exists(), "the cross-tracker lookup helper is missing"
    assert helper.stat().st_mode & 0o111, "helper is not executable"
    assert "next-goal-candidates.sh" in content
    assert "TRACKER_REACHABLE" in content
    # The old formulation collapsed "could not look" into "nothing there".
    assert 'LOCAL_READY_JSON=$(bd ready --json --limit 20 2>/dev/null)' not in content


def test_next_goal_degraded_path_names_which_degradation(project_root):
    """An improvised block must be distinguishable from a tracker-ranked one.

    Both produce candidates in the same format; only the wording tells a reader
    whether the backlog was consulted. Without this the block is unauditable
    after the fact, which is how it came to need double-checking.
    """
    content = (project_root / "commands" / "next-goal.md").read_text()

    # The exact string the emitted block must carry when lookup failed.
    assert "no tracker reachable" in content
    # ...and the opposite case, which is a real fact rather than a failure.
    assert "trackers reachable, nothing ready" in content
    assert "LOOKUP_FAILURES" in content


def test_next_goal_ranks_roadmap_only_when_fresh(project_root):
    """A stale roadmap is withdrawn from ranking, not quietly ranked on."""
    content = (project_root / "commands" / "next-goal.md").read_text()

    assert 'roadmap.status == "fresh"' in content
    # Freshness comes from the embedded stamp. Sylveste's roadmap.json carried
    # an mtime eight days newer than its generated_at, so an mtime check called
    # a 25-day-old artifact fresh.
    assert "generated_at" in content
    assert "mtime" in content
    # Unknown freshness is its own state, never "fresh".
    assert "undated" in content


def test_next_goal_helper_records_a_receipt(project_root):
    """The helper must leave evidence a reader can check without re-querying bd.

    No Stop hook reads this receipt (the audit that did was removed mk-4hqi,
    2026-09-28); the receipt is still useful evidence for a human or another
    session reading after the fact, and re-querying live is expensive
    regardless — each bead root allows up to 25s of bd.
    """
    helper = (project_root / "scripts" / "next-goal-candidates.sh").read_text()

    assert "record_provenance" in helper
    assert "clavain.next-goal-provenance/v1" in helper
    # Keyed by session: a receipt from yesterday must not vouch for today.
    assert 'PROVENANCE_SESSION="$(_clavain_session_id)"' in helper
    identity = (project_root / "scripts" / "lib-bb.sh").read_text()
    assert "CLAUDE_SESSION_ID" in identity and "BB_THREAD_ID" in identity
    # A crashed run records that it looked at nothing, so "helper failed" stays
    # distinguishable from "helper was never invoked".
    assert "record_provenance false" in helper


def test_top_five_command_monoliths_stay_under_10kb(project_root):
    """Wave 2C size cap: top 5 command monoliths stay <= 10 KB by referencing docs/reference/."""
    cap = 10240
    for name in ("model-routing", "sprint", "next-goal", "quality-gates", "clavain-doctor"):
        size = (project_root / "commands" / f"{name}.md").stat().st_size
        assert size <= cap, f"commands/{name}.md is {size} B (cap {cap} B)"


def test_clavain_doctor_is_thin_cli_wrapper(project_root):
    """Wave 3-Infra-A: clavain-doctor.md is a <= 1.6 KB wrapper over executable scripts/clavain-doctor.sh."""
    import os
    import re

    cmd = project_root / "commands" / "clavain-doctor.md"
    cli = project_root / "scripts" / "clavain-doctor.sh"
    ref = project_root / "docs" / "reference" / "clavain-doctor-checks.md"
    cmd_text = cmd.read_text(encoding="utf-8")
    cli_text = cli.read_text(encoding="utf-8")
    ref_text = ref.read_text(encoding="utf-8")

    assert cmd.stat().st_size <= 1600, f"commands/clavain-doctor.md is {cmd.stat().st_size} B (cap 1600 B)"
    assert "scripts/clavain-doctor.sh" in cmd_text
    # Claude Code expands exact ${CLAUDE_PLUGIN_ROOT}, never ${CLAUDE_PLUGIN_ROOT:-...} (PR #307 I1).
    assert "${CLAUDE_PLUGIN_ROOT}" in cmd_text
    assert "${CLAUDE_PLUGIN_ROOT:-" not in cmd_text
    assert cli.is_file() and os.access(cli, os.X_OK), "scripts/clavain-doctor.sh must exist and be executable"

    # Keep conflict & peer-rig lists bidirectionally in sync with agent-rig-marked reference doc (PR #307 M6).
    ref_entries = set(re.findall(r"'([a-z0-9-]+@[a-z0-9-]+)'", ref_text))
    cli_block = cli_text[cli_text.index("conflicts = ["):cli_text.index("active_c =")]
    cli_entries = set(re.findall(r'"([a-z0-9-]+@[a-z0-9-]+)"', cli_block))
    assert len(ref_entries) >= 11, f"Expected >= 11 plugin entries in reference doc, got {len(ref_entries)}"
    assert cli_entries == ref_entries, f"Plugin list drift: cli-ref={cli_entries - ref_entries}, ref-cli={ref_entries - cli_entries}"


def test_quality_gates_and_sprint_are_thin_gate_wrappers(project_root):
    """Wave 3-Infra-B: quality-gates.md and sprint.md are self-contained <= 4 KB wrappers over executable gate scripts."""
    import os

    pairs = [
        (
            "commands/quality-gates.md",
            "scripts/quality-gates-gate.sh",
            ("analyze", "phase2-guard", "verify-seal", "plan-conformance", "ground", "finalize", "enforce"),
        ),
        (
            "commands/sprint.md",
            "scripts/sprint-gate.sh",
            ("step6-vetting", "step7-gate", "step10-reflect-gate", "step10-ship-close"),
        ),
    ]
    for cmd_rel, cli_rel, subcommands in pairs:
        cmd = project_root / cmd_rel
        cli = project_root / cli_rel
        cmd_text = cmd.read_text(encoding="utf-8")

        assert cmd.stat().st_size <= 4096, f"{cmd_rel} is {cmd.stat().st_size} B (cap 4096 B)"
        assert cli.is_file() and os.access(cli, os.X_OK), f"{cli_rel} must exist and be executable"
        # Every subcommand must be invoked directly via exact ${CLAUDE_PLUGIN_ROOT}
        # so fresh Bash tool calls and --from-step jumps never lose an earlier $QG/$SG var (PR #310 I1).
        assert '"$QG"' not in cmd_text and '"$SG"' not in cmd_text, (
            f"{cmd_rel} must not rely on cross-shell $QG/$SG variables"
        )
        for sub in subcommands:
            expected_call = f'"${{CLAUDE_PLUGIN_ROOT}}/{cli_rel}" {sub}'
            assert expected_call in cmd_text, f"{cmd_rel} missing self-contained call: {expected_call}"


def test_model_routing_and_next_goal_are_thin_facades(project_root):
    """Wave 3-Infra-C: model-routing.md (<= 1.5 KB) and next-goal.md (<= 3 KB) are thin CLI facades."""
    import os

    mr_cmd = project_root / "commands" / "model-routing.md"
    mr_cli = project_root / "scripts" / "routing-mode.sh"
    mr_text = mr_cmd.read_text(encoding="utf-8")
    assert mr_cmd.stat().st_size <= 1536, f"commands/model-routing.md is {mr_cmd.stat().st_size} B (cap 1536 B)"
    assert mr_cli.is_file() and os.access(mr_cli, os.X_OK), "scripts/routing-mode.sh must exist and be executable"
    assert '"${CLAUDE_PLUGIN_ROOT}/scripts/routing-mode.sh"' in mr_text
    assert "${CLAUDE_PLUGIN_ROOT:-" not in mr_text
    for needle in ("ic route dispatch", "clavain_review_gate.py", "scripts/elench-route.py"):
        assert needle in mr_text, f"commands/model-routing.md missing {needle}"

    ng_cmd = project_root / "commands" / "next-goal.md"
    ng_gather = project_root / "scripts" / "next-goal-gather.sh"
    ng_verify = project_root / "scripts" / "next-goal-verify.sh"
    ng_text = ng_cmd.read_text(encoding="utf-8")
    assert ng_cmd.stat().st_size <= 3072, f"commands/next-goal.md is {ng_cmd.stat().st_size} B (cap 3072 B)"
    assert ng_gather.is_file() and os.access(ng_gather, os.X_OK), "scripts/next-goal-gather.sh must exist and be executable"
    assert ng_verify.is_file() and os.access(ng_verify, os.X_OK), "scripts/next-goal-verify.sh must exist and be executable"
    assert '"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-gather.sh"' in ng_text
    assert '"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-verify.sh"' in ng_text
    assert "${CLAUDE_PLUGIN_ROOT:-" not in ng_text
    # Claude Code expands exact $ARGUMENTS, never ${ARGUMENTS:-} (PR #312 I2).
    assert '--scope "$ARGUMENTS"' in ng_text
    assert "${ARGUMENTS:-" not in ng_text


def test_quality_gates_documents_exact_review_gate_flags(project_root):
    """Regression guard (PR #300 Minor N2): derive required flags from clavain_review_gate.py."""
    import re
    import subprocess
    import sys

    script = project_root / "scripts" / "clavain_review_gate.py"
    subcommands = ("admit", "consume", "record-receipt", "check-merge")
    required_by_sub = {}
    for sub in subcommands:
        proc = subprocess.run(
            [sys.executable, str(script), sub, "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        # Keep only the usage block (before positional/optional argument sections).
        usage = proc.stdout.split("\n\n", 1)[0]
        # Strip bracketed optional arguments (nesting not used in usage lines).
        required_only = re.sub(r"\[[^\]]*\]", "", usage)
        required_by_sub[sub] = set(re.findall(r"--[a-z][a-z0-9-]+", required_only))

    common_required = set.intersection(*(required_by_sub[s] for s in subcommands))
    admit_check_required = required_by_sub["admit"] & required_by_sub["check-merge"]
    all_required = set.union(*(required_by_sub[s] for s in subcommands))
    assert common_required >= {"--state-dir", "--repo-id", "--head-sha"}
    assert admit_check_required >= {"--work-key", "--policy", "--base-sha"}

    for rel in ("commands/quality-gates.md", "commands/model-routing.md"):
        text = (project_root / rel).read_text(encoding="utf-8")
        for flag in sorted(admit_check_required):
            assert flag in text, f"{rel} missing required clavain_review_gate.py flag {flag}"
        assert "clavain_review_gate.py --help" in text, f"{rel} missing --help pointer for subcommand flags"
        assert "--repo`/`--policy`/`--base`/`--head`" not in text

    guide = (project_root / "docs" / "reference" / "quality-gates-guide.md").read_text(encoding="utf-8")
    for flag in sorted(all_required):
        assert flag in guide, f"docs/reference/quality-gates-guide.md missing required flag {flag}"
    assert "--help" in guide



