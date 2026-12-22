#!/usr/bin/env -S python3 -I
"""Offline review admission and merge decisions. No dispatch or merge side effects.

Use a trusted state directory, immutable repo ID, ratified policy, classifier,
quota collector and CI/observed identity inputs. Digests detect damage, not
forgery by a writer with access to that directory. Use --repo-dir for decisions.
External tier JSON and simulated consumption time require CLAVAIN_ALLOW_TEST_HOOKS=1.
Every quota snapshot requires observed_utc. Neon uses the canonical google
provider's quota and windows. Default max_quota_age_seconds is 300.
Exit 0 for success, 1 for denial, 2 for invalid inputs or unavailable evidence,
3 for ALLOW_HUMAN_MERGE_ONLY.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading

import yaml


SHA = re.compile(r"[a-f0-9]{40}", re.ASCII)
DIGEST = re.compile(r"[a-f0-9]{64}", re.ASCII)
WORK_KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}", re.ASCII)
SECRET = re.compile(
    r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|xoxb-[A-Za-z0-9-]+|"
    r"AIza[0-9A-Za-z_-]{20,}|gh[pousr]_|github_pat_|bearer\s|(?:auth_token|api_key|\bpassword)\s*=|"
    r"Authorization:\s*Basic\b", re.IGNORECASE | re.ASCII)
PROVIDERS = {"claude": "anthropic", "codex": "openai", "google": "google", "neon": "google"}
MODELS = {"anthropic": "claude-", "openai": "gpt-", "google": "gemini-"}
NEGATIVE = ("FAIL", "UNKNOWN", "SAFETY_REFUSAL")
VERDICTS = ("PASS", "PASS WITH NOTES", *NEGATIVE)
UNATTESTED = "pinned_adapter_identity"
# Where the served model and effort of a passing review come from. A receipt
# without this field predates it: it stays readable but cannot clear a merge.
EVIDENCE_SCHEMA = 1
EVIDENCE_SOURCES = ("provider-record", "custom-adapter")
INVARIANTS = {
    "no_unapproved_paid_spend", "independent_review_before_live",
    "reversible_backup_before_live_swap", "honor_provider_safety_refusals",
    "data_and_credential_confinement", "explicit_authorization_for_irreversible_effects",
    "human_owned_enforcers",
}


class Denied(ValueError):
    """A policy or state precondition was not satisfied."""


class InvalidInput(ValueError):
    """Invalid arguments or malformed evidence, distinct from a policy denial."""


def validate(condition, reason):
    if not condition:
        raise InvalidInput(reason)


def require(condition, reason):
    if not condition:
        raise Denied(reason)


def integer(value, minimum=0, maximum=None):
    validate(type(value) is int and value >= minimum and
            (maximum is None or value <= maximum), "invalid_integer")
    return value


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def utc(value):
    validate(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)",
        value, re.ASCII), "invalid_utc")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def timestamp(when):
    return when.isoformat().replace("+00:00", "Z")


def unique(pairs):
    result = {}
    for name, value in pairs:
        if not isinstance(name, str) or name in result:
            raise ValueError("invalid or duplicate key")
        result[name] = value
    return result


class PolicyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        return unique(self.construct_pairs(node, deep=deep))


def forbidden_models(policy):
    prefixes = set()
    for section, name in (("private_builds", "forbidden_primary_models"),
                          ("execution_routing", "forbidden_models_primary_and_fallback")):
        banned = policy.get(section, {}).get(name, [])
        validate(isinstance(banned, list) and all(map(nonblank, banned)), "invalid_model_policy")
        prefixes.update(value.strip().lower() for value in banned)
    return prefixes


def load_policy(path):
    """Validate the policy fields used by this gate and bind the exact file bytes."""
    raw = Path(path).read_bytes()
    try:
        p = yaml.load(raw, Loader=PolicyLoader)
        version = p["schema_version"]
        validate(p["status"] == "ratified" and re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", version, re.ASCII)
                and tuple(map(int, version.split("."))) >= (1, 1), "invalid_policy_version")
        utc(p["operator_ratification_utc"])
        rules = unique((x["id"], x["rule"]) for x in p["hard_invariants"])
        validate(rules.keys() == INVARIANTS and all(map(nonblank, rules.values()))
                and "hard_invariant_or_enforcer_changes" in p["escalation_boundary"]["escalate_to_mk_only"],
                "invalid_invariants")
        tiers = p["verification_tiers"]
        low = tiers["tier_2_automated_isolated_verification_only"]
        validate(tiers["mode"] == "mechanically_path_gated_two_tier"
                and tiers["self_classification_by_author_allowed"] is False
                and tiers["tier_1_mandatory_cross_lab_review"]
                and low["require_git_diff_path_verification"] is True
                and low["require_isolated_ci_or_sandbox_pass"] is True
                and set(low["allowlist"]) == {"pure_docs_outside_agents_policy_and_prompts",
                                             "pure_test_or_fixture_additions_with_unchanged_prod_hashes"},
                "invalid_tiers")
        validate({"gpt-6.2-astra", "gpt-6.2-sol"} <= forbidden_models(p), "invalid_model_policy")
        reserves = p["review_reserves"]
        providers = reserves["providers"]
        c, o = providers["claude"], providers["codex"]
        integer(reserves["governor_max_level"], 0, 0)
        validate(reserves["extra_credit_counted"] is False
                and c["mode"] == "aggregate_pool_headroom_points"
                and c["require_matching_plan_tiers"] is True
                and c["extra_usage_required"] == "rejected"
                and c["allow_individual_account_below_floor"] is True
                and o["mode"] == "single_account_headroom_points"
                and o["extra_credit_counted"] is False
                and o["extra_usage_allowed_when_headroom_sufficient"] is True, "invalid_reserve_policy")
        integer(c["accounts_in_pool"], 3, 3)
        integer(c["pool_scale_points"], 300, 300)
        integer(c["pool_floor_points"], 30, 300)
        for key, minimum in (("commitments_and_lag_points", 10), ("review_allowance_points", 10),
                             ("per_inflight_points", 5)):
            integer(c["deductions_once_per_pool_points"][key], minimum)
        integer(o["account_scale_points"], 100, 100)
        integer(o["floor_points"], 10, 100)
        google = providers.get("google", {})
        integer(google.get("floor_points", 10), 10, 100)
        integer(reserves.get("max_quota_age_seconds", 300), 1)
        for provider in (c, o, google):
            for key in ("max_quota_age_seconds", "max_age_seconds"):
                if key in provider:
                    integer(provider[key], 1)
    except (KeyError, TypeError, AttributeError, yaml.YAMLError, RecursionError) as exc:
        raise ValueError("invalid policy") from exc
    return dict(p, policy_sha256=sha256(raw).hexdigest())


def model_check(provider, model, policy=None):
    family = PROVIDERS.get(provider)
    require(family and isinstance(model, str), "model_provider_mismatch")
    banned = forbidden_models(policy) if policy else set()
    normalized = model.strip().lower()
    require(not re.match(r"gpt-0*6[._-]0*2", normalized)
            and not normalized.startswith(tuple(banned)), "forbidden_model")
    require(re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)+", model, re.ASCII)
            and model.startswith(MODELS[family]), "model_provider_mismatch")
    return family


def independent(producer, reviewer, provider, model):
    require(producer in MODELS and reviewer == model_check(provider, model)
            and producer != reviewer, "independent_review_required")


def check_reserves(policy, reviewer_provider, quota_snapshot):
    """Return verified point totals or raise ValueError. No paid credit enters the math."""
    q = quota_snapshot
    r = policy["review_reserves"]
    providers = r["providers"]
    validate(reviewer_provider in PROVIDERS and isinstance(q, dict), "invalid_quota")
    for key in ("provider", "reviewer_provider"):
        if key in q:
            require(isinstance(q[key], str) and PROVIDERS.get(q[key]) == PROVIDERS[reviewer_provider],
                    "quota_provider_mismatch")
    require(integer(q.get("governor_level")) <= r["governor_max_level"], "governor_active")
    require(q.get("extra_credit_counted", False) is False, "extra_credit_counted")
    require(q.get("stale", False) is False and q.get("fresh", True) is True, "stale_quota")
    for key in ("reviewer_model", "model"):
        if key in q:
            model_check(reviewer_provider, q[key], policy)
    google = PROVIDERS[reviewer_provider] == "google"
    config = providers.get("google", {}) if google else providers[reviewer_provider]
    max_age = config.get("max_quota_age_seconds",
                         config.get("max_age_seconds", r.get("max_quota_age_seconds", 300)))
    age = datetime.now(timezone.utc) - utc(q.get("observed_utc"))
    require(0 <= age.total_seconds() <= integer(max_age, 1), "stale_quota")
    if google:
        windows = {key: integer(q.get(key), 0, 100)
                   for key in ("weekly_remaining_points", "five_hour_remaining_points")}
        require(min(windows.values()) >= config.get("floor_points", 10), "below_floor")
        return windows
    if reviewer_provider == "codex":
        validate(q.get("extra_usage") in ("allowed", "rejected"), "invalid_extra_usage")
        net = integer(q.get("remaining_points"), 0, config["account_scale_points"])
        floor = config["floor_points"]
    else:
        accounts = q.get("accounts")
        validate(isinstance(accounts, list) and len(accounts) == config["accounts_in_pool"],
                "invalid_pool_size")
        total = 0
        for a in accounts:
            require(isinstance(a, dict) and nonblank(a.get("plan_tier"))
                    and a["plan_tier"] == accounts[0]["plan_tier"], "plan_tier_mismatch")
            validate(a.get("extra_usage") == config["extra_usage_required"]
                    and a.get("extra_credit_counted", False) is False, "invalid_extra_usage")
            total += integer(a.get("remaining_points"), 0, 100)
        d = config["deductions_once_per_pool_points"]
        net = (total - d["commitments_and_lag_points"] - d["review_allowance_points"]
               - d["per_inflight_points"] * integer(q.get("inflight_count")))
        floor = config["pool_floor_points"]
    require(net >= floor, "below_floor")
    return {"net_points": net}


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(obj):
    return sha256(encode(obj)).hexdigest()


def read_json(path):
    validate(stat.S_ISREG(path.lstat().st_mode), "unsafe_file")
    data = json.loads(path.read_bytes(), object_pairs_hook=unique)
    validate(isinstance(data, dict), "expected_object")
    return data


def validate_tier(args, policy):
    validate(SHA.fullmatch(args.base_sha) and args.base_sha != args.head_sha, "invalid_base")
    if args.repo_dir is not None:
        # Isolated Python omits the script directory. Import only from the trusted
        # gate installation, never from the candidate checkout.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            import clavain_verify_tier
        finally:
            sys.path.pop(0)
        repo = args.repo_dir.resolve(strict=True)
        t = clavain_verify_tier.classify_diff(repo, args.base_sha, args.head_sha, args.policy)
    else:
        validate(args.allow_external_tier_json and args.tier_json is not None,
                "external_tier_requires_opt_in")
        t = read_json(args.tier_json)
    for key in ("reasons", "tier_1_trigger_files"):
        validate(isinstance(t[key], list) and all(map(nonblank, t[key])), "invalid_tier")
    validate(not any(reason.lstrip().lower().startswith("error:") for reason in t["reasons"]),
            "classifier_error")
    validate(t["base_sha"] == args.base_sha and t["head_sha"] == args.head_sha
            and t["policy_sha256"] == policy["policy_sha256"]
            and t["policy_version"] == policy["schema_version"] and t["schema_version"] == "1.0",
            "tier_binding_mismatch")
    validate(t["tier"] in ("TIER_1", "TIER_2") and type(t["human_enforcer_change"]) is bool
            and type(t["prod_hashes_unchanged"]) is bool, "invalid_tier")
    count = integer(t["files_inspected"], 1)
    eligible = integer(t["tier_2_eligible_files"], 0, count)
    if t["tier"] == "TIER_2":
        validate(eligible == count and not t["tier_1_trigger_files"] and t["prod_hashes_unchanged"]
                and not t["human_enforcer_change"], "inconsistent_tier_2")
    if args.repo_dir is not None:
        # Use the classifier's Git environment (no replace refs or lazy fetches).
        tree = clavain_verify_tier._git(repo, "rev-parse", "--verify",
                                       args.head_sha + "^{tree}").decode("ascii").strip()
        validate(args.tree_sha is None or args.tree_sha == tree, "tree_mismatch")
        args.tree_sha = tree
    validate(args.tree_sha and SHA.fullmatch(args.tree_sha), "invalid_tree")
    return t


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(encode(data) + b"\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            sync_directory(path.parent)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def directory_exists(directory, create=False, parents=False):
    if not present(directory):
        if not create:
            return False
        directory.mkdir(mode=0o700, parents=parents, exist_ok=True)
        sync_directory(directory.parent)
    require(stat.S_ISDIR(directory.lstat().st_mode), "unsafe_state_directory")
    return True


@contextmanager
def directory_lock(path, exclusive):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def tree_dir(args):
    return args.state_dir / "trees" / args.repo_id / args.tree_sha


@contextmanager
def commit_lock(args):
    """Always lock repository, tree, then one head at a time. Merge checks are read-only."""
    root = args.state_dir
    repo = root / "commits" / args.repo_id
    creating = args.command == "admit"
    readonly = args.command == "check-merge"
    publishing = args.command == "record-receipt" and args.verdict == "SAFETY_REFUSAL"
    head = repo / args.head_sha
    admission_snapshot = None
    yielded = False
    try:
        for directory in (root, repo.parent, repo):
            if not directory_exists(directory, creating, parents=directory == root):
                require(readonly, "unknown_admission")
                yielded = True
                yield None
                return
        with directory_lock(repo, publishing):
            if not creating and not readonly:
                # Discover the immutable tree from an atomic snapshot. The operation
                # revalidates the admission and its status under both locks.
                require(directory_exists(head) and directory_exists(head / "admissions"),
                        "unknown_admission")
                admission_snapshot = load_admission(args, head, args.admission_id)
                args.tree_sha = admission_snapshot["tree_sha"]
            tree = tree_dir(args)
            if not all(directory_exists(d, creating) for d in (tree.parent.parent, tree.parent, tree)):
                require(readonly, "missing_tree_state")
                with head_lock(args, head) as commit:
                    yielded = True
                    yield commit
                return
            with directory_lock(tree, not readonly):
                if creating:
                    check_refusals(args, args.tree_sha, args.work_key)
                    check_negative(args)
                    check_tree_admission(args, repo, tree)
                with head_lock(args, head) as commit:
                    yielded = True
                    yield commit
    except OSError:
        if not yielded and publishing:
            _handle_pre_yield_refusal_oserror(args, head, admission_snapshot)
        raise


@contextmanager
def head_lock(args, commit, existing=False):
    creating = args.command == "admit" and not existing
    readonly = args.command == "check-merge"
    if not directory_exists(commit, creating):
        require(readonly, "unknown_admission")
        yield None
        return
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(commit / ".lock", flags | (os.O_CREAT if creating else 0), 0o600)) as lock:
        require(stat.S_ISREG(os.fstat(lock.fileno()).st_mode), "unsafe_lock")
        fcntl.flock(lock, fcntl.LOCK_SH if readonly else fcntl.LOCK_EX)
        for directory in (commit / "admissions", commit / "receipts"):
            require(directory_exists(directory, creating), "missing_state_directory")
        yield commit


def refusal_markers(args, tree, work_key, create=False):
    for group, key in (("commits", args.head_sha), ("trees", tree), ("work_keys", work_key)):
        if key is None:
            continue
        leaf = args.state_dir / group / args.repo_id / key
        if all(directory_exists(d, create) for d in (leaf.parent.parent, leaf.parent, leaf)):
            yield leaf / "safety_refusal.json"


def refusal_log_path(args):
    return args.state_dir / "refusals" / args.repo_id / "safety_refusals.jsonl"


_REFUSAL_LOCK_STATE = threading.local()


def _reject_constant(_):
    raise ValueError("nonfinite number")


@contextmanager
def refusal_log_lock(args, exclusive=True):
    """Leaf advisory lock on refusals/<repo>/.lock (re-entrant within a thread)."""
    refusals_dir = refusal_log_path(args).parent
    held = getattr(_REFUSAL_LOCK_STATE, "held", None)
    if held is None:
        held = {}
        _REFUSAL_LOCK_STATE.held = held
    key = (os.getpid(), str(refusals_dir))
    current = held.get(key)
    if current is not None and (current[1] or not exclusive):
        held[key] = (current[0] + 1, current[1])
        try:
            yield
        finally:
            count, mode_ex = held[key]
            if count <= 1:
                del held[key]
            else:
                held[key] = (count - 1, mode_ex)
        return
    if exclusive:
        for d in (refusals_dir.parent, refusals_dir):
            directory_exists(d, create=True)
    lock_path = refusals_dir / ".lock"
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(lock_path, flags)
    except FileNotFoundError:
        if exclusive:
            try:
                fd = os.open(lock_path, flags | os.O_CREAT, 0o600)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EROFS, errno.EPERM):
                    raise
                fd = os.open(refusals_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        else:
            fd = os.open(refusals_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = os.fstat(fd).st_mode
        require(stat.S_ISREG(mode) or stat.S_ISDIR(mode), "unsafe_lock")
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        held[key] = (1, exclusive)
        try:
            yield
        finally:
            held.pop(key, None)
    finally:
        os.close(fd)


def ensure_refusal_log(args):
    log = refusal_log_path(args)
    for d in (log.parent.parent, log.parent):
        directory_exists(d, create=True)
    created_any = False
    for target in (log, log.parent / ".lock"):
        created = not present(target)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            require(stat.S_ISREG(os.fstat(fd).st_mode), "unsafe_file")
            if created:
                os.fsync(fd)
                created_any = True
        finally:
            os.close(fd)
    if created_any:
        sync_directory(log.parent)
    return log


def _read_refusal_log_unlocked(args):
    log = refusal_log_path(args)
    if not all(directory_exists(d, False) for d in (log.parent.parent, log.parent)):
        return []
    if not present(log):
        return []
    validate(stat.S_ISREG(log.lstat().st_mode), "unsafe_file")
    raw = log.read_bytes()
    if not raw:
        return []
    validate(raw.endswith(b"\n"), "corrupt_refusal_log")
    records = []
    for line in raw.split(b"\n")[:-1]:
        validate(bool(line), "corrupt_refusal_log")
        record = json.loads(line.decode("utf-8"), object_pairs_hook=unique,
                            parse_constant=_reject_constant)
        validate(isinstance(record, dict), "expected_object")
        verify(record, "receipt_sha256")
        validate(record.get("verdict") == "SAFETY_REFUSAL", "invalid_receipt_sha256")
        validate(record.get("repo_id") == args.repo_id, "invalid_receipt_sha256")
        validate(isinstance(record.get("head_sha"), str) and SHA.fullmatch(record["head_sha"]),
                 "invalid_receipt_sha256")
        validate(isinstance(record.get("admission_id"), str) and DIGEST.fullmatch(record["admission_id"]),
                 "invalid_receipt_sha256")
        if record.get("tree_sha") is not None:
            validate(isinstance(record["tree_sha"], str) and SHA.fullmatch(record["tree_sha"]),
                     "invalid_receipt_sha256")
        if record.get("work_key") is not None:
            validate(isinstance(record["work_key"], str) and WORK_KEY.fullmatch(record["work_key"]),
                     "invalid_receipt_sha256")
        records.append(record)
    return records


def read_refusal_log(args):
    log = refusal_log_path(args)
    if not all(directory_exists(d, False) for d in (log.parent.parent, log.parent)):
        return []
    if not present(log):
        return []
    with refusal_log_lock(args, exclusive=False):
        return _read_refusal_log_unlocked(args)


def append_refusal_log(args, receipt):
    log = refusal_log_path(args)
    for d in (log.parent.parent, log.parent):
        directory_exists(d, create=True)
    with refusal_log_lock(args, exclusive=True):
        existing_records = _read_refusal_log_unlocked(args) if present(log) else []
        if any(existing["receipt_sha256"] == receipt["receipt_sha256"]
               for existing in existing_records):
            return
        new_line = encode(receipt) + b"\n"
        full_payload = b"".join(encode(rec) + b"\n" for rec in existing_records) + new_line
        try:
            tmp = tempfile.NamedTemporaryFile(
                dir=log.parent, prefix=".safety_refusals.", delete=False
            )
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EROFS, errno.EPERM):
                raise
            # Parent directory is read-only (e.g. 0555) while the pre-created log file
            # remains writable: fall back only here to single-write O_APPEND + fsync.
            created = not present(log)
            append_flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW
            if created:
                fd = os.open(log, append_flags | os.O_CREAT, 0o600)
            else:
                fd = os.open(log, append_flags)
            try:
                require(stat.S_ISREG(os.fstat(fd).st_mode), "unsafe_file")
                view = memoryview(new_line)
                written = 0
                while written < len(view):
                    written += os.write(fd, view[written:])
                os.fsync(fd)
            finally:
                os.close(fd)
            if created:
                sync_directory(log.parent)
            return
        tmp_path = Path(tmp.name)
        try:
            with tmp:
                tmp.write(full_payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, log)
            sync_directory(log.parent)
        finally:
            tmp_path.unlink(missing_ok=True)


def _is_deny_only_tombstone(record):
    return isinstance(record, dict) and record.get("deny_only_tombstone") is True


def _refusal_matches(refusal, head_sha, tree, work_key, admission_id=None):
    return (
        refusal.get("head_sha") == head_sha
        or (tree is not None and refusal.get("tree_sha") == tree)
        or (work_key is not None and refusal.get("work_key") == work_key)
        or (admission_id is not None and refusal.get("admission_id") == admission_id)
    )


def _refusal_record_matches(args, refusal, head_sha, tree, work_key, admission_id=None):
    if _refusal_matches(refusal, head_sha, tree, work_key, admission_id):
        return True
    if _is_deny_only_tombstone(refusal) and (
        refusal.get("tree_sha") is None or refusal.get("work_key") is None
    ):
        r_head = refusal.get("head_sha")
        r_aid = refusal.get("admission_id")
        if (isinstance(r_head, str) and SHA.fullmatch(r_head)
                and isinstance(r_aid, str) and DIGEST.fullmatch(r_aid)):
            commit_dir = args.state_dir / "commits" / args.repo_id / r_head
            if directory_exists(commit_dir) and directory_exists(commit_dir / "admissions"):
                adm_path = admission_path(commit_dir, r_aid)
                if present(adm_path):
                    lookup = argparse.Namespace(repo_id=args.repo_id, tree_sha=None, work_key=None)
                    bound = load_admission(lookup, commit_dir, r_aid)
                    if _refusal_matches(bound, head_sha, tree, work_key, admission_id):
                        return True
    return False


def check_refusals(args, tree, work_key, admission_id=None):
    aid = admission_id if admission_id is not None else getattr(args, "admission_id", None)
    require(not any(present(p) for p in refusal_markers(args, tree, work_key)),
            "safety_refusal_active")
    if tree is not None:
        active = args.state_dir / "trees" / args.repo_id / tree / "active.json"
        if directory_exists(active.parent) and present(active):
            ref = read_json(active)
            verify(ref, "index_sha256")
            require(not ref.get("safety_refusal"), "safety_refusal_active")
    repo = args.state_dir / "commits" / args.repo_id
    pending = repo / ".pending-refusals"
    if directory_exists(pending):
        for path in pending.iterdir():
            if path.suffix != ".json":
                continue
            refusal = read_json(path)
            verify(refusal, "receipt_sha256")
            validate(refusal.get("verdict") == "SAFETY_REFUSAL", "invalid_receipt_sha256")
            require(not _refusal_record_matches(args, refusal, args.head_sha, tree, work_key, aid),
                    "safety_refusal_active")
    for refusal in read_refusal_log(args):
        require(not _refusal_record_matches(args, refusal, args.head_sha, tree, work_key, aid),
                "safety_refusal_active")
    if directory_exists(repo):
        # Scan per-commit refusal artifacts so even admission-only or commit-only fallback
        # persistence blocks new heads/trees carrying the same canonical work key.
        for commit_dir in repo.iterdir():
            if not SHA.fullmatch(commit_dir.name) or not directory_exists(commit_dir):
                continue
            marker = commit_dir / "safety_refusal.json"
            if present(marker):
                refusal = read_json(marker)
                verify(refusal, "receipt_sha256")
                validate(refusal.get("verdict") == "SAFETY_REFUSAL", "invalid_receipt_sha256")
                require(not _refusal_record_matches(args, refusal, args.head_sha, tree, work_key, aid),
                        "safety_refusal_active")
            admissions_dir = commit_dir / "admissions"
            if directory_exists(admissions_dir):
                for path in admissions_dir.iterdir():
                    if path.suffix != ".json":
                        continue
                    a = read_json(path)
                    verify(a, "state_sha256")
                    if a.get("status") == "refusal_write_failed" or "refusal_receipt" in a:
                        r = a.get("refusal_receipt")
                        if isinstance(r, dict):
                            verify(r, "receipt_sha256")
                            require(not _refusal_record_matches(args, r, args.head_sha, tree, work_key, aid),
                                    "safety_refusal_active")
                        require(not _refusal_matches(a, args.head_sha, tree, work_key, aid),
                                "safety_refusal_active")
            receipts_dir = commit_dir / "receipts"
            if directory_exists(receipts_dir):
                for path in receipts_dir.iterdir():
                    if path.suffix != ".json":
                        continue
                    r = read_json(path)
                    verify(r, "receipt_sha256")
                    if r.get("verdict") == "SAFETY_REFUSAL":
                        require(not _refusal_record_matches(args, r, args.head_sha, tree, work_key, aid),
                                "safety_refusal_active")
    trees_repo = args.state_dir / "trees" / args.repo_id
    if directory_exists(trees_repo):
        # Scan per-tree refusal artifacts and poisoned active indexes so even index-only
        # fallback persistence blocks new heads/trees carrying the same canonical work key.
        for candidate_tree in trees_repo.iterdir():
            if not SHA.fullmatch(candidate_tree.name) or not directory_exists(candidate_tree):
                continue
            marker = candidate_tree / "safety_refusal.json"
            if present(marker):
                refusal = read_json(marker)
                verify(refusal, "receipt_sha256")
                validate(refusal.get("verdict") == "SAFETY_REFUSAL", "invalid_receipt_sha256")
                require(not _refusal_record_matches(args, refusal, args.head_sha, tree, work_key, aid),
                        "safety_refusal_active")
            active = candidate_tree / "active.json"
            if present(active):
                try:
                    ref = read_json(active)
                except FileNotFoundError:
                    # A sibling tree's non-refusal active.json may be unlinked concurrently
                    # under its own tree lock; poisoned active.json is only unlinked under
                    # the exclusive repo lock after durable refusal markers exist.
                    if candidate_tree.name == tree:
                        raise
                    continue
                verify(ref, "index_sha256")
                if ref.get("safety_refusal"):
                    refusal = ref.get("refusal_receipt")
                    if isinstance(refusal, dict):
                        verify(refusal, "receipt_sha256")
                        require(not _refusal_record_matches(args, refusal, args.head_sha, tree, work_key, aid),
                                "safety_refusal_active")
                    require(not _refusal_matches(ref, args.head_sha, tree, work_key, aid),
                            "safety_refusal_active")
                    require(candidate_tree.name != tree and ref.get("head_sha") != args.head_sha,
                            "safety_refusal_active")
    work_keys_repo = args.state_dir / "work_keys" / args.repo_id
    if directory_exists(work_keys_repo):
        # Scan per-work-key refusal markers so even work_key-only fallback tombstones block
        # retries against the same head/tree/admission_id regardless of caller work_key.
        for candidate_wk in work_keys_repo.iterdir():
            if not WORK_KEY.fullmatch(candidate_wk.name) or not directory_exists(candidate_wk):
                continue
            marker = candidate_wk / "safety_refusal.json"
            if present(marker):
                refusal = read_json(marker)
                verify(refusal, "receipt_sha256")
                validate(refusal.get("verdict") == "SAFETY_REFUSAL", "invalid_receipt_sha256")
                require(not _refusal_record_matches(args, refusal, args.head_sha, tree, work_key, aid),
                        "safety_refusal_active")


def check_negative(args):
    require(not present(tree_dir(args) / "negative.json"), "unchanged_candidate")


def admission_path(commit, aid):
    validate(DIGEST.fullmatch(aid), "invalid_admission_id")
    return commit / "admissions" / (aid + ".json")


def sealed(record, field):
    return dict(record, **{field: digest(record)})


def verify(record, field):
    validate(record[field] == digest({k: v for k, v in record.items() if k != field}),
            "invalid_" + field)


def transition(commit, admission, status, **changes):
    # The issuance digest stays pinned. The state digest also covers each transition.
    updated = dict(admission, status=status, **changes)
    updated.pop("state_sha256", None)
    updated = sealed(updated, "state_sha256")
    save(admission_path(commit, updated["admission_id"]), updated)
    return updated


def load_admission(args, commit, aid, expected=None):
    path = admission_path(commit, aid)
    require(present(path), "unknown_admission")
    a = read_json(path)
    verify(a, "state_sha256")
    immutable = {k: v for k, v in a.items() if k not in (
        "status", "state_sha256", "consumed_utc", "receipt_sha256", "refusal_receipt")}
    verify(immutable, "admission_sha256")
    require(digest({k: v for k, v in immutable.items()
                    if k not in ("admission_id", "admission_sha256")}) == aid, "admission_id_mismatch")
    require(a["admission_id"] == aid and a["repo_id"] == args.repo_id
            and a["head_sha"] == commit.name
            and a["status"] in ("issued", "consumed", "completed", "expired", "refusal_write_failed")
            and (expected is None or a["status"] == expected), "admission_mismatch")
    require(SHA.fullmatch(a["tree_sha"]) and (args.tree_sha is None or args.tree_sha == a["tree_sha"]),
            "tree_mismatch")
    require(a["work_key"] is None or WORK_KEY.fullmatch(a["work_key"]), "invalid_work_key")
    if expected and args.work_key is not None:
        require(a["work_key"] == args.work_key, "work_key_mismatch")
    independent(a["producer_family"], a["reviewer_family"], a["reviewer_provider"], a["reviewer_model"])
    if a["status"] in ("consumed", "completed", "refusal_write_failed"):
        require(utc(a["issued_utc"]) <= utc(a["consumed_utc"]) < utc(a["expires_utc"]),
                "invalid_consumption_time")
    if "refusal_receipt" in a:
        r = a["refusal_receipt"]
        require(a["status"] == "refusal_write_failed" and isinstance(r, dict),
                "admission_mismatch")
        verify(r, "receipt_sha256")
        require(r.get("verdict") == "SAFETY_REFUSAL"
                and all(r.get(k) == a[k] for k in RECEIPT_FIELDS),
                "receipt_binding_mismatch")
    return a


def check_tree_admission(args, repo, tree):
    """The tree index points to the single mutable admission in commit history."""
    index = tree / "active.json"
    if not present(index):
        return
    ref = read_json(index)
    verify(ref, "index_sha256")
    require(not ref.get("safety_refusal"), "safety_refusal_active")
    validate(SHA.fullmatch(ref["head_sha"]), "invalid_commit")
    with head_lock(args, repo / ref["head_sha"], existing=True) as owner:
        a = load_admission(args, owner, ref["admission_id"])
        require(a["status"] != "refusal_write_failed", "safety_refusal_active")
        if a["status"] == "issued" and datetime.now(timezone.utc) > utc(a["expires_utc"]):
            transition(owner, a, "expired")
        else:
            require(a["status"] in ("expired", "completed"), "active_admission")
    index.unlink()
    sync_directory(tree)


RECEIPT_FIELDS = ("admission_id", "admission_sha256", "repo_id", "base_sha", "head_sha",
                  "tree_sha", "work_key", "policy_sha256", "tier_sha256", "producer_family",
                  "reviewer_family", "reviewer_model")
RECEIPT_MATCH_FIELDS = (*RECEIPT_FIELDS, "verdict", "notes", "evidence_sha256",
                        "observed_family", "observed_model")


def verified_receipts(args, commit):
    check_refusals(args, args.tree_sha, args.work_key)
    check_negative(args)
    if commit is None:
        return []
    completed = {}
    for path in (commit / "admissions").iterdir():
        if path.suffix != ".json":
            continue
        a = load_admission(args, commit, path.stem)
        # A caller cannot omit a previously bound work key to escape a refusal.
        check_refusals(args, a["tree_sha"], a["work_key"])
        require(a["status"] != "refusal_write_failed", "safety_refusal_active")
        if a["status"] == "completed":
            completed[path.stem] = a
        elif args.command == "admit" and a["status"] != "expired":
            raise Denied("active_admission")
    result = []
    for path in sorted((commit / "receipts").iterdir()):
        if path.suffix != ".json":
            continue
        r = read_json(path)
        verify(r, "receipt_sha256")
        require(r["verdict"] != "SAFETY_REFUSAL", "safety_refusal_active")
        require(r["verdict"] not in ("FAIL", "UNKNOWN"), "unchanged_candidate")
        a = completed.pop(path.stem)
        require(r["verdict"] in VERDICTS and r["receipt_sha256"] == a["receipt_sha256"]
                and all(r[k] == a[k] for k in RECEIPT_FIELDS), "receipt_binding_mismatch")
        require(utc(a["consumed_utc"]) <= utc(r["recorded_utc"]) < utc(a["expires_utc"]),
                "invalid_receipt_time")
        verify_observed(a, r["observed_family"], r["observed_model"])
        result.append(r)
    require(not completed, "missing_receipt")
    return result


def model_catalog():
    # Isolated Python omits the script directory. Import only from the trusted
    # gate installation, never from the candidate checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import model_catalog as module
    finally:
        sys.path.pop(0)
    return module


def active_reviewer(family, model):
    """Require the model the installed catalog names for this lab's reviews.

    For new admissions only: a recorded review stays readable after its model
    is retired.
    """
    try:
        reviewers = model_catalog().ModelCatalog.load(
            Path(__file__).resolve().parent.parent / "config/routing.yaml").required_reviewers()
    except (OSError, ValueError, ImportError):
        reviewers = {}
    require(reviewers.get(family) == model, "reviewer_model_not_active")


def admit(args, commit, policy, tier):
    verified_receipts(args, commit)
    independent(args.producer_family, args.reviewer_family, args.reviewer_provider, args.reviewer_model)
    model_check(args.reviewer_provider, args.reviewer_model, policy)
    active_reviewer(args.reviewer_family, args.reviewer_model)
    quota = read_json(args.quota_json)
    require(all(quota.get(key, args.reviewer_model) == args.reviewer_model
                for key in ("model", "reviewer_model")), "quota_model_mismatch")
    reserves = check_reserves(policy, args.reviewer_provider, quota)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=integer(args.ttl_minutes, 1, 120))
    data = dict(repo_id=args.repo_id, base_sha=args.base_sha, head_sha=args.head_sha,
                tree_sha=args.tree_sha, work_key=args.work_key,
                producer_family=args.producer_family, reviewer_family=args.reviewer_family,
                reviewer_provider=args.reviewer_provider, reviewer_model=args.reviewer_model,
                policy_sha256=policy["policy_sha256"], tier=tier["tier"], tier_sha256=digest(tier),
                quota_sha256=digest(quota), reserves=reserves, issued_utc=timestamp(now),
                expires_utc=timestamp(expires))
    data["admission_id"] = digest(data)
    require(not present(admission_path(commit, data["admission_id"])), "duplicate_admission")
    directory_exists(commit.parent / ".pending-refusals", create=True)
    ensure_refusal_log(args)
    issued = sealed(data, "admission_sha256")
    index = tree_dir(args) / "active.json"
    ref = {field: issued[field] for field in (*RECEIPT_FIELDS, "reviewer_provider",
                                              "issued_utc", "expires_utc")}
    ref["status"] = "issued"
    try:
        save(index, sealed(ref, "index_sha256"))
        return transition(commit, issued, "issued")
    except BaseException:
        if not present(admission_path(commit, data["admission_id"])):
            try:
                if present(index):
                    index.unlink()
                    sync_directory(index.parent)
            except OSError:
                pass
        raise


def consume(args, commit):
    verified_receipts(args, commit)
    a = load_admission(args, commit, args.admission_id, "issued")
    now = datetime.now(timezone.utc)
    simulated = utc(args.now_utc) if args.now_utc is not None else now
    issued, expires = utc(a["issued_utc"]), utc(a["expires_utc"])
    require(issued <= now < expires and issued <= simulated < expires, "admission_expired")
    directory_exists(commit.parent / ".pending-refusals", create=True)
    ensure_refusal_log(args)
    consumed_stamp = timestamp(simulated)
    index = tree_dir(args) / "active.json"
    if present(index):
        ref = read_json(index)
        verify(ref, "index_sha256")
        if ref.get("admission_id") == a["admission_id"] and ref.get("head_sha") == args.head_sha:
            updated_ref = {k: v for k, v in ref.items() if k != "index_sha256"}
            for field in (*RECEIPT_FIELDS, "reviewer_provider", "issued_utc", "expires_utc"):
                updated_ref[field] = a[field]
            updated_ref["status"] = "consumed"
            updated_ref["consumed_utc"] = consumed_stamp
            save(index, sealed(updated_ref, "index_sha256"))
    return transition(commit, a, "consumed", consumed_utc=consumed_stamp)


def verify_observed(a, family, model):
    require(family == a["reviewer_family"] and model == a["reviewer_model"], "reviewer_mismatch")
    independent(a["producer_family"], family, a["reviewer_provider"], model)


_TOMBSTONE_MATCH_FIELDS = (
    "admission_id", "repo_id", "head_sha", "verdict",
    "observed_family", "observed_model", "evidence_sha256", "notes",
)


def _tombstone_matches_data(tombstone, data, reviewer_provider=None):
    if not _is_deny_only_tombstone(tombstone) or tombstone.get("verdict") != "SAFETY_REFUSAL":
        return False
    if not all(tombstone.get(k) == data[k] for k in _TOMBSTONE_MATCH_FIELDS):
        return False
    if tombstone.get("tree_sha") is not None and tombstone["tree_sha"] != data.get("tree_sha"):
        return False
    if tombstone.get("work_key") is not None and tombstone["work_key"] != data.get("work_key"):
        return False
    if (reviewer_provider is not None
            and tombstone.get("reviewer_provider") is not None
            and tombstone["reviewer_provider"] != reviewer_provider):
        return False
    return True


def _tombstone_compatible(first, second):
    if not (_is_deny_only_tombstone(first) and _is_deny_only_tombstone(second)):
        return False
    if not all(first.get(k) == second.get(k) for k in (*_TOMBSTONE_MATCH_FIELDS, "recorded_utc")):
        return False
    for opt in ("tree_sha", "work_key", "reviewer_provider"):
        if first.get(opt) is not None and second.get(opt) is not None and first[opt] != second[opt]:
            return False
    return True


def _write_refusal_marker(marker, receipt):
    if not present(marker):
        save(marker, receipt)
        return
    existing = read_json(marker)
    verify(existing, "receipt_sha256")
    if (_is_deny_only_tombstone(existing)
            and not _is_deny_only_tombstone(receipt)
            and existing.get("admission_id") == receipt.get("admission_id")):
        save(marker, receipt)


def _promote_tombstone_receipt(a, data, tombstone):
    require(_tombstone_matches_data(tombstone, data, a.get("reviewer_provider")),
            "safety_refusal_active")
    recorded = utc(tombstone["recorded_utc"])
    require(utc(a["consumed_utc"]) <= recorded, "admission_expired")
    promoted = dict(data, recorded_utc=tombstone["recorded_utc"])
    if recorded >= utc(a["expires_utc"]):
        promoted["expired_before_receipt"] = True
    else:
        promoted.pop("expired_before_receipt", None)
    return sealed(promoted, "receipt_sha256")


def _admission_from_active_ref(args, ref, expected_tree_sha):
    """Extract a validated full admission snapshot from a sealed trees/<repo>/<tree>/active.json."""
    required = (*RECEIPT_FIELDS, "reviewer_provider", "issued_utc", "expires_utc",
                "status", "consumed_utc")
    if not all(field in ref for field in required):
        return None
    if ref["status"] not in ("consumed", "refusal_write_failed"):
        return None
    if (ref["admission_id"] != args.admission_id
            or ref["repo_id"] != args.repo_id
            or ref["head_sha"] != args.head_sha
            or ref["tree_sha"] != expected_tree_sha):
        return None
    if not (SHA.fullmatch(ref["base_sha"]) and SHA.fullmatch(ref["tree_sha"])
            and DIGEST.fullmatch(ref["admission_sha256"])
            and DIGEST.fullmatch(ref["policy_sha256"])
            and DIGEST.fullmatch(ref["tier_sha256"])):
        return None
    if ref["work_key"] is not None and not WORK_KEY.fullmatch(ref["work_key"]):
        return None
    independent(ref["producer_family"], ref["reviewer_family"],
                ref["reviewer_provider"], ref["reviewer_model"])
    if not (utc(ref["issued_utc"]) <= utc(ref["consumed_utc"]) < utc(ref["expires_utc"])):
        return None
    return {field: ref[field] for field in required}


def _build_deny_only_tombstone(args, tree_sha, work_key, reviewer_provider, recorded_utc=None):
    require(
        re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)+", args.observed_model, re.ASCII)
        and args.observed_model.startswith(MODELS[args.observed_family]),
        "model_provider_mismatch",
    )
    if tree_sha is not None:
        validate(isinstance(tree_sha, str) and SHA.fullmatch(tree_sha), "invalid_tree")
    if work_key is not None:
        validate(isinstance(work_key, str) and WORK_KEY.fullmatch(work_key), "invalid_work_key")
    tombstone_data = {
        "deny_only_tombstone": True,
        "admission_id": args.admission_id,
        "repo_id": args.repo_id,
        "head_sha": args.head_sha,
        "tree_sha": tree_sha,
        "work_key": work_key,
        "verdict": "SAFETY_REFUSAL",
        "observed_family": args.observed_family,
        "observed_model": args.observed_model,
        "reviewer_family": args.observed_family,
        "reviewer_model": args.observed_model,
        "evidence_sha256": args.evidence_sha256,
        "notes": args.notes,
        "recorded_utc": recorded_utc or timestamp(datetime.now(timezone.utc)),
    }
    if reviewer_provider is not None:
        tombstone_data["reviewer_provider"] = reviewer_provider
    return sealed(tombstone_data, "receipt_sha256")


def _recover_refusal_context(args, head, admission_snapshot=None):
    """Best-effort recovery of admission bindings and prior refusal artifacts under OSError."""
    recovered_admission = admission_snapshot
    existing_full = None
    existing_tombstone = None
    tree_sha = admission_snapshot["tree_sha"] if admission_snapshot is not None else args.tree_sha
    work_key = admission_snapshot["work_key"] if admission_snapshot is not None else args.work_key
    reviewer_provider = (admission_snapshot["reviewer_provider"]
                         if admission_snapshot is not None else None)
    saw_unconsumed = False
    saw_mismatch = False

    def remember(prior):
        nonlocal existing_full, existing_tombstone, tree_sha, work_key, reviewer_provider
        verify(prior, "receipt_sha256")
        if prior.get("verdict") != "SAFETY_REFUSAL":
            return
        if prior.get("admission_id") != args.admission_id or prior.get("repo_id") != args.repo_id:
            return
        if tree_sha is None and isinstance(prior.get("tree_sha"), str) and SHA.fullmatch(prior["tree_sha"]):
            tree_sha = prior["tree_sha"]
        if work_key is None and isinstance(prior.get("work_key"), str) and WORK_KEY.fullmatch(prior["work_key"]):
            work_key = prior["work_key"]
        if reviewer_provider is None and isinstance(prior.get("reviewer_provider"), str):
            reviewer_provider = prior["reviewer_provider"]
        if _is_deny_only_tombstone(prior):
            if existing_tombstone is None:
                existing_tombstone = prior
            elif _tombstone_compatible(existing_tombstone, prior):
                if (existing_tombstone.get("work_key") is None and prior.get("work_key") is not None) or (
                    existing_tombstone.get("tree_sha") is None and prior.get("tree_sha") is not None
                ):
                    existing_tombstone = prior
        else:
            if existing_full is None:
                existing_full = prior

    if admission_snapshot is not None and isinstance(admission_snapshot.get("refusal_receipt"), dict):
        try:
            remember(admission_snapshot["refusal_receipt"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    trees_repo = args.state_dir / "trees" / args.repo_id
    candidate_trees = []
    if tree_sha is not None:
        candidate_trees.append(trees_repo / tree_sha)
    try:
        if directory_exists(trees_repo):
            for entry in sorted(trees_repo.iterdir()):
                if SHA.fullmatch(entry.name) and entry not in candidate_trees:
                    candidate_trees.append(entry)
    except OSError:
        pass

    for candidate_tree in candidate_trees:
        try:
            if not directory_exists(candidate_tree):
                continue
            active = candidate_tree / "active.json"
            if present(active):
                ref = read_json(active)
                verify(ref, "index_sha256")
                if ref.get("admission_id") == args.admission_id and ref.get("head_sha") == args.head_sha:
                    if args.tree_sha is not None and args.tree_sha != candidate_tree.name:
                        saw_mismatch = True
                    if (args.work_key is not None and ref.get("work_key") is not None
                            and ref["work_key"] != args.work_key):
                        saw_mismatch = True
                    if (ref.get("reviewer_family") is not None
                            and ref["reviewer_family"] != args.observed_family):
                        saw_mismatch = True
                    if (ref.get("reviewer_model") is not None
                            and ref["reviewer_model"] != args.observed_model):
                        saw_mismatch = True
                    if tree_sha is None:
                        tree_sha = candidate_tree.name
                    if work_key is None and isinstance(ref.get("work_key"), str) and WORK_KEY.fullmatch(ref["work_key"]):
                        work_key = ref["work_key"]
                    if reviewer_provider is None and isinstance(ref.get("reviewer_provider"), str):
                        reviewer_provider = ref["reviewer_provider"]
                    if ref.get("status") in ("issued", "expired"):
                        saw_unconsumed = True
                    if recovered_admission is None:
                        snap = _admission_from_active_ref(args, ref, candidate_tree.name)
                        if snap is not None:
                            recovered_admission = snap
                            tree_sha = snap["tree_sha"]
                            work_key = snap["work_key"]
                            reviewer_provider = snap["reviewer_provider"]
                    prior = ref.get("refusal_receipt")
                    if isinstance(prior, dict):
                        remember(prior)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            marker = candidate_tree / "safety_refusal.json"
            if present(marker):
                remember(read_json(marker))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    for path in (
        head.parent / ".pending-refusals" / (args.admission_id + ".json"),
        head / "safety_refusal.json",
    ):
        try:
            if present(path):
                remember(read_json(path))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    try:
        for prior in read_refusal_log(args):
            if prior.get("admission_id") == args.admission_id:
                remember(prior)
    except (OSError, ValueError, KeyError, TypeError):
        pass

    if work_key is not None:
        try:
            wk_marker = args.state_dir / "work_keys" / args.repo_id / work_key / "safety_refusal.json"
            if present(wk_marker):
                remember(read_json(wk_marker))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    return (recovered_admission, existing_full, existing_tombstone,
            tree_sha, work_key, reviewer_provider, saw_unconsumed, saw_mismatch)


def _persist_refusal_tombstone_fallback(args, commit, tree_sha, work_key, tombstone):
    """Best-effort persistence of a sealed deny-only tombstone across every writable target."""
    try:
        append_refusal_log(args, tombstone)
    except OSError:
        pass
    for group, key in (("work_keys", work_key), ("trees", tree_sha), ("commits", args.head_sha)):
        if key is None:
            continue
        try:
            leaf = args.state_dir / group / args.repo_id / key
            if all(directory_exists(d, create=True) for d in (leaf.parent.parent, leaf.parent, leaf)):
                _write_refusal_marker(leaf / "safety_refusal.json", tombstone)
        except OSError:
            pass
    if tree_sha is not None:
        try:
            index = args.state_dir / "trees" / args.repo_id / tree_sha / "active.json"
            if present(index):
                ref = read_json(index)
                verify(ref, "index_sha256")
                if ref.get("admission_id") == args.admission_id and not ref.get("safety_refusal"):
                    poisoned_ref = {k: v for k, v in ref.items() if k != "index_sha256"}
                    poisoned_ref["safety_refusal"] = True
                    if work_key is not None:
                        poisoned_ref["work_key"] = work_key
                    poisoned_ref["tree_sha"] = tree_sha
                    poisoned_ref["receipt_sha256"] = tombstone["receipt_sha256"]
                    poisoned_ref["refusal_receipt"] = tombstone
                    save(index, sealed(poisoned_ref, "index_sha256"))
        except OSError:
            pass
    try:
        pending = commit.parent / ".pending-refusals" / (args.admission_id + ".json")
        directory_exists(pending.parent, create=True)
        _write_refusal_marker(pending, tombstone)
    except OSError:
        pass


def _handle_pre_yield_refusal_oserror(args, head, admission_snapshot):
    """Protect pre-snapshot SAFETY_REFUSAL setup against any OSError on any state directory."""
    try:
        refusals_dir = refusal_log_path(args).parent
        lock_cm = None
        try:
            for d in (refusals_dir.parent, refusals_dir):
                directory_exists(d, create=True)
            lock_cm = refusal_log_lock(args, exclusive=True)
            lock_cm.__enter__()
        except OSError:
            lock_cm = None
        try:
            (recovered, existing_full, existing_tombstone,
             tree_sha, work_key, reviewer_provider, saw_unconsumed, saw_mismatch) = _recover_refusal_context(
                args, head, admission_snapshot
            )
            if recovered is not None:
                if recovered["status"] not in ("consumed", "refusal_write_failed"):
                    if recovered["status"] != "completed":
                        return
                    # Never write refusal fallback for a completed non-refusal (e.g. PASS) admission.
                    receipt_path = head / "receipts" / (args.admission_id + ".json")
                    if not present(receipt_path):
                        return
                    prior = read_json(receipt_path)
                    verify(prior, "receipt_sha256")
                    if (prior.get("verdict") != "SAFETY_REFUSAL"
                            or prior["receipt_sha256"] != recovered.get("receipt_sha256")):
                        return
                data, receipt = _prepare_refusal_receipt(args, recovered)
                tree = args.state_dir / "trees" / args.repo_id / recovered["tree_sha"]
                existing, _, _ = _find_existing_refusal(
                    args, head, tree, recovered,
                    head / "receipts" / (args.admission_id + ".json"),
                )
                if existing is not None:
                    if _is_deny_only_tombstone(existing):
                        receipt = _promote_tombstone_receipt(recovered, data, existing)
                    else:
                        require(all(existing.get(k) == data[k] for k in RECEIPT_MATCH_FIELDS),
                                "safety_refusal_active")
                        receipt = existing
                elif existing_full is not None:
                    require(all(existing_full.get(k) == data[k] for k in RECEIPT_MATCH_FIELDS),
                            "safety_refusal_active")
                    receipt = existing_full
                elif existing_tombstone is not None:
                    receipt = _promote_tombstone_receipt(recovered, data, existing_tombstone)
                _persist_refusal_fallback(args, head, tree, recovered, receipt)
                return

            if saw_unconsumed or saw_mismatch:
                return

            # No full admission snapshot was recoverable: persist a sealed deny-only tombstone
            # (or reuse an already-sealed compatible full receipt / tombstone).
            if existing_full is not None:
                require(
                    existing_full.get("head_sha") == args.head_sha
                    and existing_full.get("observed_family") == args.observed_family
                    and existing_full.get("observed_model") == args.observed_model
                    and existing_full.get("evidence_sha256") == args.evidence_sha256
                    and existing_full.get("notes") == args.notes
                    and (args.work_key is None or existing_full.get("work_key") == args.work_key)
                    and (args.tree_sha is None or existing_full.get("tree_sha") == args.tree_sha),
                    "safety_refusal_active",
                )
                _persist_refusal_tombstone_fallback(
                    args, head,
                    existing_full.get("tree_sha") or tree_sha,
                    existing_full.get("work_key") or work_key,
                    existing_full,
                )
                return

            if existing_tombstone is not None:
                candidate = {
                    "admission_id": args.admission_id,
                    "repo_id": args.repo_id,
                    "head_sha": args.head_sha,
                    "tree_sha": tree_sha,
                    "work_key": work_key,
                    "verdict": "SAFETY_REFUSAL",
                    "observed_family": args.observed_family,
                    "observed_model": args.observed_model,
                    "evidence_sha256": args.evidence_sha256,
                    "notes": args.notes,
                }
                require(_tombstone_matches_data(existing_tombstone, candidate, reviewer_provider),
                        "safety_refusal_active")
                if (existing_tombstone.get("tree_sha") == tree_sha
                        and existing_tombstone.get("work_key") == work_key):
                    tombstone = existing_tombstone
                else:
                    tombstone = _build_deny_only_tombstone(
                        args,
                        tree_sha or existing_tombstone.get("tree_sha"),
                        work_key or existing_tombstone.get("work_key"),
                        reviewer_provider or existing_tombstone.get("reviewer_provider"),
                        recorded_utc=existing_tombstone["recorded_utc"],
                    )
            else:
                tombstone = _build_deny_only_tombstone(args, tree_sha, work_key, reviewer_provider)
            _persist_refusal_tombstone_fallback(
                args, head, tombstone.get("tree_sha"), tombstone.get("work_key"), tombstone
            )
        finally:
            if lock_cm is not None:
                lock_cm.__exit__(None, None, None)
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _find_existing_refusal(args, commit, tree, a, path):
    """Locate any previously sealed refusal receipt or deny-only tombstone for this admission.

    Returns (existing_receipt_or_tombstone, receipt_on_disk, lookup_error). Continues probing
    other locations on OSError so an already-sealed receipt is preserved before
    fallback persistence runs.
    """
    existing_full = a.get("refusal_receipt")
    existing_tombstone = None
    receipt_on_disk = False
    lookup_error = None

    def remember(prior):
        nonlocal existing_full, existing_tombstone
        verify(prior, "receipt_sha256")
        if prior.get("verdict") != "SAFETY_REFUSAL":
            return
        if prior.get("admission_id") != a["admission_id"]:
            return
        if _is_deny_only_tombstone(prior):
            if existing_tombstone is None:
                existing_tombstone = prior
            else:
                require(_tombstone_compatible(existing_tombstone, prior), "safety_refusal_active")
                if (existing_tombstone.get("work_key") is None and prior.get("work_key") is not None) or (
                    existing_tombstone.get("tree_sha") is None and prior.get("tree_sha") is not None
                ):
                    existing_tombstone = prior
        else:
            if existing_full is None:
                existing_full = prior
            else:
                require(prior == existing_full, "safety_refusal_active")

    try:
        if present(path):
            prior = read_json(path)
            verify(prior, "receipt_sha256")
            if prior.get("verdict") != "SAFETY_REFUSAL":
                raise Denied("admission_mismatch" if a["status"] == "completed"
                             else "receipt_already_exists")
            if a["status"] == "completed":
                require(a.get("receipt_sha256") == prior["receipt_sha256"],
                        "receipt_binding_mismatch")
            remember(prior)
            receipt_on_disk = True
        elif a["status"] == "completed":
            raise Denied("admission_mismatch")
    except OSError as exc:
        if a["status"] == "completed":
            raise
        lookup_error = lookup_error or exc

    try:
        negative = tree / "negative.json"
        if present(negative):
            neg = read_json(negative)
            verify(neg, "receipt_sha256")
            raise Denied("unchanged_candidate")
    except OSError as exc:
        lookup_error = lookup_error or exc

    pending = commit.parent / ".pending-refusals" / path.name
    try:
        if present(pending):
            remember(read_json(pending))
    except OSError as exc:
        lookup_error = lookup_error or exc

    for group, key in (("commits", args.head_sha), ("trees", a["tree_sha"]), ("work_keys", a["work_key"])):
        if key is None:
            continue
        try:
            leaf = args.state_dir / group / args.repo_id / key
            if all(directory_exists(d, False) for d in (leaf.parent.parent, leaf.parent, leaf)):
                marker = leaf / "safety_refusal.json"
                if present(marker):
                    remember(read_json(marker))
        except OSError as exc:
            lookup_error = lookup_error or exc

    try:
        for prior in read_refusal_log(args):
            if prior.get("admission_id") == a["admission_id"]:
                remember(prior)
    except OSError as exc:
        lookup_error = lookup_error or exc

    try:
        index = tree / "active.json"
        if present(index):
            ref = read_json(index)
            verify(ref, "index_sha256")
            prior = ref.get("refusal_receipt")
            if isinstance(prior, dict):
                remember(prior)
    except OSError as exc:
        lookup_error = lookup_error or exc

    if existing_full is not None and existing_tombstone is not None:
        require(
            _tombstone_matches_data(existing_tombstone, existing_full, a.get("reviewer_provider"))
            and existing_tombstone.get("recorded_utc") == existing_full.get("recorded_utc"),
            "safety_refusal_active",
        )
    existing = existing_full if existing_full is not None else existing_tombstone
    return existing, receipt_on_disk, lookup_error


def _pending_persisted(pending, aid):
    try:
        if not present(pending):
            return False
        saved = read_json(pending)
        verify(saved, "receipt_sha256")
        return saved.get("admission_id") == aid
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _persist_refusal_fallback(args, commit, tree, a, receipt):
    """Best-effort durable refusal persistence across every writable storage path."""
    pending = commit.parent / ".pending-refusals" / (a["admission_id"] + ".json")
    try:
        directory_exists(pending.parent, create=True)
        _write_refusal_marker(pending, receipt)
    except OSError:
        pass
    for group, key in (("commits", args.head_sha), ("trees", a["tree_sha"]), ("work_keys", a["work_key"])):
        if key is None:
            continue
        try:
            leaf = args.state_dir / group / args.repo_id / key
            if all(directory_exists(d, create=True) for d in (leaf.parent.parent, leaf.parent, leaf)):
                _write_refusal_marker(leaf / "safety_refusal.json", receipt)
        except OSError:
            pass
    try:
        append_refusal_log(args, receipt)
    except OSError:
        pass
    try:
        index = tree / "active.json"
        if present(index):
            ref = read_json(index)
            verify(ref, "index_sha256")
            existing_ref_receipt = ref.get("refusal_receipt")
            needs_upgrade = (
                ref.get("safety_refusal")
                and _is_deny_only_tombstone(existing_ref_receipt)
                and not _is_deny_only_tombstone(receipt)
            )
            if ref.get("admission_id") == a["admission_id"] and (not ref.get("safety_refusal") or needs_upgrade):
                poisoned_ref = {k: v for k, v in ref.items() if k != "index_sha256"}
                poisoned_ref["safety_refusal"] = True
                poisoned_ref["work_key"] = a["work_key"]
                poisoned_ref["tree_sha"] = a["tree_sha"]
                poisoned_ref["receipt_sha256"] = receipt["receipt_sha256"]
                poisoned_ref["refusal_receipt"] = receipt
                save(index, sealed(poisoned_ref, "index_sha256"))
    except OSError:
        pass
    # Only poison admission status when .pending-refusals/<aid>.json did not land durably;
    # keeping status="consumed" when pending persisted preserves elench_metrics accounting.
    if not _pending_persisted(pending, a["admission_id"]):
        try:
            if a["status"] not in ("refusal_write_failed", "completed"):
                transition(commit, a, "refusal_write_failed", refusal_receipt=receipt)
        except OSError:
            pass


def _prepare_refusal_receipt(args, a):
    if args.work_key is not None:
        require(a["work_key"] == args.work_key, "work_key_mismatch")
    require(a["status"] in ("consumed", "refusal_write_failed", "completed"),
            "admission_mismatch")
    verify_observed(a, args.observed_family, args.observed_model)
    now = datetime.now(timezone.utc)
    expired = now >= utc(a["expires_utc"])
    require(utc(a["consumed_utc"]) <= now, "admission_expired")
    data = {k: a[k] for k in RECEIPT_FIELDS}
    if expired:
        data["expired_before_receipt"] = True
    data.update(verdict=args.verdict, observed_family=args.observed_family,
                observed_model=args.observed_model, evidence_sha256=args.evidence_sha256,
                notes=args.notes, recorded_utc=timestamp(now))
    return data, sealed(data, "receipt_sha256")


def record_receipt(args, commit):
    a = load_admission(args, commit, args.admission_id)
    if args.work_key is not None:
        require(a["work_key"] == args.work_key, "work_key_mismatch")
    path = commit / "receipts" / (args.admission_id + ".json")
    tree = tree_dir(args)
    if args.verdict == "SAFETY_REFUSAL":
        data, receipt = _prepare_refusal_receipt(args, a)
        existing, receipt_on_disk, lookup_error = _find_existing_refusal(args, commit, tree, a, path)
        if existing is not None:
            if _is_deny_only_tombstone(existing):
                receipt = _promote_tombstone_receipt(a, data, existing)
            else:
                require(all(existing.get(k) == data[k] for k in RECEIPT_MATCH_FIELDS),
                        "safety_refusal_active")
                receipt = existing
        if lookup_error is not None:
            _persist_refusal_fallback(args, commit, tree, a, receipt)
            raise lookup_error
        pending = commit.parent / ".pending-refusals" / path.name
        markers_complete = False
        try:
            # A crash between marker writes must not expose an unblocked alias.
            # Persist the pending refusal FIRST before any fallible alias directory creation,
            # and resume an interrupted refusal publication without changing original evidence.
            if not receipt_on_disk:
                directory_exists(pending.parent, create=True)
                _write_refusal_marker(pending, receipt)
            for marker in refusal_markers(args, a["tree_sha"], a["work_key"], create=True):
                _write_refusal_marker(marker, receipt)
            append_refusal_log(args, receipt)
            markers_complete = True
            if present(pending):
                pending.unlink()
                sync_directory(pending.parent)
            if not receipt_on_disk:
                save(path, receipt)
            else:
                sync_directory(path.parent)
            if a["status"] != "completed":
                completed_base = {k: v for k, v in a.items() if k != "refusal_receipt"}
                transition(commit, completed_base, "completed",
                           receipt_sha256=receipt["receipt_sha256"])
            index = tree / "active.json"
            if present(index):
                ref = read_json(index)
                verify(ref, "index_sha256")
                require(ref.get("head_sha") == args.head_sha
                        and ref.get("admission_id") == a["admission_id"], "admission_mismatch")
                index.unlink()
            sync_directory(tree)
        except OSError:
            if not markers_complete:
                _persist_refusal_fallback(args, commit, tree, a, receipt)
            raise
        return receipt

    if a["status"] == "refusal_write_failed":
        raise Denied("safety_refusal_active")
    if args.verdict not in NEGATIVE:
        check_refusals(args, a["tree_sha"], a["work_key"])
    require(a["status"] == "consumed", "admission_mismatch")
    require(not present(path), "receipt_already_exists")
    if args.verdict not in NEGATIVE:
        check_negative(args)
    verify_observed(a, args.observed_family, args.observed_model)
    now = datetime.now(timezone.utc)
    expired = now >= utc(a["expires_utc"])
    require(utc(a["consumed_utc"]) <= now and (not expired or args.verdict in NEGATIVE),
            "admission_expired")
    data = {k: a[k] for k in RECEIPT_FIELDS}
    if expired:
        data["expired_before_receipt"] = True
    data.update(verdict=args.verdict, observed_family=args.observed_family,
                observed_model=args.observed_model, evidence_sha256=args.evidence_sha256,
                notes=args.notes, recorded_utc=timestamp(now))
    if args.verdict not in NEGATIVE:
        data["served_evidence"] = dict(schema=EVIDENCE_SCHEMA, source=args.evidence_source,
                                       effort=args.observed_effort)
        require(counts(data), "reviewer_evidence_required")
    receipt = sealed(data, "receipt_sha256")
    negative = tree / "negative.json"
    if present(negative):
        # Resume an interrupted publication without changing the original evidence.
        receipt = read_json(negative)
        verify(receipt, "receipt_sha256")
        require(args.verdict in ("FAIL", "UNKNOWN") and all(
            receipt[k] == data[k] for k in RECEIPT_MATCH_FIELDS), "unchanged_candidate")
    elif args.verdict in NEGATIVE:
        # Publish the tree denial first, even if the commit write is interrupted.
        save(negative, receipt)
    save(path, receipt)
    transition(commit, a, "completed", receipt_sha256=receipt["receipt_sha256"])
    (tree / "active.json").unlink()
    sync_directory(tree)
    return receipt


def counts(receipt):
    """Whether a pass has sealed evidence of the served model and its effort."""
    evidence = receipt.get("served_evidence")
    if (receipt["verdict"] not in ("PASS", "PASS WITH NOTES") or receipt["notes"] == UNATTESTED
            or not isinstance(evidence, dict) or evidence.get("schema") != EVIDENCE_SCHEMA
            or evidence.get("source") not in EVIDENCE_SOURCES
            or not DIGEST.fullmatch(receipt.get("evidence_sha256") or "")):
        return False
    try:
        required = model_catalog().REVIEW_EFFORT.get(receipt["reviewer_family"])
    except ImportError:
        return False
    return required is None or evidence.get("effort") == required


def check_merge(args, commit, policy, tier):
    receipts = verified_receipts(args, commit)
    require(args.ci_passed == "true", "ci_required")
    matching = [r for r in receipts if r["base_sha"] == args.base_sha
                and r["policy_sha256"] == policy["policy_sha256"]]
    tier_hash = digest(tier)
    require(all(r["tier_sha256"] == tier_hash for r in matching), "classification_changed")
    if tier["tier"] == "TIER_2":
        return {"decision": "ALLOW", "reason": "TIER_2_NO_REVIEW_REQUIRED"}
    for r in matching:
        if counts(r):
            decision = "ALLOW_HUMAN_MERGE_ONLY" if tier["human_enforcer_change"] else "ALLOW"
            return dict(decision=decision, receipt_sha256=r["receipt_sha256"])
    raise Denied("passing_review_required")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


def arguments(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("admit", "consume", "record-receipt", "check-merge"):
        p = commands.add_parser(command, allow_abbrev=False)
        p.add_argument("--state-dir", type=Path, required=True)
        p.add_argument("--repo-id", required=True, help="Canonical numeric GitHub repository ID")
        p.add_argument("--head-sha", required=True)
        p.add_argument("--tree-sha", help="Required for offline tier JSON, verified with --repo-dir")
        p.add_argument("--work-key", required=command in ("admit", "check-merge"),
                       help="Stable work ID across revisions, up to 128 ASCII characters")
        if command in ("admit", "check-merge"):
            p.add_argument("--policy", type=Path, required=True)
            p.add_argument("--base-sha", required=True)
            p.add_argument("--repo-dir", type=Path, help="Classify directly from the pinned Git commits")
            p.add_argument("--tier-json", type=Path, help="Offline tests only, ignored with --repo-dir")
            p.add_argument("--allow-external-tier-json", action="store_true")
        else:
            p.add_argument("--admission-id", required=True)
        if command == "admit":
            p.add_argument("--producer-family", choices=MODELS, required=True)
            p.add_argument("--reviewer-family", choices=MODELS, required=True)
            p.add_argument("--reviewer-provider", choices=PROVIDERS, required=True)
            p.add_argument("--reviewer-model", required=True)
            p.add_argument("--quota-json", type=Path, required=True)
            p.add_argument("--ttl-minutes", default="60", help="1 to 120 minutes, default 60")
        elif command == "consume":
            p.add_argument("--now-utc")
        elif command == "record-receipt":
            p.add_argument("--verdict", choices=VERDICTS, required=True)
            p.add_argument("--observed-family", choices=MODELS, required=True)
            p.add_argument("--observed-model", required=True)
            p.add_argument("--evidence-sha256", help="Required for a pass")
            p.add_argument("--evidence-source", choices=EVIDENCE_SOURCES,
                           help="Required for a pass: what named the served model")
            p.add_argument("--observed-effort", help="Required for a pass by a Claude reviewer")
            p.add_argument("--notes", help="Up to 1024 printable characters, no secrets")
        else:
            p.add_argument("--ci-passed", choices=("true", "false"), default="false")
    args = parser.parse_args(argv)
    if getattr(args, "allow_external_tier_json", False) or getattr(args, "now_utc", None) is not None:
        validate(os.environ.get("CLAVAIN_ALLOW_TEST_HOOKS") == "1", "test_hooks_disabled")
    if args.command in ("consume", "record-receipt"):
        validate(DIGEST.fullmatch(args.admission_id), "invalid_admission_id")
    if args.command == "consume" and args.now_utc is not None:
        utc(args.now_utc)
    if args.command == "record-receipt":
        validate(nonblank(args.observed_model), "invalid_observed_model")
        validate(args.evidence_sha256 is None or DIGEST.fullmatch(args.evidence_sha256),
                 "invalid_evidence_digest")
        validate(args.notes is None or (len(args.notes) <= 1024 and args.notes.isprintable()
                                        and not SECRET.search(args.notes)), "invalid_notes")
    if args.work_key is not None:
        key = args.work_key.strip()
        validate(key.isascii() and WORK_KEY.fullmatch(key.lower()), "invalid_work_key")
        args.work_key = key.lower()
    # A single decimal representation prevents zero-padded aliases.
    validate(re.fullmatch(r"[0-9]+", args.repo_id, re.ASCII) and not args.repo_id.startswith("0"),
            "invalid_repo_id")
    validate(SHA.fullmatch(args.head_sha), "invalid_commit")
    validate(args.tree_sha is None or SHA.fullmatch(args.tree_sha), "invalid_tree")
    if args.command == "admit":
        validate(nonblank(args.reviewer_model), "invalid_reviewer_model")
        validate(re.fullmatch(r"[0-9]+", args.ttl_minutes, re.ASCII), "invalid_ttl")
        args.ttl_minutes = integer(int(args.ttl_minutes), 1, 120)
    return args


def main(argv=None):
    try:
        args = arguments(argv)
        if args.command in ("admit", "check-merge"):
            policy = load_policy(args.policy)
            tier = validate_tier(args, policy)
        with commit_lock(args) as commit:
            if args.command == "admit":
                result = admit(args, commit, policy, tier)
            elif args.command == "consume":
                result = consume(args, commit)
            elif args.command == "record-receipt":
                result = record_receipt(args, commit)
            else:
                result = check_merge(args, commit, policy, tier)
        code = 3 if result.get("decision") == "ALLOW_HUMAN_MERGE_ONLY" else 0
    except InvalidInput as exc:
        result, code = dict(decision="DENY", reason=str(exc)), 2
    except Denied as exc:
        result, code = dict(decision="DENY", reason=str(exc)), 1
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RuntimeError,
            ImportError, subprocess.SubprocessError):
        result, code = dict(decision="DENY", reason="invalid_or_unavailable_evidence"), 2
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
