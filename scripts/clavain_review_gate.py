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
    for directory in (root, repo.parent, repo):
        if not directory_exists(directory, creating, parents=directory == root):
            require(readonly, "unknown_admission")
            yield None
            return
    publishing = args.command == "record-receipt" and args.verdict == "SAFETY_REFUSAL"
    with directory_lock(repo, publishing):
        head = repo / args.head_sha
        if not creating and not readonly:
            # Discover the immutable tree from an atomic snapshot. The operation
            # revalidates the admission and its status under both locks.
            require(directory_exists(head) and directory_exists(head / "admissions"),
                    "unknown_admission")
            args.tree_sha = load_admission(args, head, args.admission_id)["tree_sha"]
        tree = tree_dir(args)
        if not all(directory_exists(d, creating) for d in (tree.parent.parent, tree.parent, tree)):
            require(readonly, "missing_tree_state")
            with head_lock(args, head) as commit:
                yield commit
            return
        with directory_lock(tree, not readonly):
            if creating:
                check_refusals(args, args.tree_sha, args.work_key)
                check_negative(args)
                check_tree_admission(args, repo, tree)
            with head_lock(args, head) as commit:
                yield commit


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


def check_refusals(args, tree, work_key):
    require(not any(present(p) for p in refusal_markers(args, tree, work_key)),
            "safety_refusal_active")
    pending = args.state_dir / "commits" / args.repo_id / ".pending-refusals"
    if directory_exists(pending):
        for path in pending.iterdir():
            if path.suffix != ".json":
                continue
            refusal = read_json(path)
            verify(refusal, "receipt_sha256")
            require(refusal["head_sha"] != args.head_sha and refusal["tree_sha"] != tree
                    and (work_key is None or refusal["work_key"] != work_key),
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
        "status", "state_sha256", "consumed_utc", "receipt_sha256")}
    verify(immutable, "admission_sha256")
    require(digest({k: v for k, v in immutable.items()
                    if k not in ("admission_id", "admission_sha256")}) == aid, "admission_id_mismatch")
    require(a["admission_id"] == aid and a["repo_id"] == args.repo_id
            and a["head_sha"] == commit.name
            and a["status"] in ("issued", "consumed", "completed", "expired")
            and (expected is None or a["status"] == expected), "admission_mismatch")
    require(SHA.fullmatch(a["tree_sha"]) and (args.tree_sha is None or args.tree_sha == a["tree_sha"]),
            "tree_mismatch")
    require(a["work_key"] is None or WORK_KEY.fullmatch(a["work_key"]), "invalid_work_key")
    if expected and args.work_key is not None:
        require(a["work_key"] == args.work_key, "work_key_mismatch")
    independent(a["producer_family"], a["reviewer_family"], a["reviewer_provider"], a["reviewer_model"])
    if a["status"] in ("consumed", "completed"):
        require(utc(a["issued_utc"]) <= utc(a["consumed_utc"]) < utc(a["expires_utc"]),
                "invalid_consumption_time")
    return a


def check_tree_admission(args, repo, tree):
    """The tree index points to the single mutable admission in commit history."""
    index = tree / "active.json"
    if not present(index):
        return
    ref = read_json(index)
    verify(ref, "index_sha256")
    validate(SHA.fullmatch(ref["head_sha"]), "invalid_commit")
    with head_lock(args, repo / ref["head_sha"], existing=True) as owner:
        a = load_admission(args, owner, ref["admission_id"])
        if a["status"] == "issued" and datetime.now(timezone.utc) > utc(a["expires_utc"]):
            transition(owner, a, "expired")
        else:
            require(a["status"] in ("expired", "completed"), "active_admission")
    index.unlink()
    sync_directory(tree)


RECEIPT_FIELDS = ("admission_id", "admission_sha256", "repo_id", "base_sha", "head_sha",
                  "tree_sha", "work_key", "policy_sha256", "tier_sha256", "producer_family",
                  "reviewer_family", "reviewer_model")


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


def admit(args, commit, policy, tier):
    verified_receipts(args, commit)
    independent(args.producer_family, args.reviewer_family, args.reviewer_provider, args.reviewer_model)
    model_check(args.reviewer_provider, args.reviewer_model, policy)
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
    ref = dict(head_sha=args.head_sha, admission_id=data["admission_id"])
    save(tree_dir(args) / "active.json", sealed(ref, "index_sha256"))
    return transition(commit, sealed(data, "admission_sha256"), "issued")


def consume(args, commit):
    verified_receipts(args, commit)
    a = load_admission(args, commit, args.admission_id, "issued")
    now = datetime.now(timezone.utc)
    simulated = utc(args.now_utc) if args.now_utc is not None else now
    issued, expires = utc(a["issued_utc"]), utc(a["expires_utc"])
    require(issued <= now < expires and issued <= simulated < expires, "admission_expired")
    return transition(commit, a, "consumed", consumed_utc=timestamp(simulated))


def verify_observed(a, family, model):
    require(family == a["reviewer_family"] and model == a["reviewer_model"], "reviewer_mismatch")
    independent(a["producer_family"], family, a["reviewer_provider"], model)


def record_receipt(args, commit):
    a = load_admission(args, commit, args.admission_id, "consumed")
    path = commit / "receipts" / (args.admission_id + ".json")
    require(not present(path), "receipt_already_exists")
    if args.verdict not in NEGATIVE:
        check_refusals(args, a["tree_sha"], a["work_key"])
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
    receipt = sealed(data, "receipt_sha256")
    tree = tree_dir(args)
    negative = tree / "negative.json"
    if present(negative):
        # Resume an interrupted publication without changing the original evidence.
        receipt = read_json(negative)
        verify(receipt, "receipt_sha256")
        require(args.verdict in ("FAIL", "UNKNOWN") and all(
            receipt[k] == data[k] for k in (*RECEIPT_FIELDS, "verdict", "notes", "evidence_sha256",
                                            "observed_family", "observed_model")), "unchanged_candidate")
    elif args.verdict == "SAFETY_REFUSAL":
        # A crash between marker writes must not expose an unblocked alias.
        pending = commit.parent / ".pending-refusals" / path.name
        directory_exists(pending.parent, create=True)
        save(pending, receipt)
        for marker in refusal_markers(args, a["tree_sha"], a["work_key"], create=True):
            if not present(marker):
                save(marker, receipt)
        pending.unlink()
        sync_directory(pending.parent)
    elif args.verdict in NEGATIVE:
        # Publish the tree denial first, even if the commit write is interrupted.
        save(negative, receipt)
    save(path, receipt)
    transition(commit, a, "completed", receipt_sha256=receipt["receipt_sha256"])
    (tree / "active.json").unlink()
    sync_directory(tree)
    return receipt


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
        if r["verdict"] in ("PASS", "PASS WITH NOTES"):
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
            p.add_argument("--evidence-sha256")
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
