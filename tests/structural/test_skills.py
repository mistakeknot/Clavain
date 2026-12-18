"""Tests for skill directories and SKILL.md files."""

import re
from pathlib import Path

import pytest

from helpers import parse_frontmatter as _parse_frontmatter


def _get_skill_dirs():
    """Get all skill directories containing SKILL.md at collection time."""
    skills_dir = Path(__file__).resolve().parent.parent.parent / "skills"
    return sorted(
        d for d in skills_dir.iterdir()
        if d.is_dir() and (d / "SKILL.md").exists()
    )


SKILL_DIRS = _get_skill_dirs()


def test_skill_count(skills_dir, plugin_json):
    """Skill count on filesystem matches plugin.json manifest."""
    dirs = sorted(
        d for d in skills_dir.iterdir()
        if d.is_dir() and (d / "SKILL.md").exists()
    )
    expected = len(plugin_json.get("skills", []))
    assert len(dirs) == expected, (
        f"plugin.json lists {expected} skills, filesystem has {len(dirs)}: {[d.name for d in dirs]}"
    )


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_has_skillmd(skill_dir):
    """Every skill directory contains SKILL.md."""
    assert (skill_dir / "SKILL.md").exists(), (
        f"{skill_dir.name}/ is missing SKILL.md"
    )


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_has_frontmatter(skill_dir):
    """Each SKILL.md has YAML frontmatter."""
    fm, _ = _parse_frontmatter(skill_dir / "SKILL.md")
    assert fm is not None, f"{skill_dir.name}/SKILL.md is missing frontmatter"


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_frontmatter_required_fields(skill_dir):
    """Frontmatter has 'name' and 'description'."""
    fm, _ = _parse_frontmatter(skill_dir / "SKILL.md")
    assert fm is not None, f"{skill_dir.name}/SKILL.md has no frontmatter"
    for field in ("name", "description"):
        assert field in fm, (
            f"{skill_dir.name}/SKILL.md frontmatter missing: {field}"
        )


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_name_matches_dirname(skill_dir):
    """Frontmatter 'name' matches directory name."""
    fm, _ = _parse_frontmatter(skill_dir / "SKILL.md")
    assert fm is not None, f"{skill_dir.name}/SKILL.md has no frontmatter"
    expected = skill_dir.name
    actual = fm.get("name", "")
    assert actual == expected, (
        f"Name mismatch in {skill_dir.name}/SKILL.md: "
        f"frontmatter says {actual!r}, dirname says {expected!r}"
    )


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_dirname_kebab_case(skill_dir):
    """Skill directory names follow kebab-case convention."""
    name = skill_dir.name
    assert re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name), (
        f"Skill directory {name!r} is not kebab-case"
    )


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_body_nonempty(skill_dir):
    """Body after frontmatter is at least 50 characters."""
    _, body = _parse_frontmatter(skill_dir / "SKILL.md")
    body_stripped = body.strip()
    assert len(body_stripped) >= 50, (
        f"{skill_dir.name}/SKILL.md body is too short ({len(body_stripped)} chars)"
    )


def test_no_orphan_skill_dirs(skills_dir):
    """No empty directories in skills/."""
    for d in skills_dir.iterdir():
        if d.is_dir():
            contents = list(d.iterdir())
            assert len(contents) > 0, f"Orphan (empty) skill directory: {d.name}/"


# --- Description budget, references links and coverage (bead mk-yvmw9.7) ---

DESCRIPTION_CAP = 1024
_LINK_RE = re.compile(r"\]\(\s*(?:\./)?(references/[^)\s#]+)(?:#[^)]*)?\s*\)")


def _unfolded_description(skill_md):
    """Description after YAML unfolding, or None when absent."""
    fm, _ = _parse_frontmatter(skill_md)
    if not fm:
        return None
    desc = fm.get("description")
    return None if desc is None else str(desc).strip()


def _dead_reference_links(skill_md):
    """Relative SKILL.md links into references/ whose target is missing."""
    text = skill_md.read_text(encoding="utf-8")
    return [
        rel for rel in _LINK_RE.findall(text)
        if not (skill_md.parent / rel).exists()
    ]


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_description_within_cap(skill_dir):
    """Unfolded description fits the cap; truncation drops the routing tail."""
    desc = _unfolded_description(skill_dir / "SKILL.md")
    assert desc, f"{skill_dir.name}/SKILL.md has no description"
    assert len(desc) <= DESCRIPTION_CAP, (
        f"{skill_dir.name} description is {len(desc)} chars, cap {DESCRIPTION_CAP}"
    )


def test_description_parser_is_not_vacuous():
    """Positive control: some real description is long enough that a broken
    parser returning short or empty strings would be caught."""
    lengths = [len(_unfolded_description(d / "SKILL.md") or "") for d in SKILL_DIRS]
    assert max(lengths) > 200, f"longest description is only {max(lengths)} chars"


def test_description_cap_catches_planted_overlong(tmp_path):
    """Planted fixture: a folded description over the cap is measured as over."""
    d = tmp_path / "planted"
    d.mkdir()
    (d / "SKILL.md").write_text(
        "---\nname: planted\ndescription: >\n  " + "word " * 300 + "\n---\n" + "body " * 20
    )
    assert len(_unfolded_description(d / "SKILL.md")) > DESCRIPTION_CAP


@pytest.mark.parametrize("skill_dir", SKILL_DIRS, ids=lambda p: p.name)
def test_skill_references_links_resolve(skill_dir):
    """Every relative link from SKILL.md into references/ exists."""
    dead = _dead_reference_links(skill_dir / "SKILL.md")
    assert not dead, f"{skill_dir.name}/SKILL.md has dead references links: {dead}"


def test_reference_link_check_catches_planted_dead_link(tmp_path):
    """Planted fixture: a dead link is reported, a live one is not."""
    d = tmp_path / "planted"
    (d / "references").mkdir(parents=True)
    (d / "references" / "ok.md").write_text("x")
    (d / "SKILL.md").write_text(
        "---\nname: planted\ndescription: x\n---\n"
        "[ok](references/ok.md) [ok2](./references/ok.md) [bad](references/missing.md#a)\n"
        "[bad2](./references/missing2.md)\n"
    )
    assert _dead_reference_links(d / "SKILL.md") == [
        "references/missing.md", "references/missing2.md",
    ]


def test_every_skill_dir_is_covered(skills_dir):
    """Every directory under skills/ is in the parametrized set, so a new
    skill cannot escape the per-skill checks above."""
    on_disk = sorted(d.name for d in skills_dir.iterdir() if d.is_dir())
    covered = sorted(d.name for d in SKILL_DIRS)
    assert on_disk == covered, (
        f"skill dirs without SKILL.md or not collected: {sorted(set(on_disk) ^ set(covered))}"
    )


# --- Hygiene checks: cross-references, compact/full parity, canon (bead mk-2i46.1) ---

import yaml  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_CLAVAIN_REF_RE = re.compile(r"(?<![\w/.-])clavain:([a-z][a-z0-9-]*)")
_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_ROLE_RE = re.compile(r"--role[ =]\{?([A-Za-z][A-Za-z0-9|-]*)\}?")
_DISPATCH_RE = re.compile(r"\bdispatch(?:\.sh)?\b", re.IGNORECASE)  # also matches bash "$DISPATCH"
_TIER_RE = re.compile(r"--tier[ =]\{?([A-Za-z][A-Za-z0-9|-]*)\}?")
_SHINGLE = 8
# codex-delegate carried ~36 shared 8-word runs with interserve-engine before
# the enrolled block was reduced to a pointer; 8 remain. Fail well below the old
# level but with headroom for incidental shared phrasing.
_MAX_SHARED_SHINGLES = 15


def _known_clavain_names(root):
    """Names a `clavain:<name>` reference may resolve to: skills, commands, agents."""
    names = {d.name for d in (root / "skills").iterdir() if d.is_dir()}
    names |= {p.stem for p in (root / "commands").glob("*.md")}
    names |= {p.stem for p in (root / "agents").rglob("*.md")}
    return names


def _unresolved_clavain_refs(text, known):
    return sorted(set(_CLAVAIN_REF_RE.findall(text)) - known)


def _fenced(text):
    return "\n".join(_FENCE_RE.findall(text))


def _fenced_roles(text):
    """Role names used with --role on dispatch command lines (dispatch.sh, `route dispatch`, task-delivery.py dispatch)
    inside fenced code blocks (alternations split). Other tools take their own
    --role flag (for example pattern-f-verdict.sh), so they are not counted."""
    roles = set()
    logical = _fenced(text).replace("\\\n", " ")
    for line in logical.splitlines():
        if not _DISPATCH_RE.search(line):
            continue
        for raw in _ROLE_RE.findall(line):
            roles.update(part for part in raw.split("|") if part)
    return roles


def _fenced_tiers(text):
    """Tier names used with --tier inside fenced code blocks (alternations split)."""
    tiers = set()
    for raw in _TIER_RE.findall(_fenced(text)):
        tiers.update(part for part in raw.split("|") if part)
    return tiers


def _undefined_roles(text, defined):
    return sorted(_fenced_roles(text) - set(defined))


def _compact_excess(compact, full):
    """What a compact variant cites that the full protocol does not: refs, roles, tiers."""
    return {
        "refs": sorted(set(_CLAVAIN_REF_RE.findall(compact)) - set(_CLAVAIN_REF_RE.findall(full))),
        "roles": sorted(_fenced_roles(compact) - _fenced_roles(full)),
        "tiers": sorted(_fenced_tiers(compact) - _fenced_tiers(full)),
    }


def _shared_shingles(a, b):
    return len(_shingles(a) & _shingles(b))


def _delegate_canon_violations(text):
    """Canon: governed dispatch uses --role plus a decision context, never --tier."""
    fenced = _fenced(text)
    bad = []
    if "--tier" in fenced:
        bad.append("uses --tier")
    if "--role" not in fenced:
        bad.append("has no --role")
    if "CLAVAIN_DECISION_CONTEXT=" not in fenced:
        bad.append("sets no CLAVAIN_DECISION_CONTEXT")
    return bad


def _routing_roles(root):
    cfg = yaml.safe_load((root / "config" / "routing.yaml").read_text(encoding="utf-8"))
    return set(cfg["dispatch"]["roles"])


def _skill_text(skill_dir):
    """SKILL.md plus everything under references/, the full protocol."""
    parts = [(skill_dir / "SKILL.md").read_text(encoding="utf-8")]
    refs = skill_dir / "references"
    if refs.is_dir():
        parts += [p.read_text(encoding="utf-8") for p in sorted(refs.rglob("*.md"))]
    return "\n".join(parts)


def _shingles(text, n=_SHINGLE):
    words = text.split()
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def _prose_files():
    return sorted(
        p for base in ("skills", "commands", "agents")
        for p in (REPO_ROOT / base).rglob("*.md")
    )


@pytest.mark.parametrize(
    "path", _prose_files(), ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_clavain_cross_references_resolve(path):
    """Every clavain:<name> reference names a skill, command or agent that exists."""
    bad = _unresolved_clavain_refs(
        path.read_text(encoding="utf-8"), _known_clavain_names(REPO_ROOT)
    )
    assert not bad, f"{path.relative_to(REPO_ROOT)} references missing: {bad}"


def test_cross_reference_check_catches_planted_stale_name():
    """Positive control: the stale name that once sat in subagent-driven-development
    (the real skill is intertest:test-driven-development) is flagged, real ones are not."""
    known = _known_clavain_names(REPO_ROOT)
    assert "delegate-work" in known
    text = "use clavain:test-driven-development and clavain:delegate-work"
    assert _unresolved_clavain_refs(text, known) == ["test-driven-development"]


COMPACT_DIRS = sorted(
    d for d in SKILL_DIRS if (d / "SKILL-compact.md").exists()
)


@pytest.mark.parametrize("skill_dir", COMPACT_DIRS, ids=lambda p: p.name)
def test_compact_skill_does_not_exceed_full(skill_dir):
    """The compact variant cites no skill, role or tier flag the full protocol lacks,
    and keeps the 'Enrolled measured work' section only if the full one has it."""
    compact = (skill_dir / "SKILL-compact.md").read_text(encoding="utf-8")
    full = _skill_text(skill_dir)
    excess = _compact_excess(compact, full)
    assert not any(excess.values()), f"{skill_dir.name} compact cites items absent from full: {excess}"
    assert ("Enrolled measured work" in compact) == (
        "Enrolled measured work" in (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    ), f"{skill_dir.name}: 'Enrolled measured work' section differs between compact and full"


_FULL_PLANTED = (
    "See clavain:interserve-engine.\n```bash\n"
    'bash "$DISPATCH" --role scout --tier fast -s read-only\n```\n'
)


def test_compact_parity_check_is_not_vacuous():
    """The parity set covers delegate-work, whose compact variant has parsable roles."""
    names = {d.name for d in COMPACT_DIRS}
    assert "delegate-work" in names
    assert "deep-execution" in _fenced_roles(
        (REPO_ROOT / "skills" / "delegate-work" / "SKILL-compact.md").read_text(encoding="utf-8")
    )


def test_compact_parity_rejects_extra_ref_role_and_tier():
    """Rejection controls: a compact variant that adds a skill ref, a role or a tier
    absent from the full protocol is flagged; an equal one is not."""
    ok = _compact_excess(_FULL_PLANTED, _FULL_PLANTED)
    assert not any(ok.values())
    extra_ref = _FULL_PLANTED + "also clavain:gardener\n"
    assert _compact_excess(extra_ref, _FULL_PLANTED)["refs"] == ["gardener"]
    extra_role = _FULL_PLANTED + '```bash\nbash "$DISPATCH" --role validation\n```\n'
    assert _compact_excess(extra_role, _FULL_PLANTED)["roles"] == ["validation"]
    extra_tier = _FULL_PLANTED + '```bash\nbash "$DISPATCH" --tier deep\n```\n'
    assert _compact_excess(extra_tier, _FULL_PLANTED)["tiers"] == ["deep"]


def test_fenced_role_parser_handles_alternation():
    text = (
        "```bash\ndispatch.sh --role {scout|deep-execution} -s x\n"
        "bash dispatch.sh \\\n  --role validation\n"
        'CLAVAIN_DECISION_CONTEXT="$F" bash "$DISPATCH" \\\n  --role {routine-execution|deep-execution} -s x\n'
        "pattern-f-verdict.sh --role executor\n```\n--role prose"
    )
    assert _fenced_roles(text) == {"scout", "deep-execution", "validation", "routine-execution"}


def test_undefined_role_rejected_in_dispatch_variable_form():
    """Rejection control: an undefined role is flagged in the bash "$DISPATCH" form
    the real delegate docs use, as well as the literal dispatch.sh form."""
    defined = _routing_roles(REPO_ROOT)
    for cmd in ('bash "$DISPATCH" \\\n  --role {scout|bogus-role} -s x', "dispatch.sh --role bogus-role"):
        text = f"```bash\n{cmd}\n```"
        assert _undefined_roles(text, defined) == ["bogus-role"], cmd
    real = (REPO_ROOT / "skills" / "delegate-work" / "SKILL.md").read_text(encoding="utf-8")
    assert _fenced_roles(real) >= {"scout", "deep-execution"}, "real delegate roles not parsed"
    mutated = real.replace("deep-execution|validation}", "deep-execution|bogus-role}")
    assert mutated != real
    assert _undefined_roles(mutated, defined) == ["bogus-role"]


@pytest.mark.parametrize(
    "path", _prose_files(), ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_fenced_dispatch_roles_exist_in_routing_policy(path):
    """Roles used with --role in code blocks are defined in config/routing.yaml."""
    unknown = _fenced_roles(path.read_text(encoding="utf-8")) - _routing_roles(REPO_ROOT)
    assert not unknown, (
        f"{path.relative_to(REPO_ROOT)} dispatches with undefined roles: {sorted(unknown)}"
    )


def _single_task_delegate_section(text: str) -> str:
    start = text.index("## Single-Task Governed Delegation")
    end = text.index("## Multi-Task & Campaign Orchestration", start)
    return text[start:end]


def _enrolled_section(text: str) -> str:
    start = text.index("## Enrolled measured work")
    end = text.index("## Single-Task Governed Delegation", start)
    return text[start:end]


CODEX_DELEGATE_TARGETS = [
    ("skills/delegate-work/SKILL.md#single-task", REPO_ROOT / "skills" / "delegate-work" / "SKILL.md", _single_task_delegate_section),
    ("agents/workflow/codex-delegate.md", REPO_ROOT / "agents" / "workflow" / "codex-delegate.md", lambda t: t),
]


@pytest.mark.parametrize(
    "label,path,extractor", CODEX_DELEGATE_TARGETS, ids=[t[0] for t in CODEX_DELEGATE_TARGETS]
)
def test_codex_delegate_default_path_uses_role_not_tier(label, path, extractor):
    """Canon: --tier cannot satisfy role resolution, so single-task governed delegation
    must use --role plus a decision context (docs/canon/reasoning-routing.md)."""
    text = extractor(path.read_text(encoding="utf-8"))
    bad = _delegate_canon_violations(text)
    assert not bad, f"{label} dispatch example {bad}"


@pytest.mark.parametrize(
    "label,path,extractor", CODEX_DELEGATE_TARGETS, ids=[t[0] for t in CODEX_DELEGATE_TARGETS]
)
def test_codex_delegate_canon_check_rejects_mutations(label, path, extractor):
    """Rejection controls on the real delegate docs: dropping the decision context,
    adding --tier, or dropping --role each fails the canon check."""
    text = extractor(path.read_text(encoding="utf-8"))
    assert _delegate_canon_violations(text) == []
    no_ctx = text.replace('CLAVAIN_DECISION_CONTEXT="$DECISION_FILE" ', "")
    assert no_ctx != text
    assert _delegate_canon_violations(no_ctx) == ["sets no CLAVAIN_DECISION_CONTEXT"]
    tiered = text.replace("--role {scout|routine-execution|deep-execution|validation}", "--tier deep")
    assert tiered != text
    assert "uses --tier" in _delegate_canon_violations(tiered)
    assert "has no --role" in _delegate_canon_violations(tiered)


def test_codex_delegate_does_not_duplicate_interserve_enrolled_block():
    """The enrolled-dispatch protocol lives in delegate-work only, not duplicated in the workflow agent."""
    delegate_agent = (REPO_ROOT / "agents" / "workflow" / "codex-delegate.md").read_text(encoding="utf-8")
    enrolled = _enrolled_section((REPO_ROOT / "skills" / "delegate-work" / "SKILL.md").read_text(encoding="utf-8"))
    shared = _shared_shingles(delegate_agent, enrolled)
    assert shared <= _MAX_SHARED_SHINGLES, (
        f"codex-delegate agent shares {shared} {_SHINGLE}-word runs with delegate-work enrolled block "
        f"(max {_MAX_SHARED_SHINGLES}); point to delegate-work instead of copying"
    )
    assert "task-delivery.py" not in delegate_agent


def test_duplication_cap_rejects_copied_engine_text():
    """Rejection control: pasting the enrolled block into the workflow agent blows the cap."""
    delegate_agent = (REPO_ROOT / "agents" / "workflow" / "codex-delegate.md").read_text(encoding="utf-8")
    enrolled = _enrolled_section((REPO_ROOT / "skills" / "delegate-work" / "SKILL.md").read_text(encoding="utf-8"))
    assert _shared_shingles(delegate_agent + "\n" + enrolled, enrolled) > _MAX_SHARED_SHINGLES


def test_executing_plans_compact_preserves_binding_rules():
    """Executing-plans compact variant must retain all binding acceptance, escalation, and SDD gates."""
    required_clauses = (
        "preserve unrelated changes",
        "project tracker",
        "missing authentication is an operational blocker",
        "source presence is not invoked behavior",
        "consumer connections",
        "two demonstrated capability failures require policy escalation",
        "disproven premise requires immediate escalation",
        "publication retains its own authority",
        "close only tasks whose required implementation and acceptance evidence exists",
        "never fix code yourself",
        "never tell a reviewer what not to flag",
        "never advance with an open critical or important finding that is neither fixed nor parked",
    )
    for rel in ("skills/executing-plans/SKILL.md", "skills/executing-plans/SKILL-compact.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8").lower()
        missing = [clause for clause in required_clauses if clause not in text]
        assert not missing, f"{rel} missing binding rules: {missing}"


_GPT62_RE = re.compile(r"gpt-6\.2(?:-[a-z0-9.*-]+)?", re.IGNORECASE)
_GPT62_PROHIBITION_RE = re.compile(
    r"\b(forbid|forbids|forbidden|never|do not|don't|refuse|ban|banned|deny|prohibit)\b",
    re.IGNORECASE,
)
_CLAUSE_SEP_RE = re.compile(r"(?:\.\s+|[;|]|—)")


def _gpt62_recommendation_violations(text: str) -> list[tuple[int, str]]:
    """Return (lineno, line) pairs that mention gpt-6.2 outside a local prohibition clause.

    Splits lines on sentence/clause separators ('. ', ';', '|', '—') rather than
    dots inside filenames or model IDs, and requires prohibition language within
    the same clause and a tight window around each gpt-6.2 occurrence so unrelated
    negations elsewhere on the line ('never inspect', 'do not spawn') never hide
    a real recommendation.
    """
    offenders: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in _GPT62_RE.finditer(line):
            left_bound = 0
            for sep in _CLAUSE_SEP_RE.finditer(line, 0, match.start()):
                left_bound = sep.end()
            right_match = _CLAUSE_SEP_RE.search(line, match.end())
            right_bound = right_match.start() if right_match else len(line)
            window_start = max(left_bound, match.start() - 55)
            window_end = min(right_bound, match.end() + 35)
            window = line[window_start:window_end]
            if not _GPT62_PROHIBITION_RE.search(window):
                offenders.append((lineno, line.strip()))
                break
    return offenders


def test_no_forbidden_gpt62_recommendations_in_skills_and_commands():
    """Ratified fleet-policy.yaml forbids gpt-6.2 as primary or fallback model."""
    offenders = []
    for subdir in ("skills", "commands"):
        for path in sorted((REPO_ROOT / subdir).rglob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            for lineno, line in _gpt62_recommendation_violations(text):
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line}")
    assert not offenders, (
        "Forbidden gpt-6.2 recommendation found in skills/ or commands/:\n"
        + "\n".join(offenders)
    )


def test_gpt62_guard_rejects_real_base_offenders():
    """Rejection control: exact pre-Wave-1A offending lines must fail the guard."""
    base_model_routing_line = (
        "| Cross-lab second review at gates | gpt-6.2-sol via codex peer (sandboxed) — "
        "reviewer must RE-DERIVE from requirements, never inspect the incumbent plan (consensus 10) |"
    )
    base_dispatching_line = (
        "With Claude exhausted, lane, main-session and coordinator-seat fall back to gpt-6.2-astra medium. "
        "With no eligible seat, route-spawn exits 3: report it and do not spawn."
    )
    assert _gpt62_recommendation_violations(base_model_routing_line), "must catch model-routing gpt-6.2-sol line"
    assert _gpt62_recommendation_violations(base_dispatching_line), "must catch dispatching gpt-6.2-astra line"
    allowed_prohibition = "Never use forbidden gpt-6.2-astra or gpt-6.2-sol as primary or fallback."
    assert _gpt62_recommendation_violations(allowed_prohibition) == []
