"""Structural checks for Pollard Wave 3a caller migration & Option A profile cutover."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml


# Match all 4 Wave 3a legacy plugin prefixes in both leading-slash (/plugin:...)
# and bare (plugin:...) forms. Canonical interflux:* targets (e.g.
# interflux:interpeer-engine, /interflux:interpeer) do not have a colon
# immediately after the legacy plugin name and are not matched.
# Under Option A (profiles.default cutover), ZERO legacy Wave 3a prefixes are
# allowed anywhere in migrated runtime commands, skills, fleet-registry, or
# tool-composition — no temporary default-profile allowlist remains.
WAVE3A_LEGACY_PREFIX_RE = re.compile(
    r"(?:/|\b)(?:intercraft|intertrace|intermonk|interpeer):"
)


def _find_forbidden_wave3a_prefixes(text: str) -> list[str]:
    """Return any legacy Wave 3a prefix hits in text."""
    return [m.group(0) for m in WAVE3A_LEGACY_PREFIX_RE.finditer(text)]


def _extract_codex_fallback_profile(installer_text: str, profile: str) -> list[str]:
    """Extract sorted plugin names for a profile block in install-codex-interverse.sh."""
    fallback_block = installer_text.split("interverse_plugins_fallback()", 1)[1].split(
        "interverse_recommended_plugins()", 1
    )[0]
    match = re.search(
        rf"^\s*{re.escape(profile)}\)\n\s*cat <<'EOF'\n(.*?)\nEOF",
        fallback_block,
        re.MULTILINE | re.DOTALL,
    )
    assert match, f"Profile {profile!r} missing from interverse_plugins_fallback()"
    return sorted(line.strip() for line in match.group(1).splitlines() if line.strip())


def test_no_legacy_wave3a_invocations_in_runtime_commands_and_skills(project_root: Path):
    """Forbid all 4 Wave 3a legacy prefixes (slashed or bare) with zero allowlist."""
    targets = [
        *sorted((project_root / "commands").glob("*.md")),
        *sorted((project_root / "skills").rglob("*.md")),
        project_root / "config" / "fleet-registry.yaml",
        project_root / "config" / "tool-composition.yaml",
    ]
    hits = []
    for path in targets:
        rel = str(path.relative_to(project_root))
        found = _find_forbidden_wave3a_prefixes(path.read_text(encoding="utf-8"))
        if found:
            hits.append((rel, found))
    assert not hits, f"Legacy Wave 3a invocations remain: {hits}"


def test_wave3a_legacy_prefix_detector_catches_bare_and_slashed_forms():
    """Detector catches all 4 legacy prefixes in bare, slashed, and fallback-note forms."""
    for plugin in ("intercraft", "intertrace", "intermonk", "interpeer"):
        assert _find_forbidden_wave3a_prefixes(f"`{plugin}:foo`")
        assert _find_forbidden_wave3a_prefixes(f"`/{plugin}:foo`")

    # Canonical interflux:* invocations pass cleanly.
    assert not _find_forbidden_wave3a_prefixes(
        "`interflux:agent-native-reviewer` `interflux:interpeer-engine` `/interflux:interpeer`"
    )

    # Under Option A, R2's temporary default-profile fallback pointer is also rejected.
    assert _find_forbidden_wave3a_prefixes(
        "`/interflux:interpeer` (default profile: `/interpeer:interpeer`)"
    )


def test_wave3a_canonical_targets_present(project_root: Path):
    """Migrated Clavain callers point to canonical interflux targets with --profile review notes."""
    review_md = (project_root / "commands" / "clavain-review.md").read_text(encoding="utf-8")
    assert "`interflux:agent-native-reviewer`" in review_md

    help_md = (project_root / "commands" / "clavain-help.md").read_text(encoding="utf-8")
    assert help_md.count("`/interflux:interpeer`") == 2
    assert help_md.count("requires `--profile review` / `interflux`") == 2
    assert "| `/interpeer` |" in help_md
    assert "default profile:" not in help_md

    work_md = (project_root / "commands" / "work.md").read_text(encoding="utf-8")
    assert "`/interflux:interpeer quick` (requires `--profile review` / `interflux`)" in work_md

    routing_md = (
        project_root / "skills" / "using-clavain" / "references" / "routing-tables.md"
    ).read_text(encoding="utf-8")
    assert "`interflux:interpeer-engine` (requires `--profile review` / `interflux`)" in routing_md
    assert "`/interflux:interpeer` (requires `--profile review` / `interflux`)" in routing_md

    # PR #305 consolidated skills/interserve-engine into skills/delegate-work; guard against regressions.
    delegate_md = (project_root / "skills" / "delegate-work" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "interpeer" not in delegate_md


def test_option_a_profiles_and_codex_installer_cutover(project_root: Path):
    """Option A removes standalone interpeer from default (10->9) and review, serving from interflux."""
    rig = json.loads((project_root / "agent-rig.json").read_text(encoding="utf-8"))
    profiles = rig["plugins"]["profiles"]

    default_profile = profiles["default"]
    review_profile = profiles["review"]

    assert len(default_profile) == 9
    assert "interpeer@interagency-marketplace" not in default_profile
    assert "interflux@interagency-marketplace" not in default_profile

    assert "interflux@interagency-marketplace" in review_profile
    assert "interpeer@interagency-marketplace" not in review_profile

    # Standalone interpeer stays in recommended as a transition shim until mk-f313.18 passes
    # (Gate #1 interflux v0.4.0/v0.4.1 published and Gate #2 live Claude Code 0.4.0 resolution are satisfied).
    recommended_sources = {entry["source"] for entry in rig["plugins"]["recommended"]}
    assert "interpeer@interagency-marketplace" in recommended_sources
    assert "interflux@interagency-marketplace" in recommended_sources

    # Keep scripts/install-codex-interverse.sh fallback lists in exact parity with
    # EVERY profile defined in agent-rig.json (all 9 profiles).
    installer = (project_root / "scripts" / "install-codex-interverse.sh").read_text(
        encoding="utf-8"
    )
    assert len(profiles) == 9, f"Expected 9 profiles in agent-rig.json, got {sorted(profiles)}"
    for profile_name, profile_entries in profiles.items():
        rig_names = sorted(src.split("@", 1)[0] for src in profile_entries)
        sh_names = _extract_codex_fallback_profile(installer, profile_name)
        assert sh_names == rig_names, (
            f"Codex fallback parity drift for profile {profile_name!r}: "
            f"script={sh_names} != agent-rig.json={rig_names}"
        )

    sh_default_names = _extract_codex_fallback_profile(installer, "default")
    sh_review_names = _extract_codex_fallback_profile(installer, "review")
    assert "interpeer" not in sh_default_names
    assert "interflux" not in sh_default_names
    assert "interflux" in sh_review_names
    assert "interpeer" not in sh_review_names

    # Legacy interpeer Codex skill override removed under Option A (interflux auto-discovers interpeer-engine).
    overrides_block = installer.split("skill_specs_overrides()", 1)[1].split("usage()", 1)[0]
    assert "interpeer|" not in overrides_block


def test_codex_install_doc_reflects_option_a_interpeer_cutover(project_root: Path):
    """Codex INSTALL.md drops stale default interpeer skill and lists interpeer-engine under review."""
    install_md = (project_root / ".codex" / "INSTALL.md").read_text(encoding="utf-8")

    assert "Default linked skills include:" in install_md
    assert "Optional `review` profile skills include:" in install_md

    default_section = install_md.split("Default linked skills include:", 1)[1].split(
        "Optional `review` profile skills include:", 1
    )[0]
    assert "- `interpeer`" not in default_section
    assert "interpeer" not in default_section

    review_section = install_md.split("Optional `review` profile skills include:", 1)[1].split(
        "\n\n", 1
    )[0]
    assert "- `interpeer-engine` (interflux engine used by `/interpeer`)" in review_section


def test_fleet_registry_agent_native_reviewer_canonical(project_root: Path):
    """agent-native-reviewer in fleet-registry.yaml uses interflux source and single-colon type."""
    fleet = yaml.safe_load(
        (project_root / "config" / "fleet-registry.yaml").read_text(encoding="utf-8")
    )
    entry = fleet["agents"]["agent-native-reviewer"]
    assert entry["source"] == "interflux"
    assert entry["runtime"]["subagent_type"] == "interflux:agent-native-reviewer"
    assert entry["runtime"]["subagent_type"].count(":") == 1


def test_agency_spec_and_tool_composition_wave3a(project_root: Path):
    """interflux declares cross_ai_review in agency-spec.yaml and replaces interpeer in tool-composition.yaml."""
    spec = yaml.safe_load(
        (project_root / "config" / "agency-spec.yaml").read_text(encoding="utf-8")
    )
    assert "cross_ai_review" in spec["companions"]["interflux"]["provides"]
    # Compatibility shim retained until Wave 3a+3b retirement cutover (mk-f313.18).
    assert "cross_ai_review" in spec["companions"]["interpeer"]["provides"]

    comp = yaml.safe_load(
        (project_root / "config" / "tool-composition.yaml").read_text(encoding="utf-8")
    )
    assert "interflux" in comp["domains"]["research"]["plugins"]
    assert "interpeer" not in comp["domains"]["research"]["plugins"]
    for hint in comp.get("disambiguation_hints", []):
        assert "interpeer" not in hint.get("plugins", [])


def test_upstreams_oracle_relocations_point_to_interflux_interpeer_engine(project_root: Path):
    """Relocated Oracle reference files resolve to exact filenames under interflux/skills/interpeer-engine/."""
    upstreams = json.loads((project_root / "upstreams.json").read_text(encoding="utf-8"))
    oracle = next(u for u in upstreams["upstreams"] if u["name"] == "oracle")
    relocated = oracle["relocatedTo"]
    expected_targets = {
        "skills/oracle/SKILL.md": "interflux:skills/interpeer-engine/references/oracle-reference.md",
        "README.md": "interflux:skills/interpeer-engine/references/oracle-docs/upstream-readme.md",
        "docs/browser-mode.md": "interflux:skills/interpeer-engine/references/oracle-docs/browser-mode.md",
        "docs/configuration.md": "interflux:skills/interpeer-engine/references/oracle-docs/configuration.md",
    }
    for key, expected_path in expected_targets.items():
        actual_path = relocated[key].split(" — ", 1)[0].strip()
        assert actual_path == expected_path, (
            f"Unexpected relocation target for {key}: got {actual_path!r}, expected {expected_path!r}"
        )


def test_wave3b_callers_preserved_untouched(project_root: Path):
    """Wave 3b callers (intersynth, interdeep) remain untouched until the Wave 3b caller cutover lands after mk-f313.18 (Gate #1 interflux v0.4.0/v0.4.1 published and Gate #2 live Claude Code 0.4.0 resolution are satisfied)."""
    routing_md = (
        project_root / "skills" / "using-clavain" / "references" / "routing-tables.md"
    ).read_text(encoding="utf-8")
    assert "`interdeep:deep-research`" in routing_md

    review_md = (project_root / "commands" / "clavain-review.md").read_text(encoding="utf-8")
    assert "Task(intersynth:synthesize-review" in review_md

    distill_md = (project_root / "commands" / "distill.md").read_text(encoding="utf-8")
    assert 'subagent_type="intersynth:synthesize-documents"' in distill_md

    qg_guide_md = (
        project_root / "docs" / "reference" / "quality-gates-guide.md"
    ).read_text(encoding="utf-8")
    assert "Synthesize findings via intersynth" in qg_guide_md

    comp = yaml.safe_load(
        (project_root / "config" / "tool-composition.yaml").read_text(encoding="utf-8")
    )
    seq_pairs = [(step["first"], step["then"]) for step in comp.get("sequencing_hints", [])]
    assert ("interflux", "intersynth") in seq_pairs
    assert ("intersynth", "interspect") in seq_pairs

    spec = yaml.safe_load(
        (project_root / "config" / "agency-spec.yaml").read_text(encoding="utf-8")
    )
    intersynth_provides = spec["companions"]["intersynth"]["provides"]
    assert "verdict_aggregation" in intersynth_provides
    assert "multi_agent_synthesis" in intersynth_provides

    fleet = yaml.safe_load(
        (project_root / "config" / "fleet-registry.yaml").read_text(encoding="utf-8")
    )
    assert fleet["agents"]["synthesize-review"]["source"] == "intersynth"
    assert (
        fleet["agents"]["synthesize-review"]["runtime"]["subagent_type"]
        == "intersynth:synthesize-review"
    )
    assert fleet["agents"]["synthesize-research"]["source"] == "intersynth"
    assert (
        fleet["agents"]["synthesize-research"]["runtime"]["subagent_type"]
        == "intersynth:synthesize-research"
    )

    rig = json.loads((project_root / "agent-rig.json").read_text(encoding="utf-8"))
    assert "intersynth@interagency-marketplace" in rig["plugins"]["profiles"]["review"]
    assert "interdeep@interagency-marketplace" in rig["plugins"]["profiles"]["research"]
