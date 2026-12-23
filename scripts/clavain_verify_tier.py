#!/usr/bin/env -S python3 -I
"""Classify two pinned commit trees under the ratified Option C policy.

TIER_2 selects isolated verification. It does not attest that CI passed or
authorize a merge. The caller must supply the trusted policy independently
of the candidate checkout. Pass --expected-policy-sha256 to enforce a pin.
"""

import argparse
from collections import defaultdict, deque
from dataclasses import dataclass
from fnmatch import fnmatchcase
import hashlib
import html
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import sys
from urllib.parse import unquote

import yaml


class _PolicyLoader(yaml.SafeLoader):
    """Reject ambiguous mappings instead of silently taking the last value."""

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value) or not all(isinstance(k, str) for k in result):
            raise ValueError("duplicate or non-string mapping key")
        return result


_INVARIANTS = {
    "no_unapproved_paid_spend", "independent_review_before_live",
    "reversible_backup_before_live_swap", "honor_provider_safety_refusals",
    "data_and_credential_confinement", "explicit_authorization_for_irreversible_effects",
    "human_owned_enforcers",
}
_ALLOWLIST = {
    "pure_docs_outside_agents_policy_and_prompts",
    "pure_test_or_fixture_additions_with_unchanged_prod_hashes",
}
_MANDATORY = {
    "executable_or_production_code", "ci_and_deploy_scripts",
    "auth_security_and_sandboxes", "schemas_and_migrations",
    "agents_policy_and_prompt_instructions", "live_install_swap_release_or_cutover",
}
_EXPANSION_GATES = {
    "live_alephspect_defect_escape_tracking", "prospective_zero_escape_regression_evidence",
    "separate_ratified_policy_pr",
}


def _matches(values, expected):
    return isinstance(values, list) and len(values) == len(expected) and set(values) == expected


def _validate_policy(policy):
    if not isinstance(policy, dict) or policy.get("status") != "ratified":
        raise ValueError("status must be ratified")
    version = policy.get("schema_version")
    if not isinstance(version, str) or not re.fullmatch(r"1\.[1-9][0-9]*", version):
        raise ValueError("schema_version must be a version string >= 1.1 and < 2")

    invariants = policy["hard_invariants"]
    if (not isinstance(invariants, list) or len(invariants) != len(_INVARIANTS)
            or {item["id"] for item in invariants} != _INVARIANTS
            or not all(isinstance(i["rule"], str) and i["rule"].strip() for i in invariants)):
        raise ValueError("invalid hard_invariants")
    reserves = policy["review_reserves"]
    providers = reserves["providers"]
    claude = providers["claude"]
    if (type(reserves["governor_max_level"]) is not int or reserves["governor_max_level"] != 0
            or reserves["extra_credit_counted"] is not False
            or providers["codex"]["extra_credit_counted"] is not False
            or providers["codex"]["mode"] != "single_account_headroom_points"
            or claude["mode"] != "aggregate_pool_headroom_points"
            or claude["require_matching_plan_tiers"] is not True
            or claude["extra_usage_required"] != "rejected"
            or type(claude["accounts_in_pool"]) is not int or claude["accounts_in_pool"] <= 0):
        raise ValueError("invalid review reserves")
    deductions = claude["deductions_once_per_pool_points"]
    for field in ("per_inflight_points", "commitments_and_lag_points", "review_allowance_points"):
        if type(deductions[field]) is not int or deductions[field] < 0:
            raise ValueError(f"invalid deduction: {field}")
    for name, scale, floor, expected in (
            ("claude", "pool_scale_points", "pool_floor_points", 300),
            ("codex", "account_scale_points", "floor_points", 100)):
        limits = providers[name]
        if (type(limits[scale]) is not int or type(limits[floor]) is not int
                or limits[scale] != expected or not 1 <= limits[floor] <= expected):
            raise ValueError(f"invalid {name} reserve points")
    if "google_neon" in providers:
        neon = providers["google_neon"]
        nded = neon["deductions_per_window_points"]
        if (neon["mode"] != "dual_window_headroom_points"
                or type(neon["weekly_floor_points"]) is not int or not 1 <= neon["weekly_floor_points"] <= 100
                or type(neon["five_hour_floor_points"]) is not int or not 1 <= neon["five_hour_floor_points"] <= 100
                or any(type(nded[f]) is not int or nded[f] < 0 for f in ("lag_points", "review_allowance_points"))):
            raise ValueError("invalid google_neon reserve points")

    tiers = policy["verification_tiers"]
    low = tiers["tier_2_automated_isolated_verification_only"]
    if (tiers["mode"] != "mechanically_path_gated_two_tier"
            or tiers["self_classification_by_author_allowed"] is not False
            or low["require_git_diff_path_verification"] is not True
            or low["require_isolated_ci_or_sandbox_pass"] is not True
            or not _matches(tiers["tier_1_mandatory_cross_lab_review"], _MANDATORY)
            or not _matches(low["allowlist"], _ALLOWLIST)
            or not _matches(low["expand_to_code_prs_requires"], _EXPANSION_GATES)):
        raise ValueError("unsupported verification_tiers")


def load_ratified_policy(policy_path, expected_policy_sha256=None):
    """Return (parsed policy, SHA-256 of the same bytes), or raise ValueError."""
    try:
        raw = Path(policy_path).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if expected_policy_sha256 is not None and (
                not isinstance(expected_policy_sha256, str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_policy_sha256)
                or expected_policy_sha256.lower() != digest):
            raise ValueError("policy SHA-256 pin mismatch or invalid pin")
        policy = yaml.load(raw.decode("utf-8"), Loader=_PolicyLoader)
        _validate_policy(policy)
    except yaml.YAMLError as exc:
        raise ValueError("invalid policy YAML") from exc
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
        raise ValueError(f"invalid policy: {exc}") from exc
    return policy, digest


def _git(repo, *args, stdin=b""):
    # No inherited repository selection, replacement objects, or lazy network fetch.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", LC_ALL="C",
               GIT_CEILING_DIRECTORIES=str(repo.parent))
    proc = subprocess.run(
        ["git", "--no-replace-objects", "-c", "diff.ignoreSubmodules=none", *args],
        cwd=repo, env=env,
        input=stdin, capture_output=True, timeout=60,
    )
    if proc.returncode or proc.stderr:
        raise ValueError(f"git {args[0]} failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


def _check_objects(repo, ids, kind):
    # Exact IDs, not tags peeled to commits. Raw diff alone can succeed even
    # when an object referenced by a tree is missing from the local store.
    payload = "".join(f"{oid}\n" for oid in ids).encode("ascii")
    lines = _git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                 stdin=payload).splitlines()
    if lines != [f"{oid} {kind}".encode("ascii") for oid in ids]:
        raise ValueError(f"missing or invalid git {kind} object")


@dataclass(frozen=True)
class _Change:
    path: str
    status: str
    old_mode: str
    new_mode: str
    old_id: str
    new_id: str


_RAW = re.compile(rb":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40}) ([0-9a-f]{40}) ([ADMT])")


def _changes(repo, base, head):
    for sha in (base, head):
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise ValueError("expected exact 40-hex commit SHA")
    ids = [base.lower(), head.lower()]
    _check_objects(repo, ids, "commit")
    _git(repo, "merge-base", "--is-ancestor", *ids)
    # Unfiltered recursive tree comparison covers every changed mode and
    # blob ID, including deletions and both paths of a move. No pathspec.
    raw = _git(repo, "diff", "--raw", "--no-renames", "-z", "--no-abbrev",
               "--no-ext-diff", "--no-textconv", "--no-relative", "--no-color",
               "--ignore-submodules=none", *ids, "--")
    if not raw:
        raise ValueError("empty git diff")
    fields = raw.split(b"\0")
    if fields.pop() or len(fields) % 2:
        raise ValueError("truncated git diff")
    records = iter(fields)
    for header, name in zip(records, records):
        match = _RAW.fullmatch(header)
        if not match or not name:
            raise ValueError("unknown git diff status or malformed record")
        old, new, before, after, status = (s.decode("ascii") for s in match.groups())
        if ((old == "000000") != (status == "A") or (new == "000000") != (status == "D")
                or (before == "0" * 40) != (status == "A")
                or (after == "0" * 40) != (status == "D")):
            raise ValueError("inconsistent git diff record")
        yield _Change(name.decode("utf-8"), status, old, new, before, after)


_ROOT_DOCS = {"README.md", "CHANGELOG.md", "CONTRIBUTING.md", "LICENSE.md"}
_DOC_SUFFIXES = (".md", ".rst", ".png", ".jpg", ".webp")
_BINARY_ASSET_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".bmp", ".pdf", ".zip",
    ".gz", ".tar", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".mp3", ".wav",
)
_TEST_ROOTS = {"tests", "test", "__tests__"}
_TEST_NAME = re.compile(r"(?:test_.*|.*_test)\.(?i:py)|.*_test\.(?i:go)|.*\.(?:test|spec)\.(?i:[tj]sx?)")
_FIXTURE_ROOTS = {"fixtures", "testdata"}
_FIXTURE_SUFFIXES = (".json", ".csv", ".md", ".xml", ".png", ".jpg", ".webp", ".golden", ".snap")
_AGENT_DIRS = {".claude", ".codex", ".gemini", ".t3", ".agent", ".agents", ".cursor",
               ".windsurf", "commands", "agents", "workflows", "prompts", "skills",
               "rules", "hooks", ".clinerules", ".kiro", ".roo", ".junie"}
_INSTRUCTION_PREFIXES = ("agents", "claude", "gemini")
_INSTRUCTION_NAMES = {"skill.md", "agent.md", "warp.md", "qwen.md", "crush.md",
                      ".cursorrules", ".windsurfrules", ".goosehints",
                      "conventions.md", "copilot-instructions.md"}
_ENFORCERS = ("verify_tier", "verify-tier", "review_gate", "review-gate",
              "review-round-limit", "review_round_limit", "hethor", "admission", "enforcer")
# Clavain's own guards: a change to one needs a human merge. Each decides whether
# a review is required or counts, which model, effort or account may run, or what
# is approved, or it is a source of policy or agent instructions. Every other file
# under scripts/ or hooks/ still needs independent review (TIER_1).
# config/not-guards.json gives the reason for every other file beside these, and
# tests/structural/test_verify_tier_guards.py fails when a file is in neither list.
_GUARDS = frozenset({
    "cmd/clavain-cli/authz.go",
    "cmd/clavain-cli/authz_sign.go",
    "cmd/clavain-cli/authz_token.go",
    "cmd/clavain-cli/compose.go",
    "cmd/clavain-cli/policy.go",
    "cmd/clavain-cli/prepare.go",
    "cmd/clavain-cli/prepare_worker.go",
    "cmd/clavain-cli/quality_gates.go",
    "cmd/clavain-cli/review.go",
    "cmd/clavain-cli/review_calibration.go",
    "cmd/clavain-cli/review_process_unix.go",
    "cmd/clavain-cli/review_process_windows.go",
    "cmd/clavain-cli/review_usage.go",
    "cmd/clavain-cli/review_worker.go",
    "cmd/clavain-cli/routing_calibration.go",
    "config/agent-instructions.md",
    "config/bb-integration.json",
    "config/codex-instructions.md",
    "config/default-policy.yaml",
    "config/experiment-profiles.json",
    "config/fleet-registry.yaml",
    "config/host-adapters.json",
    "config/policy.yaml.example",
    "config/roster-families.yaml",
    "config/routing.yaml",
    "hooks/gauge-gate-executor-spawn.sh",
    "hooks/hooks.json",
    "hooks/lib-verdict.sh",
    "hooks/lib.sh",
    "hooks/review-launch-gate.py",
    "scripts/_verification.py",
    "scripts/authz-init.sh",
    "scripts/bb-host.py",
    "scripts/bb-pool-eligibility.py",
    "scripts/bb-seat.py",
    "scripts/build-review-packet.py",
    "scripts/capacity-fallback.sh",
    "scripts/capacity.py",
    "scripts/claude-response.py",
    "scripts/claude_usage.py",
    "scripts/clavain_run_review.py",
    "scripts/codex-observed-model.py",
    "scripts/codex_pool.py",
    "scripts/collect-zaka.sh",
    "scripts/dispatch.sh",
    "scripts/dispatch_attribution.py",
    "scripts/flere-worker.py",
    "scripts/gates/_common.sh",
    "scripts/gates/bd-push-dolt.sh",
    "scripts/gates/bead-close.sh",
    "scripts/gates/git-push-main.sh",
    "scripts/gates/ic-publish-patch.sh",
    "scripts/lib-bb.sh",
    "scripts/lib-dispatch-audit.sh",
    "scripts/lib-fleet.sh",
    "scripts/lib-review-receipt.sh",
    "scripts/lib-routing.sh",
    "scripts/lib-ship-class.sh",
    "scripts/lib-ui-review-standards.sh",
    "scripts/lib-verdict.sh",
    "scripts/model_catalog.py",
    "scripts/move-review-round-authority.py",
    "scripts/native-readiness.py",
    "scripts/neon-authoring.py",
    "scripts/orchestrate.py",
    "scripts/pattern-f-verdict.sh",
    "scripts/plan-gauge-lint.py",
    "scripts/pool-headroom.py",
    "scripts/pool-headroom.sh",
    "scripts/pool_receipt.py",
    "scripts/provider-error-vocabulary.txt",
    "scripts/provider-errors.py",
    "scripts/provider_usage.py",
    "scripts/quality-gates-gate.sh",
    "scripts/read-routing-calibration.py",
    "scripts/readiness.py",
    "scripts/receipt-findings.py",
    "scripts/receipt_append.py",
    "scripts/review-packet-preamble.md",
    "scripts/review-role-preamble.md",
    "scripts/review-round-decision.py",
    "scripts/review-round.sh",
    "scripts/review_policy.py",
    "scripts/review_round_decision.py",
    "scripts/route-only-recovery.py",
    "scripts/route-spawn.sh",
    "scripts/routing-check.py",
    "scripts/routing-mode.sh",
    "scripts/sprint-gate.sh",
    "scripts/sync-agent-instructions.py",
    "scripts/sync-codex-instructions.py",
    "scripts/task-delivery.py",
    "scripts/tier-fallback-chain.py",
    "scripts/verification_runner.py",
})
# The list describes Clavain only, known by the first commit in its history. Any
# other repository keeps the wider rule: any scripts/ directory needs a human merge.
_CLAVAIN_ROOT = "431cf92c0074ecdff12d530f9ec419cfc533a89e"
# Names Python would import from a guard's own directory in place of the module
# the guard meant. A package or extension module wins over a sibling .py file.
# Python run inline by a shell guard searches the current directory, so the same
# names count at the repository root.
_SHADOW_DIRS = ("scripts", "hooks")
_SHADOW_NAMES = frozenset(
    {name.casefold() for name in sys.stdlib_module_names}
    | {"yaml", "sitecustomize", "usercustomize", "__pycache__"}
    | {path.split("/")[1][:-3] for path in _GUARDS if path.endswith(".py")})
_BUILD_NAMES = ("makefile", "dockerfile*", "docker-compose*", "*.sh", "*.bash", "*.zsh",
                "*.ps1", "*.service", "*.timer", "package.json", "pnpm-lock.yaml",
                "go.mod", "go.sum", "cargo.toml", "pyproject.toml", "cmakelists.txt",
                "runtime.txt", ".gitattributes", "pytest.ini", "conftest.py", "setup.*",
                "__init__.py")


def _instruction_root(parts):
    name = parts[-1]
    return (name.startswith(_INSTRUCTION_PREFIXES) or name in _INSTRUCTION_NAMES
            or not _AGENT_DIRS.isdisjoint(parts) or fnmatchcase(name, "llms*.txt")
            or (len(parts) >= 3 and parts[0] == ".github" and parts[1] == "instructions"
                and name.endswith(".instructions.md")))


def _class_b_path(path):
    parts = path.split("/")
    name = parts[-1]
    if (len(parts) < 2 or any(part.startswith(".") for part in parts)
            or any(part.lower() == "__mocks__" for part in parts[:-1])):
        return False
    if parts[0] in _TEST_ROOTS:
        return _TEST_NAME.fullmatch(name) is not None
    return parts[0] in _FIXTURE_ROOTS and name.endswith(_FIXTURE_SUFFIXES)


def _guard(folded):
    """Match a named guard, a stand-in for its directory, or an import shadow."""
    if folded in _GUARDS or any(path.startswith(folded + "/") for path in _GUARDS):
        return True
    top, _, rest = folded.partition("/")
    if top in _SHADOW_DIRS:
        return rest.split("/")[0].split(".")[0] in _SHADOW_NAMES
    # A plain directory such as cmd/ shadows nothing until it is a package.
    return top.split(".")[0] in _SHADOW_NAMES and (
        rest.startswith("__init__.") if rest else top.endswith((".py", ".pyc", ".so")))


def _uses_guard_list(repo, base):
    """Recognize Clavain by its history, which a change cannot rewrite.

    A shallow clone, a history joined to another project's, or a failed lookup
    keeps the wider rule.
    """
    try:
        roots = _git(repo, "rev-list", "--max-parents=0", base.lower())
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return roots.decode("ascii").split() == [_CLAVAIN_ROOT]


def _boundary(path, named=False):
    """Return (mandatory rule, human-owned) before applying any exceptions.

    With named, only listed guards make a scripts/ change human-owned.
    """
    folded = path.casefold()
    parts = folded.split("/")
    name = parts[-1]
    # A symlink can itself stand in for a protected directory.
    components = set(parts)
    if ((name.startswith(_INSTRUCTION_PREFIXES) and name.endswith(".md"))
            or name == "gates.json"
            or (_guard(folded) if named else "scripts" in components)
            or "/ci/fleet/" in f"/{folded}/"
            or any(p.startswith(("fleet-policy", "policy-v")) for p in parts)
            or any(marker in folded for marker in _ENFORCERS)):
        return "agents_policy_and_prompt_instructions", True
    if ("scripts" in components or _instruction_root(parts)
            or "/docs/plans/" in f"/{folded}/"):
        return "agents_policy_and_prompt_instructions", False
    if (components & {".github", "ci"}
            or any(p.startswith(("requirements", "constraints")) for p in parts)
            or any(fnmatchcase(name, p) for p in _BUILD_NAMES)):
        return "ci_and_deploy_scripts", False
    if "migrations" in components or "schema" in folded or name.endswith(".sql"):
        return "schemas_and_migrations", False
    if any(s in folded for s in ("auth", "sandbox", "confinement", "guard")):
        return "auth_security_and_sandboxes", False
    return None, False


_IMPORT = re.compile(r"""@(?:"([^"\n]+)"|'([^'\n]+)'|<([^>\n]+)>|([^\s<>"'\x60\]]+))""")
_LINK = re.compile(r"\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^()\s\\]|\([^()]*\))+))")
_DEFINITION = re.compile(r"^[ \t]*(?:[>*+-][ \t]+)*\[[^\]\n]+\]:\s*(?:<([^>\n]+)>|((?:\\.|[^\s\\])+))", re.M)
_HTML = re.compile(r"""\b(?:href|src)\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'=<>`]+))""", re.I)


def _references(text):
    # Scan independently because a Markdown label can itself contain an @.
    for pattern in (_IMPORT, _LINK, _DEFINITION, _HTML):
        for match in pattern.finditer(text):
            raw = next(group for group in match.groups() if group)
            if pattern is _IMPORT:
                # Imports are literal filenames, including percent escapes and '#'.
                if match[4]:
                    raw = raw.rstrip(".,:;)}")
                raw = raw.replace("\\", "/")
            else:
                raw = html.unescape(raw.strip())
                raw = re.split(r"[?#]", raw, maxsplit=1)[0]
                raw = re.sub(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]^_`{|}~ ])", r"\1", raw)
                raw = raw.replace("\\", "/")
                raw = unquote(raw, errors="replace")
            if raw and not re.match(r"^(?:[a-zA-Z][\w+.-]*:|//)", raw):
                yield raw.lower(), pattern is _IMPORT


def _prefixes(path):
    yield ""
    for match in re.finditer("/", path):
        yield path[:match.start()]
    if path:
        yield path


def _resolve(path, links, via=None):
    """Walk the pinned tree in order. A symlink changes what a later '..' means."""
    pending = deque(path.split("/"))
    resolved = []
    hops = 0
    while pending:
        part = pending.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                return None
            resolved.pop()
            continue
        candidate = "/".join([*resolved, part])
        if candidate not in links:
            resolved.append(part)
            continue
        hops += 1
        if hops > 40:
            raise ValueError("cyclic or excessive instruction symlinks")
        if via is not None:
            via.add(candidate)
        target = links[candidate]
        if target is None:
            return None
        if target.startswith("/"):
            resolved.clear()
        pending.extendleft(reversed(target.split("/")))
    return "/".join(resolved)


def _trace_instructions(roots, links, blobs, children, read):
    protected = {}
    queue = deque((source, 0) for source in roots)
    visited = set()
    while queue:
        source, depth = queue.popleft()
        resolved = _resolve(source, links)
        if not resolved:
            continue
        logical = posixpath.normpath(source)
        key = logical, resolved
        if key in visited:
            continue
        visited.add(key)
        protected[resolved] = False
        if resolved not in blobs and resolved not in children:
            continue
        if depth > 10:
            raise ValueError("instruction reference depth exceeds 10")
        if resolved in children:
            # A symlinked command directory makes every entry an instruction.
            for child in children[resolved]:
                queue.appendleft((posixpath.join(source, child), depth))
            continue
        if resolved.endswith(_BINARY_ASSET_SUFFIXES):
            continue
        content = read(blobs[resolved], allow_binary=True)
        if content is None:
            continue
        for ref, _is_import in _references(content):
            if ref.startswith("/"):
                trimmed = ref.lstrip("/")
                if trimmed:
                    queue.append((trimmed, depth + 1))
                continue
            # Slash commands, prompts, and nested links can resolve from file dir or repo root.
            parents = {posixpath.dirname(logical), posixpath.dirname(resolved), ""}
            for parent in parents:
                queue.append((posixpath.join(parent, ref), depth + 1))
    return protected


def _tree_protections(repo, sha, cache, named=False):
    """Map protected file/subtree targets to their human-review requirement."""
    raw = _git(repo, "ls-tree", "-r", "-z", sha.lower(), "--")
    records = raw.split(b"\0")
    if records.pop():
        raise ValueError("truncated git tree")
    blobs = {}
    links = {}
    children = defaultdict(set)
    instructions = []

    def read(oid, allow_binary=False):
        key = (oid, allow_binary)
        if key not in cache:
            raw_bytes = _git(repo, "cat-file", "-p", oid)
            if allow_binary:
                if b"\x00" in raw_bytes:
                    cache[key] = None
                else:
                    cache[key] = raw_bytes.decode("utf-8", errors="replace")
            else:
                cache[key] = raw_bytes.decode("utf-8")
        return cache[key]

    for record in records:
        header, filename = record.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        path = filename.decode("utf-8").lower()
        if not path or not re.fullmatch(r"[0-9a-f]{40}", oid):
            raise ValueError("malformed git tree entry")
        if mode == "160000" and kind == "commit":
            continue
        if kind != "blob" or mode not in ("100644", "100755", "120000"):
            raise ValueError("unexpected git tree mode")
        if path in links or path in blobs or path in children:
            raise ValueError("ambiguous case-insensitive git path")
        parts = path.split("/")
        parent = ""
        for part in parts:
            if parent in links or parent in blobs:
                raise ValueError("ambiguous case-insensitive git directory")
            children[parent].add(part)
            parent = posixpath.join(parent, part)
        if mode == "120000":
            target = read(oid)
            if posixpath.isabs(target):
                # Absolute filesystem links must actually point inside this repo.
                try:
                    normalized = Path(posixpath.normpath(target))
                    target = "/" + str(normalized.relative_to(repo))
                except ValueError:
                    target = None
            links[path] = target.lower() if target is not None else None
        else:
            blobs[path] = oid
        if _instruction_root(parts):
            instructions.append(path)

    protected = _trace_instructions(instructions, links, blobs, children, read)

    # Propagate protection through directory links, including nested links in
    # an aliased subtree and pre-existing production symlinks into docs/tests.
    tier2_roots = {"docs"} | _TEST_ROOTS | _FIXTURE_ROOTS
    root_docs_lower = {name.lower() for name in _ROOT_DOCS}
    human_links = set()
    pending = True
    while pending:
        pending = False
        for source in links:
            rule, human = _boundary(source, named)
            inherited = [protected[p] for p in _prefixes(source) if p in protected]
            prod_source = (source not in root_docs_lower
                           and source.split("/", 1)[0] not in tier2_roots)
            if not rule and not inherited and not prod_source:
                continue
            human |= any(inherited)
            resolved = _resolve(source, links, human_links if human else None)
            if not rule and not inherited and prod_source:
                if resolved and resolved.split("/", 1)[0] in tier2_roots:
                    if resolved not in protected:
                        protected[resolved] = False
                        pending = True
                continue
            for target in (source, resolved):
                if not target:
                    continue
                if target not in protected or (human and not protected[target]):
                    protected[target] = human
                    pending = True
    # Retargeting any link in a human-owned path also changes that path.
    # Mark these last so a directory hop does not taint unrelated siblings.
    protected.update(dict.fromkeys(human_links, True))
    return protected


def _classify(repo, changes, report):
    docs = set()
    tests = set()
    triggers = report["tier_1_trigger_files"]
    reasons = report["reasons"]
    report["files_inspected"] = len(changes)
    # Retain direct human boundaries even if a tree or instruction blob is missing.
    named = _uses_guard_list(repo, report["base_sha"])
    boundaries = {c.path: _boundary(c.path, named) for c in changes}
    report["human_enforcer_change"] = any(human for _, human in boundaries.values())
    cache = {}
    protections = [_tree_protections(repo, report[key], cache, named)
                   for key in ("base_sha", "head_sha")]
    for change in changes:
        path = change.path
        rule, human = boundaries[path]
        for prefix in _prefixes(path.lower()):
            for targets in protections:
                if prefix in targets:
                    rule = "agents_policy_and_prompt_instructions"
                    human |= targets[prefix]
        report["human_enforcer_change"] |= human
        if not rule:
            modes = {change.old_mode, change.new_mode} - {"000000"}
            if not path.isascii() or not path.isprintable() or "\\" in path:
                rule = "ambiguous_path"
            elif modes != {"100644"} or change.status == "T":
                rule = "non_regular_or_changed_mode"
            elif path in _ROOT_DOCS or (path.startswith("docs/") and path.endswith(_DOC_SUFFIXES)):
                docs.add(path)
            elif _class_b_path(path):
                if change.status == "A":
                    tests.add(path)
                else:
                    rule = "test_or_fixture_not_added"
            else:
                rule = "executable_or_production_code"
        if rule:
            triggers.append(path)
            reasons.append(f"matched_tier_1_rule:{rule} ({path})")

    count = len(changes)
    # Preserve known human-review triggers even if a referenced blob is missing.
    blobs = {oid for c in changes for mode, oid in
             ((c.old_mode, c.old_id), (c.new_mode, c.new_id))
             if mode not in ("000000", "160000")}
    if blobs:
        _check_objects(repo, sorted(blobs), "blob")
    # Class B requires every changed path to be a test or fixture, even when
    # the other path would qualify separately as documentation under Class A.
    if tests and len(tests) != count:
        if not triggers:
            triggers.extend(sorted(tests))
            reasons.append("matched_tier_1_rule:non_test_paths_changed")
        tests.clear()
    report["tier_2_eligible_files"] = len(docs | tests)
    if not triggers and count:
        report["prod_hashes_unchanged"] = True
        report["tier"] = "TIER_2"
        reasons.append("pure_docs" if len(docs) == count else "pure_tests_or_fixtures")


def classify_diff(repo_dir, base_sha, head_sha, policy_path, expected_policy_sha256=None):
    """Return the §3 report. Operational errors are TIER_1 with an error reason."""
    report = {
        "schema_version": "1.0", "policy_version": None, "policy_sha256": None,
        "base_sha": base_sha, "head_sha": head_sha, "tier": "TIER_1",
        "human_enforcer_change": False, "prod_hashes_unchanged": False,
        "reasons": [], "files_inspected": 0, "tier_2_eligible_files": 0,
        "tier_1_trigger_files": [],
    }
    try:
        policy, digest = load_ratified_policy(policy_path, expected_policy_sha256)
        report.update(policy_version=policy["schema_version"], policy_sha256=digest)
        repo_dir = Path(repo_dir).resolve(strict=True)
        top = _git(repo_dir, "rev-parse", "--show-toplevel").removesuffix(b"\n")
        if not top or Path(os.fsdecode(top)).resolve(strict=True) != repo_dir:
            raise ValueError("repo_dir must be the git repository root")
        changes = list(_changes(repo_dir, base_sha, head_sha))
        _classify(repo_dir, changes, report)
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        report["reasons"].append(f"error: {exc}")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ("repo", "base", "head", "policy"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--expected-policy-sha256")
    args = parser.parse_args(argv)
    report = classify_diff(args.repo, args.base, args.head, args.policy, args.expected_policy_sha256)
    print(json.dumps(report, ensure_ascii=True))
    return 2 if any(r.startswith("error:") for r in report["reasons"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
