#!/usr/bin/env python3
"""Review-by-risk trial policy: decide how much review a change gets.

Reads `reasoning.review_policy` from config/routing.yaml. It only lowers the number
of review rounds or skips cross-lab review for low-risk changes; it never changes
which seat reviews, the frontier floors or reviewer independence.

The window is in Pacific time (America/Los_Angeles). Outside the trial window, or with enabled: false, or CLAVAIN_REVIEW_POLICY=off,
every change is `full` and the 3-fix-round + 1-confirm cap applies as before.

  review_policy.py decide --raw [--config FILE] < git-diff-raw-z
      prints JSON: {"class", "action", "max_rounds", "trial_active", "reason"}
      action: full | one-round | skip
  review_policy.py paths < git-diff-raw-z
      prints JSON with changed paths and whether any protected file modes changed
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

try:
    import zoneinfo
except ImportError:  # pragma: no cover
    zoneinfo = None

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "routing.yaml"

# Keep-list. Every pattern is a place where a missed defect is expensive, so
# a match here always wins over the skip classes. Widening is safe; narrowing
# removes a surface from full review (tests/structural/test_review_policy.py).
KEEP_RE = re.compile("|".join([
    r"(^|/)(AGENTS|CLAUDE)\.md$",                                  # instruction files
    r"(^|/)SKILL(-compact)?\.md$",
    r"(^|/)(commands|agents)/[^/]+\.md$",
    r"(^|/)\.claude/",
    r"(^|/)\.codex/",
    r"(^|/)hooks?/", r"(^|/)hooks\.json$",                          # hooks
    r"settings[^/]*\.(json|ya?ml|toml)$", r"(^|/)permissions?[^/]*\.",
    r"(^|/)\.github/workflows/",                                    # CI workflows
    r"(^|/)(Makefile|Rakefile|CMakeLists\.txt|Dockerfile(\.[^/]+)?)$", r"(^|/)(ci|\.ci)/",
    r"\.(dockerfile|tf|tfvars)$", r"(^|/)build\.(mjs|cjs)$",
    r"(^|/)(install|release|publish|deploy|bump|sign)[^/]*\.(sh|py|ts|js|ya?ml)$",
    r"(^|/)(scripts|bin)/[^/]*(release|publish|install|deploy|sign)[^/]*$",
    r"(^|/)plugin\.json$", r"(^|/)marketplace[^/]*\.json$",         # releases and publishes
    r"(^|/)config/", r"(^|/)units/", r"(^|/)schemas?/",             # configuration, units and schemas
    r"(^|/)(test_)?review[-_](policy|round_limit)",                    # gate and its regression tests
    r"dispatch|routing|gate",
    r"instruction", r"contract",                                    # managed operating contract and instruction text
    r"(^|/)docs/canon/",                                            # canon: routing and reasoning rules
    r"(^|/)policies/",                                              # fleet instruction and approval files
    r"(^|/)[^/]*(standing[-_]approvals?|approvals?[-_](index|root|archive)|instruction[-_]files?)[^/]*$",
    r"(^|/)(review-by-risk|batch-lane|handoff-scripts|ops-hygiene|decision-cards|one-shot-lane|vizier-[^/]*|coordinator-[^/]*)\.md$",
    r"(^|/)scripts/(dispatch|lib-routing|route|review|lib-review|orchestrate|lib-gates|gate)[^/]*",  # dispatch, routing, review gates
    r"(^|/)(dispatch|routing|review-round|review_round)[^/]*\.(sh|py)$",
    r"migrat", r"(^|/)schema[^/]*\.", r"\.sql$", r"(^|/)versions?/",  # migrations
    r"(^|/)saves?(/|[-_.])", r"save[-_]?(format|schema|game|data|file)", r"serializ",
    r"(^|/)(auth|oauth|authn|authz|login|signin|sign-in|session)[^/]*",  # sign-ins
    r"credential", r"secret", r"token", r"keychain", r"\.pem$", r"\.key$",
    r"middleware|security|key[-_]?(store|ring)", r"(^|/)CODEOWNERS$",
    r"(^|[/_.-])(acl|rbac)([/_.-]|$)",
    r"(^|/)scripts/(lib-|clavain_selector/|clavain-select|authz|capacity|pool|provider|burn|codex-|clodex|bb-|check-instruction|sync-|startup|native-readiness|token|verify-config|gates/)",  # service budgets, approvals, fleet and instruction sync
    r"(^|/)\.[^/]+/", r"(^|/)bin/", r"(^|/)server/", r"(^|/)systemd/", r"\.(service|timer|socket|plist)$",  # hidden config dirs, executables, services
    r"sudoers", r"cron", r"(^|/)[^/]*ssh", r"converge", r"allow", r"denylist", r"autoMode",       # permission and host-control writers
    r"jev", r"egress", r"fleet", r"approv", r"entitle", r"selector",
    r"billing", r"payment", r"stripe", r"invoice", r"checkout", r"spend", r"quota", r"budget",
    r"(^|[/_.-])(pay|charge|wallet|ledger)([/_.-]|$)",
    r"(^|/)\.[^/]+$",                                              # hidden metadata
    r"(^|/)(scripts|tools|vendor|generated|node_modules)/",
    r"(^|/)cmd/clavain-cli/", r"(^|/)(prompts|skills)/",
    r"(^|/)(GEMINI|SOUL|USER|MEMORY)\.md$",
    r"(^|/)(Justfile|Taskfile|Procfile|Containerfile|Gemfile|Pipfile|go\.(mod|sum|work)|Cargo\.(lock|toml)|requirements[^/]*\.txt)$",
    r"\.(sh|bash|zsh|fish|ps1|bat|cmd|jsonc?|ya?ml|toml|lock)$",
    r"(^|/)(gradle(?:w|\.properties)|build\.gradle(?:\.kts)?|pom\.xml|composer\.lock|bun\.lockb)$",
    r"(^|/)(vite|webpack|rollup|esbuild|babel|eslint|prettier|jest|vitest|playwright|postcss|tailwind)\.config\.",
    r"(^|/)(password|sign[-_]?up|api[-_]?keys?|settings|config|crypto|admin|subscription|refund|pricing|server|api)([./_-]|$)",
    r"[-_]hook\.", r"(^|/)(conftest\.py|pytest\.ini|tox\.ini)$",
    r"(^|/)(README|LICENSE|CHANGELOG)\.(py|js|ts|rb|go|rs)$",
]), re.IGNORECASE)

DOC_RE = re.compile(r"(^|/)docs?/.*\.(md|mdx|rst|adoc|txt)$|^(README|CHANGELOG|LICENSE)(\.(md|rst|txt|adoc))?$", re.IGNORECASE)
TEST_RE = re.compile(r"(^|/)(tests?|__tests__|e2e)/[^/]+(/[^/]+)*\.[a-z0-9]+$|\.(test|spec)\.[a-z]+$|(^|/)test_[^/]*\.py$|_test\.(go|py)$", re.IGNORECASE)
LEGACY_ROUTINE = {"styles/theme.css", "ui/spacing.css"}
REGULAR_MODES = {b"000000", b"100644"}


def diff_paths(raw):
    """Read git diff --raw -z --no-renames for two commits."""
    fields = raw.split(b"\0")
    if fields.pop() or len(fields) % 2:
        raise ValueError("invalid Git raw diff")
    paths = []
    protected_modes = False
    for header, name in zip(fields[::2], fields[1::2]):
        match = re.fullmatch(rb":([0-7]{6}) ([0-7]{6}) [0-9a-f]+ [0-9a-f]+ [ADMT]", header)
        if not match or not name:
            raise ValueError("invalid Git raw diff entry")
        # Preserve the bytes of non-UTF-8 names as escapes. The classifier
        # treats backslashes as ambiguous, so the escaped names get full review.
        paths.append(name.replace(b"\\", b"\\\\").decode("utf-8", "backslashreplace"))
        old, new = match.groups()
        protected_modes |= not {old, new} <= REGULAR_MODES
    return {"paths": sorted(paths), "protected_modes": protected_modes}

def load_policy(config=None):
    import yaml
    path = Path(config or os.environ.get("CLAVAIN_ROUTING_POLICY") or DEFAULT_CONFIG)
    with path.open() as stream:
        data = yaml.safe_load(stream) or {}
    policy = (data.get("reasoning") or {}).get("review_policy")
    return policy if isinstance(policy, dict) else None


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("merge_day must be a YYYY-MM-DD string")
    return datetime.date.fromisoformat(value)


SKIP_CLASSES = {"text-only", "doc-only", "test-only", "one-shot-prototype"}
KEEP_CATEGORIES = {"spend", "credentials", "sign-ins", "payments", "save-formats-and-migrations",
                   "releases-and-publishes", "instruction-files", "hooks", "ci-workflows"}


def valid_policy(policy):
    """True only for a complete, well-formed block. Anything else is not an active trial (full review)."""
    if not isinstance(policy, dict):
        return False
    routine = policy.get("routine")
    if not isinstance(routine, dict):
        return False
    limit = routine.get("max_rounds")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit != 1:
        return False  # the trial is defined as exactly one routine round
    levels = routine.get("second_round_if_severity")
    if not isinstance(levels, list) or not levels or not all(isinstance(x, str) and x.strip() for x in levels):
        return False
    skips = policy.get("skip_classes")
    if not isinstance(skips, list) or not skips or not set(skips) <= SKIP_CLASSES:
        return False
    keep = policy.get("keep_list")
    if not isinstance(keep, list) or not all(isinstance(x, str) for x in keep) or set(keep) != KEEP_CATEGORIES or len(keep) != len(KEEP_CATEGORIES):
        return False  # every keep-list category must be named, nothing else
    if policy.get("enabled") not in (True, False):
        return False
    for key in ("trial", "bead"):
        if not isinstance(policy.get(key), str) or not policy[key].strip():
            return False
    for key in ("merge_day",):
        if key not in policy:
            return False
    return True


def today_pacific():
    """Today's date in America/Los_Angeles, the zone the window is stated in. None if the zone is unreadable."""
    try:
        return datetime.datetime.now(zoneinfo.ZoneInfo("America/Los_Angeles")).date()
    except Exception:  # missing tz data: never guess, the trial is then not active
        return None


def trial_active(policy, today=None):
    """True only from merge_day through merge_day + 13 days inclusive (or through extended_through, if later)
    with the trial enabled and the block complete. A malformed extended_through means no trial."""
    if not valid_policy(policy) or policy.get("enabled") is not True:
        return False
    if os.environ.get("CLAVAIN_REVIEW_POLICY", "").lower() in ("off", "0", "false", "no"):
        return False
    try:
        first = _day(policy["merge_day"])
        last = first + datetime.timedelta(days=13)
        if policy.get("extended_through") is not None:
            extended = _day(policy["extended_through"])
            if extended < first:
                return False  # an extension before the start is malformed: full review
            last = max(last, extended)
    except (KeyError, ValueError, TypeError):
        return False  # an unreadable window is never an active trial
    today = today or today_pacific()
    if today is None:
        return False
    return first <= today <= last


def ambiguous(path):
    """A path git would never print for a plain file: do not guess, keep full review."""
    return ("\\" in path or path.startswith("/") or "\x00" in path or path.startswith('"')
            or any(part in ("", ".", "..") for part in path.split("/"))
            or any(ord(c) < 32 or ord(c) == 127 for c in path) or path != path.strip())


def classify_paths(paths, prototype=False, *, protected_modes=False, legacy=False):
    """Return (class, reason). Classes: keep, routine, doc-only.

    Legacy name-only evidence cannot admit paths newly eligible for routine review."""
    if not isinstance(paths, (list, tuple)):
        return "keep", "path list is not a list; unclassifiable changes keep full review"
    if any(not isinstance(p, str) for p in paths):
        return "keep", "non-string path entry; unclassifiable changes keep full review"
    paths = [p for p in paths if p != ""]
    if not paths:
        return "keep", "no changed paths on record; unclassifiable changes keep full review"
    odd = [p for p in paths if ambiguous(p)]
    if odd:
        return "keep", f"ambiguous path (backslash, absolute, dot segment or control character): {odd[0]!r}; unclassifiable changes keep full review"
    if protected_modes:
        return "keep", "symlink, submodule or executable mode change"
    # Test and harness changes can disable verification; path names cannot prove
    # that they are independent of the review gate. Keep them all in full review.
    hit = [p for p in paths if KEEP_RE.search(p) or TEST_RE.search(p)]
    if hit:
        return "keep", f"keep-list path: {hit[0]}"
    if legacy and any(p not in LEGACY_ROUTINE and not DOC_RE.search(p) for p in paths):
        return "keep", "name-only evidence outside the original review-by-risk classes"
    if all(DOC_RE.search(p) for p in paths):
        return "doc-only", "every path is documentation"
    return "routine", "no changed path or file mode matched the protected list"


def decide(paths, policy, prototype=False, today=None, *, protected_modes=False, legacy=False):
    policy = policy or {}
    klass, why = classify_paths(paths, prototype, protected_modes=protected_modes, legacy=legacy)
    active = trial_active(policy, today)
    if not active:
        return dict(**{"class": klass}, action="full", max_rounds=3, trial_active=False,
                    reason="trial not active; full review and the 3+1 round cap")
    if klass == "keep":
        return dict(**{"class": klass}, action="full", max_rounds=3, trial_active=True, reason=why)
    if klass in (policy.get("skip_classes") or []):
        return dict(**{"class": klass}, action="skip", max_rounds=0, trial_active=True,
                    reason=why + "; author's check, tests and CI carry it")
    return dict(**{"class": klass}, action="one-round", max_rounds=1, trial_active=True,
                reason=why + "; one round, a second only after a high-severity finding")


def is_high(severity, policy):
    """Unknown or missing severity counts as high: a missing label may only add a round."""
    if not valid_policy(policy):
        return True
    levels = {x.lower() for x in policy["routine"]["second_round_if_severity"]}
    if not isinstance(severity, str) or not severity.strip():
        return True
    head = re.split(r"[\s(/,:;-]", severity.strip(), 1)[0].lower()
    if head in levels:
        return True
    return head not in {"p2", "p3", "p4", "medium", "low", "info", "informational", "nit", "note", "minor"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--prototype", action="store_true", help="legacy compatibility flag; does not change review classification")
    d.add_argument("--config")
    d.add_argument("--raw", action="store_true", help="read git diff --raw -z --no-renames")
    sub.add_parser("paths", help="extract changed paths and mode evidence from a raw Git diff")
    args = parser.parse_args(argv)
    raw = sys.stdin.buffer.read()
    if args.cmd == "paths" or args.raw:
        try:
            changes = diff_paths(raw)
        except ValueError as exc:
            parser.error(str(exc))
        if args.cmd == "paths":
            print(json.dumps(changes))
            return 0
    else:
        changes = {"paths": [], "protected_modes": False}
    print(json.dumps(decide(**changes, policy=load_policy(args.config), prototype=args.prototype), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
