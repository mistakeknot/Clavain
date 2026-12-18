"""Structural invariants for the installed-runtime close gate."""

from pathlib import Path


CANONICAL_CLOSE = "scripts/gates/bead-close.sh"


def _read(project_root: Path, relative: str) -> str:
    return (project_root / relative).read_text(encoding="utf-8")


def _land_mode_section(text: str, heading: str, next_heading: str) -> str:
    start = text.index(heading)
    end = text.index(next_heading, start)
    return text[start:end]


def _assert_push_before_close_in_mode(text: str, mode_heading: str, next_heading: str, label: str) -> None:
    section = _land_mode_section(text, mode_heading, next_heading)
    assert CANONICAL_CLOSE in section, (label, mode_heading, "missing canonical close")
    assert "git push" in section, (label, mode_heading, "missing git push")
    assert section.index("git push") < section.index(CANONICAL_CLOSE), (
        label,
        mode_heading,
        "git push must precede canonical close",
    )


def test_managed_close_surfaces_route_through_canonical_wrapper(project_root):
    routed = [
        "scripts/bead-close-shipped.sh",
        "scripts/bead-land.sh",
        "scripts/clavain-doctor.sh",
        "scripts/sprint-gate.sh",
        "hooks/lib-sprint.sh",
        "commands/bead-sweep.md",
        "commands/campaign.md",
        "commands/clavain-doctor.md",
        "skills/land/SKILL.md",
        "skills/land/SKILL-compact.md",
    ]

    for relative in routed:
        assert CANONICAL_CLOSE in _read(project_root, relative), relative

    for relative in ("skills/land/SKILL.md", "skills/land/SKILL-compact.md"):
        text = _read(project_root, relative)
        assert CANONICAL_CLOSE in _land_mode_section(
            text, "## Mode A: `trunk-land`", "## Mode B: `quick-ship`"
        ), (relative, "trunk-land")
        assert CANONICAL_CLOSE in _land_mode_section(
            text, "## Mode B: `quick-ship`", "## Mode C: `pr-full-stop`"
        ), (relative, "quick-ship")


def test_landing_and_ship_push_before_gated_close(project_root):
    for relative in (
        "skills/land/SKILL.md",
        "skills/land/SKILL-compact.md",
    ):
        text = _read(project_root, relative)
        _assert_push_before_close_in_mode(
            text, "## Mode A: `trunk-land`", "## Mode B: `quick-ship`", relative
        )
        _assert_push_before_close_in_mode(
            text, "## Mode B: `quick-ship`", "## Mode C: `pr-full-stop`", relative
        )


def test_quick_ship_push_before_close_catches_removed_push(project_root):
    """Rejection control: removing quick-ship's push must fail even though trunk-land pushes earlier."""
    import pytest

    text = _read(project_root, "skills/land/SKILL.md")
    mode_b = _land_mode_section(text, "## Mode B: `quick-ship`", "## Mode C: `pr-full-stop`")
    mutated = text.replace(mode_b, mode_b.replace("git push", "git status"), 1)
    assert mutated != text
    with pytest.raises(AssertionError):
        _assert_push_before_close_in_mode(
            mutated, "## Mode B: `quick-ship`", "## Mode C: `pr-full-stop`", "mutated"
        )


def test_no_unmanaged_raw_close_in_active_surfaces(project_root):
    allowed = {
        "cmd/clavain-cli/children.go",  # guarded automated parent/child path
        "hooks/lib-signals.sh",  # transcript signal detector
        "scripts/gates/README.md",  # wrapper documentation
        "scripts/gates/bead-close.sh",  # sole raw close implementation
        "scripts/gates/gates-smoke_test.sh",
        "skills/project-onboard/templates/AGENTS.md.tmpl",  # downstream template
    }
    active_roots = ["commands", "skills", "scripts", "hooks", "cmd/clavain-cli"]
    violations = []

    for root in active_roots:
        for path in (project_root / root).rglob("*"):
            if not path.is_file() or ".worktrees" in path.parts:
                continue
            relative = path.relative_to(project_root).as_posix()
            if relative.startswith("cmd/clavain-cli/docs/") or relative in allowed:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "bd close" in text or 'runBD("close"' in text:
                violations.append(relative)

    assert violations == []


def test_children_raw_close_is_preceded_by_runtime_requirement_guard(project_root):
    source = _read(project_root, "cmd/clavain-cli/children.go")
    child = source[source.index("func cmdCloseChildren"):source.index("func cmdCloseParentIfDone")]
    parent = source[source.index("func cmdCloseParentIfDone"):]

    for section in [child, parent]:
        assert section.count('runBD("close"') == 1
        assert "runtimeEvidenceAutoCloseAllowed" in section
        assert section.index("runtimeEvidenceAutoCloseAllowed") < section.index('runBD("close"')


def test_reflected_sprint_resumes_at_terminal_ship_step(project_root):
    route = _read(project_root, "commands/route.md")
    reflect_spec = _read(project_root, "config/agency/reflect.yaml")

    assert 'get-artifact "$sprint_id" "reflection"' in route
    assert '[[ -n "$reflection" && -f "$reflection" ]]' in route
    assert "/clavain:sprint --from-step ship" in route
    assert "resolve→`/clavain:resolve`" in route
    assert "advance to done" not in reflect_spec


def test_doctor_runs_full_runtime_evidence_audit(project_root):
    doctor_cmd = _read(project_root, "commands/clavain-doctor.md")
    doctor_cli = _read(project_root, "scripts/clavain-doctor.sh")

    assert "scripts/clavain-doctor.sh" in doctor_cmd
    assert "scripts/runtime-evidence-audit.sh" in doctor_cmd
    assert "scripts/runtime-evidence-audit.sh" in doctor_cli
    assert '"$_runtime_audit" --json' in doctor_cli
    assert "runtime evidence audit: PASS" in doctor_cli
    assert "runtime evidence audit: FAIL" in doctor_cli
    rc_failure = doctor_cli.index('elif [ "$_audit_rc" -gt 1 ]')
    unsupported = doctor_cli.index('elif [ "$(echo "$_audit_json" | jq -r \'.supported\')" != "true" ]')
    assert rc_failure < unsupported
