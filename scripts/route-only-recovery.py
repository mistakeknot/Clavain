#!/usr/bin/env python3
"""Route-Only Recovery Authorization Recorder (D2b — v2 Cryptographic Redesign).

Records an operator-signed, evidence-verified route-only recovery authorization
in a provisioned, hash-chained append-only ledger. This tool records the
authorization decision only — it performs NO merge, publish, deploy, or route
mutation itself.

Security & Evidence Invariants (Fail-Closed):
  1. Positive operator identity: detached Ed25519 SSHSIG verification over exact
     raw approval JSON bytes against a provisioned operator allowed_signers file
     via fixed /usr/bin/ssh-keygen (no caller-supplied verifier or bypass flag).
  2. Authenticated evidence: detached Ed25519 SSHSIG verification over exact raw
     evidence JSON bytes against a distinct provisioned evidence allowed_signers
     file (same key across both roles is refused; only ssh-ed25519 accepted),
     bound by SHA-256 digest inside the signed approval.
  3. Closed canonical lab registry: author_lab and reviewer_lab must resolve to
     known, distinct canonical labs (aliases like anthropic/claude fail closed).
  4. Separate-identity production trust root: production mode requires the fixed
     DEFAULT_POLICY_DIR and its signer files to be owned by trusted root/service
     UID (default 0, distinct from unprivileged agent processes) and stamps
     ledger_mode="production" in genesis. Rehearsal mode requires an isolated
     non-production --policy-dir with ledger_mode="rehearsal" and never shares
     credit or cap state with production.
  5. Durability & integrity boundary: `init` writes complete records via write-all
     loops, fsyncs every file, fsyncs the policy directory, and fsyncs every
     newly created parent directory component. The SHA-256 hash chain detects
     in-place tampering and mid-file deletion; protection against whole-file
     storage snapshot rollback relies on root/service-owned immutable storage
     (or an external monotonic high-water counter outside the ledger file).
  6. Post-wait under-lock revalidation: sanitized git environment (all GIT_*
     stripped) verifies repo root + HEAD and re-samples real UTC clock UNDER
     the exclusive timed lock AFTER interactive TTY confirmation.
  7. One incident, one exact commit SHA & rolling 30-day cap: exact identical
     signed approval bytes return ALREADY_RECORDED (0 extra slots); any other
     approval for an already-recorded incident_id (on the same or any different
     commit SHA) refuses with REPLAY_CONFLICT. Rolling 30-day cap is 2.
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional

SCHEMA_VERSION = 2
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
INCIDENT_RE = re.compile(r"^[A-Za-z0-9._:-]{3,80}$")
REPO_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
NONCE_RE = re.compile(r"^[A-Za-z0-9._-]{16,128}$")
LEDGER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,128}$")

ALLOWED_SCOPES = frozenset({"route_repair", "security_fix"})
ALLOWED_MODES = frozenset({"production", "rehearsal"})
MIN_TTL_SECONDS = 3600
MAX_TTL_SECONDS = 24 * 3600
ROLLING_WINDOW_SECONDS = 30 * 24 * 3600
MAX_MONTHLY_ACTIVATIONS = 2
MAX_JSON_BYTES = 1 << 20  # 1 MiB
LOCK_TIMEOUT_SECONDS = 10.0

DEFAULT_POLICY_DIR = Path("/var/lib/clavain/route-recovery")
TRUSTED_POLICY_OWNER_UID = 0
SSH_KEYGEN_BIN = "/usr/bin/ssh-keygen"
GIT_BIN = "/usr/bin/git"

APPROVAL_SIG_NAMESPACE = "clavain-route-recovery-approval-v2"
EVIDENCE_SIG_NAMESPACE = "clavain-route-recovery-evidence-v2"
OPERATOR_PRINCIPAL = "clavain-recovery-operator"
EVIDENCE_PRINCIPAL = "clavain-recovery-evidence"

# Closed canonical lab registry — unknown names fail closed; same-lab aliases collapse.
CANONICAL_LAB_REGISTRY: dict[str, str] = {
    "anthropic": "anthropic",
    "claude": "anthropic",
    "claude-opus": "anthropic",
    "claude-sonnet": "anthropic",
    "claude-haiku": "anthropic",
    "opus": "anthropic",
    "sonnet": "anthropic",
    "haiku": "anthropic",
    "openai": "openai",
    "gpt": "openai",
    "codex": "openai",
    "astra": "openai",
    "google": "google",
    "google-deepmind": "google",
    "deepmind": "google",
    "gemini": "google",
    "neon": "google",
    "meta": "meta",
    "llama": "meta",
    "xai": "xai",
    "grok": "xai",
    "mistral": "mistral",
}

# Advisory/early-warning markers (UX guard only; cryptographic operator key is authority).
AUTOMATED_ENV_MARKERS = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CODEX_SANDBOX",
    "CODEX_CI",
    "AI_AGENT",
    "AGENT_SESSION",
    "CI",
    "GITHUB_ACTIONS",
)

ALLOWED_APPROVAL_KEYS = frozenset(
    {
        "schema_version",
        "incident_id",
        "repo_id",
        "commit_sha",
        "scope_class",
        "grants_merge_or_publish",
        "canary_down",
        "route_outage_hours",
        "issued_at",
        "expires_at",
        "evidence_sha256",
        "ledger_id",
        "nonce",
    }
)

ALLOWED_EVIDENCE_KEYS = frozenset(
    {
        "schema_version",
        "repo_id",
        "commit_sha",
        "author_lab",
        "reviewer_lab",
        "verdict",
        "open_blocking_findings",
        "unresolved_prior_fails",
        "fresh_guest_checks_passed",
        "fresh_guest_commit_sha",
        "issued_at",
    }
)


class RecoveryRefusal(Exception):
    """Fail-closed refusal carrying a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class RecoveryResult:
    status: str  # "RECORDED" | "ALREADY_RECORDED"
    mode: str  # "production" | "rehearsal"
    incident_id: str
    repo_id: str
    commit_sha: str
    scope_class: str
    approval_sha256: str
    activations_in_window: int
    ledger_id: str


def _reject_dup_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        if k in out:
            raise RecoveryRefusal("INVALID_JSON", f"duplicate JSON key: {k!r}")
        out[k] = v
    return out


def _reject_non_finite(token: str) -> object:
    raise RecoveryRefusal("INVALID_JSON", f"non-finite JSON number rejected: {token!r}")


def _strict_json_loads(raw_text: str, label: str, error_code: str = "INVALID_JSON") -> dict:
    try:
        obj = json.loads(
            raw_text,
            object_pairs_hook=_reject_dup_keys,
            parse_constant=_reject_non_finite,
        )
    except RecoveryRefusal as exc:
        raise RecoveryRefusal(error_code, f"{label}: {exc.message}") from exc
    except Exception as exc:
        raise RecoveryRefusal(error_code, f"{label} failed strict JSON parse") from exc
    if not isinstance(obj, dict):
        raise RecoveryRefusal(error_code, f"{label} must be a JSON object")
    return obj


def _parse_utc(ts: object, field_name: str, error_code: str = "INVALID_TIMESTAMP") -> dt.datetime:
    if not isinstance(ts, str) or not ts.strip():
        raise RecoveryRefusal(error_code, f"missing or non-string {field_name}")
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise RecoveryRefusal(error_code, f"malformed {field_name}") from exc
    if parsed.tzinfo is None:
        raise RecoveryRefusal(error_code, f"{field_name} must include UTC offset")
    try:
        return parsed.astimezone(dt.timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise RecoveryRefusal(error_code, f"out-of-range {field_name}") from exc


def _write_all(fd: int, data: bytes, label: str, write_fn: Callable[[int, bytes], int] = os.write) -> None:
    """Write every byte in data, failing closed on zero progress or OSError (R1)."""
    view = memoryview(data)
    written = 0
    total = len(data)
    while written < total:
        try:
            n = write_fn(fd, view[written:])
        except OSError as exc:
            raise RecoveryRefusal("LEDGER_ERROR", f"write failed for {label}") from exc
        if not isinstance(n, int) or n <= 0:
            raise RecoveryRefusal("LEDGER_ERROR", f"short/zero-progress write for {label}")
        written += n


def _fsync_fd(fd: int, label: str, fsync_fn: Callable[[int], None] = os.fsync) -> None:
    try:
        fsync_fn(fd)
    except OSError as exc:
        raise RecoveryRefusal("LEDGER_ERROR", f"fsync failed for {label}") from exc


def _fsync_dir_path(path: Path, label: str, fsync_fn: Callable[[int], None] = os.fsync) -> None:
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        dfd = os.open(str(path), flags)
    except OSError as exc:
        raise RecoveryRefusal("LEDGER_ERROR", f"cannot open {label} for fsync") from exc
    try:
        _fsync_fd(dfd, label, fsync_fn=fsync_fn)
    finally:
        os.close(dfd)


def _open_dir_safe(path: Path, label: str, expected_uid: Optional[int] = None) -> int:
    if not path.is_absolute():
        path = path.resolve()
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        dfd = os.open(str(path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RecoveryRefusal("UNSAFE_PATH", f"{label} directory is a symlink") from exc
        if exc.errno == errno.ENOENT:
            raise RecoveryRefusal("POLICY_DIR_MISSING", f"{label} directory missing") from exc
        raise RecoveryRefusal("UNSAFE_PATH", f"cannot open {label} directory") from exc
    try:
        st = os.fstat(dfd)
        if not stat.S_ISDIR(st.st_mode):
            raise RecoveryRefusal("UNSAFE_PATH", f"{label} is not a directory")
        if st.st_mode & 0o022:
            raise RecoveryRefusal("UNSAFE_PERMISSIONS", f"{label} directory is group/world writable")
        if expected_uid is not None and st.st_uid != expected_uid:
            raise RecoveryRefusal(
                "UNSAFE_TRUST_ROOT_OWNER",
                f"{label} directory owner uid {st.st_uid} != required trusted uid {expected_uid}",
            )
    except Exception:
        os.close(dfd)
        raise
    return dfd


def _check_ancestor_dirs_safe(path: Path, label: str) -> None:
    """Verify parent directories up to filesystem root are not symlinks or group/world writable."""
    abs_path = path if path.is_absolute() else Path(os.getcwd()) / path
    parts = abs_path.parts
    cur = Path(parts[0])
    for comp in parts[1:-1]:
        cur = cur / comp
        try:
            st = os.lstat(cur)
        except OSError as exc:
            raise RecoveryRefusal("UNSAFE_PATH", f"cannot stat ancestor of {label}") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise RecoveryRefusal("UNSAFE_PATH", f"ancestor of {label} is symlink or non-directory")
        if (st.st_mode & 0o022) and not (st.st_mode & stat.S_ISVTX):
            raise RecoveryRefusal("UNSAFE_PERMISSIONS", f"ancestor of {label} is writable without sticky bit")


def _read_regular_file_nofollow(path: Path, label: str, max_bytes: int = MAX_JSON_BYTES) -> tuple[bytes, tuple[int, int]]:
    _check_ancestor_dirs_safe(path, label)
    dfd = _open_dir_safe(path.parent, f"{label} parent", expected_uid=None)
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(path.name, flags, dir_fd=dfd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RecoveryRefusal("UNSAFE_PATH", f"{label} is a symlink") from exc
            if exc.errno == errno.ENOENT:
                raise RecoveryRefusal("MISSING_FILE", f"{label} is missing") from exc
            raise RecoveryRefusal("READ_ERROR", f"cannot open {label}") from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise RecoveryRefusal("UNSAFE_PATH", f"{label} is not a regular file")
            if st.st_mode & 0o022:
                raise RecoveryRefusal("UNSAFE_PERMISSIONS", f"{label} is group/world writable")
            if st.st_size > max_bytes:
                raise RecoveryRefusal("FILE_TOO_LARGE", f"{label} exceeds size limit")
            chunks: list[bytes] = []
            total = 0
            while True:
                try:
                    buf = os.read(fd, 65536)
                except OSError as exc:
                    raise RecoveryRefusal("READ_ERROR", f"read failed for {label}") from exc
                if not buf:
                    break
                total += len(buf)
                if total > max_bytes:
                    raise RecoveryRefusal("FILE_TOO_LARGE", f"{label} exceeds size limit")
                chunks.append(buf)
            return b"".join(chunks), (st.st_dev, st.st_ino)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def _parse_ed25519_allowed_signers(raw: bytes, expected_principal: str, label: str) -> set[str]:
    """Validate allowed_signers contains only ssh-ed25519 keys for expected_principal."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RecoveryRefusal("INVALID_SIGNERS", f"{label} is not valid UTF-8") from exc
    keys: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) < 3:
            raise RecoveryRefusal("INVALID_SIGNERS", f"{label}:{lineno} malformed allowed_signers entry")
        principal, key_type, key_blob = parts[0], parts[1], parts[2]
        if principal != expected_principal:
            raise RecoveryRefusal("INVALID_SIGNERS", f"{label}:{lineno} principal does not match {expected_principal}")
        if key_type != "ssh-ed25519":
            raise RecoveryRefusal("INVALID_SIGNERS", f"{label}:{lineno} requires ssh-ed25519 key type")
        keys.add(f"{key_type}:{key_blob}")
    if not keys:
        raise RecoveryRefusal("INVALID_SIGNERS", f"{label} contains no ssh-ed25519 signer entries")
    return keys


def _sanitized_git_env() -> dict[str, str]:
    clean: dict[str, str] = {}
    for k, v in os.environ.items():
        if k.startswith("GIT_"):
            continue
        if k in ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR"):
            clean[k] = v
    clean.setdefault("PATH", "/usr/bin:/bin")
    clean["GIT_CONFIG_NOSYSTEM"] = "1"
    clean["GIT_CONFIG_GLOBAL"] = "/dev/null"
    clean["GIT_TERMINAL_PROMPT"] = "0"
    return clean


def _git_verify_repo_and_head(
    repo_path: Path,
    git_bin: str = GIT_BIN,
    caller_env: Optional[Mapping[str, str]] = None,
) -> str:
    env = _sanitized_git_env()
    try:
        resolved = repo_path.resolve(strict=True)
    except OSError as exc:
        raise RecoveryRefusal("GIT_ERROR", "repo path does not exist") from exc
    if not resolved.is_dir():
        raise RecoveryRefusal("GIT_ERROR", "repo path is not a directory")

    # When running as root (production policy owner UID 0) on an operator-owned repo,
    # validate repo safety & optional SUDO_UID and pass an explicit path-scoped
    # -c safe.directory=<resolved> to read-only rev-parse so git does not fail with
    # dubious ownership after environment sanitization (RN-1).
    git_prefix = [git_bin]
    if os.geteuid() == 0:
        try:
            rst = os.lstat(resolved)
        except OSError as exc:
            raise RecoveryRefusal("GIT_ERROR", "cannot stat repo root") from exc
        if rst.st_mode & 0o002:
            raise RecoveryRefusal("UNSAFE_PERMISSIONS", "repo root is world-writable")
        src_env = os.environ if caller_env is None else caller_env
        sudo_uid_raw = src_env.get("SUDO_UID")
        if sudo_uid_raw is not None and sudo_uid_raw != "":
            try:
                sudo_uid = int(sudo_uid_raw)
            except ValueError as exc:
                raise RecoveryRefusal("GIT_ERROR", "invalid SUDO_UID") from exc
            if rst.st_uid not in (0, sudo_uid):
                raise RecoveryRefusal("UNSAFE_PERMISSIONS", "repo owner does not match root or SUDO_UID")
        git_prefix.extend(["-c", f"safe.directory={resolved}"])

    try:
        top = subprocess.run(
            [*git_prefix, "-C", str(resolved), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            check=False,
        )
    except Exception as exc:
        raise RecoveryRefusal("GIT_ERROR", "failed to inspect git toplevel") from exc
    if top.returncode != 0:
        raise RecoveryRefusal("GIT_ERROR", "repo is not a valid git worktree")
    if Path(top.stdout.strip()).resolve() != resolved:
        raise RecoveryRefusal("GIT_ERROR", "repo path does not match resolved git worktree root")

    try:
        proc = subprocess.run(
            [*git_prefix, "-C", str(resolved), "rev-parse", "--verify", "HEAD^{commit}"],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            check=False,
        )
    except Exception as exc:
        raise RecoveryRefusal("GIT_ERROR", "failed to inspect git HEAD") from exc
    if proc.returncode != 0:
        raise RecoveryRefusal("GIT_ERROR", "git rev-parse HEAD failed")
    sha = proc.stdout.strip()
    if not HEX40_RE.fullmatch(sha):
        raise RecoveryRefusal("GIT_ERROR", "unexpected git HEAD format")
    return sha


def _verify_ssh_signature(
    *,
    payload_bytes: bytes,
    sig_bytes: bytes,
    allowed_signers_bytes: bytes,
    principal: str,
    namespace: str,
    label: str,
    ssh_keygen_bin: str = SSH_KEYGEN_BIN,
) -> None:
    if not sig_bytes.strip():
        raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", f"{label} signature is empty")
    if not allowed_signers_bytes.strip():
        raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", f"{label} allowed_signers is empty")
    if not os.path.isfile(ssh_keygen_bin) or not os.access(ssh_keygen_bin, os.X_OK):
        raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", "trusted ssh-keygen verifier unavailable")

    with tempfile.TemporaryDirectory(prefix="clavain-sigverify-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        sig_file = Path(tmpdir) / "detached.sig"
        sig_file.write_bytes(sig_bytes)
        os.chmod(sig_file, 0o600)
        signers_file = Path(tmpdir) / "allowed_signers"
        signers_file.write_bytes(allowed_signers_bytes)
        os.chmod(signers_file, 0o600)
        try:
            proc = subprocess.run(
                [
                    ssh_keygen_bin,
                    "-Y",
                    "verify",
                    "-f",
                    str(signers_file),
                    "-I",
                    principal,
                    "-n",
                    namespace,
                    "-s",
                    str(sig_file),
                ],
                input=payload_bytes,
                capture_output=True,
                timeout=15,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                check=False,
            )
        except FileNotFoundError as exc:
            raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", "trusted ssh-keygen verifier unavailable") from exc
        except Exception as exc:
            raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", f"{label} verification error") from exc
        if proc.returncode != 0:
            raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", f"{label} detached signature rejected")


def _canonicalize_lab(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise RecoveryRefusal("MISSING_REVIEW_EVIDENCE", f"evidence missing {field_name}")
    norm = raw.strip().lower()
    canonical = CANONICAL_LAB_REGISTRY.get(norm)
    if canonical is None:
        raise RecoveryRefusal("UNKNOWN_LAB", f"{field_name} is not in closed canonical lab registry")
    return canonical


def _validate_approval_schema(approval: dict, expected_repo_id: str, expected_evidence_sha: str) -> dict:
    keys = set(approval.keys())
    if keys != ALLOWED_APPROVAL_KEYS:
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "approval keys do not match schema v2")

    if type(approval["schema_version"]) is not int or approval["schema_version"] != SCHEMA_VERSION:
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "approval schema_version must be integer 2")

    incident_id = approval["incident_id"]
    if not isinstance(incident_id, str) or not INCIDENT_RE.fullmatch(incident_id):
        raise RecoveryRefusal("INVALID_INCIDENT", "missing or malformed incident_id")

    repo_id = approval["repo_id"]
    if not isinstance(repo_id, str) or not REPO_ID_RE.fullmatch(repo_id):
        raise RecoveryRefusal("INVALID_REPO_ID", "malformed approval repo_id")
    if repo_id != expected_repo_id:
        raise RecoveryRefusal("REPO_MISMATCH", "approval repo_id does not match requested --repo-id")

    commit_sha = approval["commit_sha"]
    if not isinstance(commit_sha, str) or not HEX40_RE.fullmatch(commit_sha):
        raise RecoveryRefusal("INVALID_COMMIT_HASH", "approval commit_sha must be 40 lowercase hex chars")

    scope_class = approval["scope_class"]
    if not isinstance(scope_class, str) or scope_class not in ALLOWED_SCOPES:
        raise RecoveryRefusal("FORBIDDEN_SCOPE", "scope_class not allowed")

    if approval["grants_merge_or_publish"] is not False:
        raise RecoveryRefusal("FORBIDDEN_AUTHORITY", "grants_merge_or_publish must be false")

    canary_down = approval["canary_down"]
    outage_hours = approval["route_outage_hours"]
    if type(canary_down) is not bool:
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "canary_down must be boolean")
    if type(outage_hours) not in (int, float):
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "route_outage_hours must be finite non-negative number")
    try:
        is_finite = math.isfinite(outage_hours)
    except OverflowError as exc:
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "route_outage_hours overflow") from exc
    if not is_finite or outage_hours < 0:
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "route_outage_hours must be finite non-negative number")
    # Strict contract: route failed > 72h (R4 Opus).
    if not canary_down and outage_hours <= 72:
        raise RecoveryRefusal("ROUTE_NOT_ELIGIBLE", "requires canary_down=true or route_outage_hours>72")

    issued_at = _parse_utc(approval["issued_at"], "issued_at")
    expires_at = _parse_utc(approval["expires_at"], "expires_at")
    ttl = (expires_at - issued_at).total_seconds()
    if ttl < MIN_TTL_SECONDS or ttl > MAX_TTL_SECONDS:
        raise RecoveryRefusal(
            "INVALID_TTL",
            f"approval TTL must be between {MIN_TTL_SECONDS}s and {MAX_TTL_SECONDS}s",
        )

    ev_sha = approval["evidence_sha256"]
    if not isinstance(ev_sha, str) or not HEX64_RE.fullmatch(ev_sha):
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "evidence_sha256 must be 64 lowercase hex chars")
    if ev_sha != expected_evidence_sha:
        raise RecoveryRefusal("EVIDENCE_DIGEST_MISMATCH", "signed approval evidence_sha256 != actual evidence SHA-256")

    ledger_id = approval["ledger_id"]
    if not isinstance(ledger_id, str) or not LEDGER_ID_RE.fullmatch(ledger_id):
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "malformed approval ledger_id")

    nonce = approval["nonce"]
    if not isinstance(nonce, str) or not NONCE_RE.fullmatch(nonce):
        raise RecoveryRefusal("INVALID_APPROVAL_SCHEMA", "malformed approval nonce")

    return {
        "incident_id": incident_id,
        "repo_id": repo_id,
        "commit_sha": commit_sha,
        "scope_class": scope_class,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "ledger_id": ledger_id,
        "evidence_sha256": ev_sha,
        "nonce": nonce,
    }


def _validate_evidence_schema(evidence: dict, repo_id: str, commit_sha: str) -> tuple[str, str]:
    keys = set(evidence.keys())
    if keys != ALLOWED_EVIDENCE_KEYS:
        raise RecoveryRefusal("INVALID_EVIDENCE_SCHEMA", "evidence keys do not match schema v2")
    if type(evidence["schema_version"]) is not int or evidence["schema_version"] != SCHEMA_VERSION:
        raise RecoveryRefusal("INVALID_EVIDENCE_SCHEMA", "evidence schema_version must be integer 2")
    if evidence["repo_id"] != repo_id:
        raise RecoveryRefusal("REPO_MISMATCH", "evidence repo_id does not match approval repo_id")
    if evidence["commit_sha"] != commit_sha:
        raise RecoveryRefusal("REVIEW_HASH_MISMATCH", "evidence commit_sha does not match approval commit_sha")
    _parse_utc(evidence["issued_at"], "evidence.issued_at")

    author_lab = _canonicalize_lab(evidence["author_lab"], "author_lab")
    reviewer_lab = _canonicalize_lab(evidence["reviewer_lab"], "reviewer_lab")
    if author_lab == reviewer_lab:
        raise RecoveryRefusal("REVIEWER_NOT_INDEPENDENT", "reviewer_lab resolves to same canonical lab as author_lab")
    if evidence["verdict"] != "PASS":
        raise RecoveryRefusal("MISSING_REVIEW_PASS", "independent review verdict must be PASS")
    if type(evidence["open_blocking_findings"]) is not int or evidence["open_blocking_findings"] != 0:
        raise RecoveryRefusal("OPEN_BLOCKING_FINDINGS", "open_blocking_findings must be integer 0")
    if type(evidence["unresolved_prior_fails"]) is not int or evidence["unresolved_prior_fails"] != 0:
        raise RecoveryRefusal("UNRESOLVED_PRIOR_FAILS", "unresolved_prior_fails must be integer 0")
    if evidence["fresh_guest_checks_passed"] is not True:
        raise RecoveryRefusal("MISSING_FRESH_GUEST_PASS", "fresh_guest_checks_passed must be true")
    if evidence["fresh_guest_commit_sha"] != commit_sha:
        raise RecoveryRefusal("FRESH_GUEST_HASH_MISMATCH", "fresh_guest_commit_sha does not match approval commit_sha")
    return author_lab, reviewer_lab


def _validate_interactive_confirmation(
    env: Mapping[str, str],
    is_tty: bool,
    confirm_reader: Callable[[str], str],
    parsed_approval: dict,
) -> None:
    """Advisory TTY confirmation UX layer (cryptographic operator signature is authority)."""
    for marker in AUTOMATED_ENV_MARKERS:
        if env.get(marker):
            raise RecoveryRefusal(
                "AGENT_INVOCATION_FORBIDDEN",
                f"automated environment marker {marker} is set; interactive operator TTY required",
            )
    if not is_tty:
        raise RecoveryRefusal("NON_TTY_FORBIDDEN", "interactive operator terminal (TTY) required")

    expected = f"RECOVER {parsed_approval['incident_id']} {parsed_approval['commit_sha'][:12]}"
    prompt = (
        f"Authorize route-only recovery:\n"
        f"  incident : {parsed_approval['incident_id']}\n"
        f"  repo     : {parsed_approval['repo_id']}\n"
        f"  commit   : {parsed_approval['commit_sha']}\n"
        f"  scope    : {parsed_approval['scope_class']}\n"
        f"  evidence : {parsed_approval['evidence_sha256'][:16]}...\n"
        f"Type '{expected}' to continue: "
    )
    reply = confirm_reader(prompt).strip()
    if reply != expected:
        raise RecoveryRefusal("HUMAN_CONFIRMATION_FAILED", "interactive confirmation phrase did not match")


def _compute_entry_hash(entry_without_hash: dict) -> str:
    canonical = json.dumps(entry_without_hash, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _acquire_lock_timed(lock_fd: int, timeout_sec: float = LOCK_TIMEOUT_SECONDS) -> None:
    deadline = time.monotonic() + timeout_sec
    while True:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise RecoveryRefusal("LOCK_TIMEOUT", "timed out waiting for policy ledger lock")
            time.sleep(0.02)
        except OSError as exc:
            raise RecoveryRefusal("LEDGER_ERROR", "flock failed") from exc


def _create_missing_dirs_privately(policy_dir: Path) -> list[Path]:
    """Create missing directory components with mode 0700 without chmodding any existing directory (R2/R3)."""
    abs_dir = policy_dir if policy_dir.is_absolute() else Path(os.getcwd()) / policy_dir
    to_create: list[Path] = []
    cur = abs_dir
    while True:
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            to_create.append(cur)
            parent = cur.parent
            if parent == cur:
                raise RecoveryRefusal("UNSAFE_PATH", "cannot resolve filesystem root for policy_dir")
            cur = parent
            continue
        except OSError as exc:
            raise RecoveryRefusal("UNSAFE_PATH", "cannot stat policy_dir ancestor") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise RecoveryRefusal("UNSAFE_PATH", "policy_dir ancestor is symlink or non-directory")
        break

    created: list[Path] = []
    for d in reversed(to_create):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            continue
        except OSError as exc:
            raise RecoveryRefusal("LEDGER_ERROR", f"failed to create policy directory component") from exc
        created.append(d)
    return created


def init_policy_dir(
    *,
    policy_dir: Path,
    operator_signers: Path,
    evidence_signers: Path,
    ledger_id: Optional[str] = None,
    ledger_mode: str = "production",
    _write_fn: Callable[[int, bytes], int] = os.write,
    _fsync_fn: Callable[[int], None] = os.fsync,
) -> dict:
    """Explicitly provision a policy root with distinct Ed25519 signers and hash-chained genesis ledger."""
    if ledger_mode not in ALLOWED_MODES:
        raise RecoveryRefusal("INVALID_MODE", "ledger_mode must be 'production' or 'rehearsal'")
    lid = ledger_id or f"ledger-{secrets.token_hex(12)}"
    if not LEDGER_ID_RE.fullmatch(lid):
        raise RecoveryRefusal("INVALID_LEDGER_ID", "malformed ledger_id")

    op_bytes, _ = _read_regular_file_nofollow(operator_signers, "operator_signers")
    ev_bytes, _ = _read_regular_file_nofollow(evidence_signers, "evidence_signers")
    op_keys = _parse_ed25519_allowed_signers(op_bytes, OPERATOR_PRINCIPAL, "operator_signers")
    ev_keys = _parse_ed25519_allowed_signers(ev_bytes, EVIDENCE_PRINCIPAL, "evidence_signers")
    if op_keys & ev_keys:
        raise RecoveryRefusal(
            "SIGNER_ROLE_COLLISION",
            "operator_signers and evidence_signers must not share any public key",
        )

    created_dirs = _create_missing_dirs_privately(policy_dir)
    _check_ancestor_dirs_safe(policy_dir / "ledger.jsonl", "policy ledger")
    # Open existing or newly created directory WITHOUT modifying mode on existing directories (R2).
    dfd = _open_dir_safe(policy_dir, "policy", expected_uid=os.getuid())
    try:
        try:
            os.stat("ledger.jsonl", dir_fd=dfd)
            raise RecoveryRefusal("ALREADY_INITIALIZED", "policy ledger is already provisioned")
        except FileNotFoundError:
            pass

        for fname, content, mode in (
            ("operator.allowed_signers", op_bytes, 0o400),
            ("evidence.allowed_signers", ev_bytes, 0o400),
        ):
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            try:
                fd = os.open(fname, flags, mode, dir_fd=dfd)
            except FileExistsError as exc:
                raise RecoveryRefusal("ALREADY_INITIALIZED", f"{fname} already exists") from exc
            except OSError as exc:
                raise RecoveryRefusal("LEDGER_ERROR", f"cannot create {fname}") from exc
            try:
                _write_all(fd, content, fname, write_fn=_write_fn)
                _fsync_fd(fd, fname, fsync_fn=_fsync_fn)
            finally:
                os.close(fd)

        try:
            lfd = os.open(
                "ledger.lock",
                os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                0o600,
                dir_fd=dfd,
            )
        except OSError as exc:
            raise RecoveryRefusal("LEDGER_ERROR", "cannot create ledger.lock") from exc
        try:
            _fsync_fd(lfd, "ledger.lock", fsync_fn=_fsync_fn)
        finally:
            os.close(lfd)

        genesis_body = {
            "schema_version": SCHEMA_VERSION,
            "type": "genesis",
            "ledger_mode": ledger_mode,
            "ledger_id": lid,
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "prev_hash": "0" * 64,
        }
        genesis = dict(genesis_body)
        genesis["entry_hash"] = _compute_entry_hash(genesis_body)
        genesis_bytes = (json.dumps(genesis, sort_keys=True) + "\n").encode("utf-8")

        try:
            gfd = os.open(
                "ledger.jsonl",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
                0o600,
                dir_fd=dfd,
            )
        except FileExistsError as exc:
            raise RecoveryRefusal("ALREADY_INITIALIZED", "ledger.jsonl already exists") from exc
        except OSError as exc:
            raise RecoveryRefusal("LEDGER_ERROR", "cannot create ledger.jsonl") from exc
        try:
            _write_all(gfd, genesis_bytes, "ledger.jsonl", write_fn=_write_fn)
            _fsync_fd(gfd, "ledger.jsonl", fsync_fn=_fsync_fn)
        finally:
            os.close(gfd)

        # Fsync policy dir AND every ancestor directory up to filesystem root in bottom-up order,
        # ensuring durability even when a concurrent initializer created nested parent directories
        # before pausing (R3).
        _fsync_fd(dfd, "policy_dir", fsync_fn=_fsync_fn)
        abs_policy = policy_dir if policy_dir.is_absolute() else Path(os.getcwd()) / policy_dir
        cur = abs_policy.parent
        seen_parents: set[Path] = set()
        while cur not in seen_parents:
            seen_parents.add(cur)
            _fsync_dir_path(cur, f"ancestor({cur.name or '/'})", fsync_fn=_fsync_fn)
            if cur.parent == cur:
                break
            cur = cur.parent

        return {
            "ok": True,
            "status": "INITIALIZED",
            "ledger_mode": ledger_mode,
            "ledger_id": lid,
            "policy_dir": str(policy_dir),
        }
    finally:
        os.close(dfd)


def _validate_ledger_bytes(raw_bytes: bytes, expected_ledger_id: str, expected_mode: str) -> tuple[list[dict], str]:
    """Validate framing, UTF-8, strict JSON, mode binding, schema v2, and SHA-256 hash chain across ALL rows."""
    if not raw_bytes:
        raise RecoveryRefusal("CORRUPT_LEDGER", "ledger file is empty")
    if not raw_bytes.endswith(b"\n"):
        raise RecoveryRefusal("UNTERMINATED_LEDGER_TAIL", "ledger tail lacks terminating newline; refusing unchanged")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RecoveryRefusal("CORRUPT_LEDGER", "ledger contains invalid UTF-8") from exc

    lines = text.splitlines()
    if not lines:
        raise RecoveryRefusal("CORRUPT_LEDGER", "ledger has no records")

    prev_hash = "0" * 64
    activations: list[dict] = []
    for idx, line in enumerate(lines, start=1):
        if not line.strip():
            raise RecoveryRefusal("CORRUPT_LEDGER", f"blank line at ledger line {idx}")
        entry = _strict_json_loads(line, f"ledger[{idx}]", error_code="CORRUPT_LEDGER")
        if type(entry.get("schema_version")) is not int or entry["schema_version"] != SCHEMA_VERSION:
            raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] invalid schema_version")
        entry_hash = entry.get("entry_hash")
        if not isinstance(entry_hash, str) or not HEX64_RE.fullmatch(entry_hash):
            raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] missing/invalid entry_hash")
        if entry.get("prev_hash") != prev_hash:
            raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] hash-chain break")

        body = {k: v for k, v in entry.items() if k != "entry_hash"}
        if _compute_entry_hash(body) != entry_hash:
            raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] entry_hash mismatch")

        rec_type = entry.get("type")
        if idx == 1:
            if rec_type != "genesis":
                raise RecoveryRefusal("CORRUPT_LEDGER", "ledger line 1 must be genesis record")
            if entry.get("ledger_mode") != expected_mode:
                raise RecoveryRefusal(
                    "LEDGER_MODE_MISMATCH",
                    f"ledger genesis mode {entry.get('ledger_mode')!r} != requested mode {expected_mode!r}",
                )
            if entry.get("ledger_id") != expected_ledger_id:
                raise RecoveryRefusal("LEDGER_ID_MISMATCH", "approval ledger_id does not match provisioned ledger")
            _parse_utc(entry.get("created_at"), "genesis.created_at", error_code="CORRUPT_LEDGER")
        else:
            if rec_type != "activation":
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] unexpected record type")
            required = {
                "schema_version",
                "type",
                "mode",
                "ledger_id",
                "recorded_at",
                "incident_id",
                "repo_id",
                "commit_sha",
                "scope_class",
                "approval_sha256",
                "evidence_sha256",
                "author_lab",
                "reviewer_lab",
                "grants_merge_or_publish",
                "prev_hash",
                "entry_hash",
            }
            if set(entry.keys()) != required:
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] schema fields mismatch")
            if entry["mode"] != expected_mode:
                raise RecoveryRefusal("LEDGER_MODE_MISMATCH", f"ledger[{idx}] activation mode drift")
            if entry["ledger_id"] != expected_ledger_id:
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] ledger_id drift")
            if entry["grants_merge_or_publish"] is not False:
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] invalid authority flag")
            if not isinstance(entry["approval_sha256"], str) or not HEX64_RE.fullmatch(entry["approval_sha256"]):
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] invalid approval_sha256")
            if not isinstance(entry["commit_sha"], str) or not HEX40_RE.fullmatch(entry["commit_sha"]):
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] invalid commit_sha")
            if not isinstance(entry["scope_class"], str) or entry["scope_class"] not in ALLOWED_SCOPES:
                raise RecoveryRefusal("CORRUPT_LEDGER", f"ledger[{idx}] invalid scope_class")
            _parse_utc(entry["recorded_at"], f"ledger[{idx}].recorded_at", error_code="CORRUPT_LEDGER")
            activations.append(entry)

        prev_hash = entry_hash

    return activations, prev_hash


def _default_confirm_reader(prompt: str) -> str:
    sys.stderr.write(prompt)
    sys.stderr.flush()
    line = sys.stdin.readline()
    sys.stderr.write("\n")
    sys.stderr.flush()
    return line


def record_route_only_recovery(
    *,
    repo_path: Path,
    repo_id: str,
    approval_path: Path,
    approval_sig_path: Path,
    evidence_path: Path,
    evidence_sig_path: Path,
    rehearsal: bool = False,
    policy_dir: Optional[Path] = None,
    # Internal test hooks (not exposed as CLI flags)
    _env: Optional[Mapping[str, str]] = None,
    _is_tty: Optional[bool] = None,
    _confirm_reader: Optional[Callable[[str], str]] = None,
    _clock_fn: Optional[Callable[[], dt.datetime]] = None,
    _ssh_keygen_bin: str = SSH_KEYGEN_BIN,
    _git_bin: str = GIT_BIN,
    _lock_timeout_sec: float = LOCK_TIMEOUT_SECONDS,
    _default_policy_dir: Path = DEFAULT_POLICY_DIR,
    _trusted_policy_owner_uid: int = TRUSTED_POLICY_OWNER_UID,
    _write_fn: Callable[[int, bytes], int] = os.write,
    _fsync_fn: Callable[[int], None] = os.fsync,
) -> RecoveryResult:
    """Validate all cryptographic, trust-root, evidence, freshness, and cap invariants and record atomically."""
    if not REPO_ID_RE.fullmatch(repo_id):
        raise RecoveryRefusal("INVALID_REPO_ID", "malformed --repo-id")

    if rehearsal:
        if policy_dir is None:
            raise RecoveryRefusal("POLICY_DIR_REQUIRED", "--rehearsal requires explicit isolated --policy-dir")
        # Never allow rehearsal to target the production policy root (R3 Opus).
        try:
            if policy_dir.resolve() == _default_policy_dir.resolve():
                raise RecoveryRefusal("REHEARSAL_PRODUCTION_DIR_FORBIDDEN", "rehearsal must not target production policy dir")
        except OSError:
            pass
        active_policy_dir = policy_dir
        mode = "rehearsal"
        required_owner_uid = os.getuid()
    else:
        if policy_dir is not None:
            raise RecoveryRefusal("POLICY_DIR_OVERRIDE_FORBIDDEN", "production mode forbids overriding policy directory")
        active_policy_dir = _default_policy_dir
        mode = "production"
        # Production trust root MUST be owned by trusted root/service UID (default 0) so
        # unprivileged same-UID agents cannot delete or re-initialize signers/cap (R2 Opus).
        required_owner_uid = _trusted_policy_owner_uid

    run_env = os.environ if _env is None else _env
    tty_flag = (sys.stdin.isatty() and sys.stdout.isatty()) if _is_tty is None else _is_tty
    reader = _default_confirm_reader if _confirm_reader is None else _confirm_reader
    clock = (lambda: dt.datetime.now(dt.timezone.utc)) if _clock_fn is None else _clock_fn

    # 1. Open and validate provisioned policy root & distinct Ed25519 signers files.
    _check_ancestor_dirs_safe(active_policy_dir / "ledger.jsonl", "policy ledger")
    dfd = _open_dir_safe(active_policy_dir, "policy", expected_uid=required_owner_uid)
    try:
        signer_bytes_map: dict[str, bytes] = {}
        for signer_name in ("operator.allowed_signers", "evidence.allowed_signers"):
            sflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                sfd = os.open(signer_name, sflags, dir_fd=dfd)
            except OSError as exc:
                raise RecoveryRefusal("SIGNER_VERIFICATION_FAILED", f"missing trusted {signer_name}") from exc
            try:
                sst = os.fstat(sfd)
                if not stat.S_ISREG(sst.st_mode) or sst.st_nlink != 1 or (sst.st_mode & 0o022):
                    raise RecoveryRefusal("UNSAFE_PERMISSIONS", f"unsafe {signer_name} permissions")
                if sst.st_uid != required_owner_uid:
                    raise RecoveryRefusal("UNSAFE_TRUST_ROOT_OWNER", f"{signer_name} owner uid mismatch")
                if sst.st_size > MAX_JSON_BYTES:
                    raise RecoveryRefusal("FILE_TOO_LARGE", f"{signer_name} exceeds limit")
                chunks: list[bytes] = []
                while True:
                    b = os.read(sfd, 65536)
                    if not b:
                        break
                    chunks.append(b)
                signer_bytes_map[signer_name] = b"".join(chunks)
            finally:
                os.close(sfd)

        op_keys = _parse_ed25519_allowed_signers(
            signer_bytes_map["operator.allowed_signers"], OPERATOR_PRINCIPAL, "operator.allowed_signers"
        )
        ev_keys = _parse_ed25519_allowed_signers(
            signer_bytes_map["evidence.allowed_signers"], EVIDENCE_PRINCIPAL, "evidence.allowed_signers"
        )
        if op_keys & ev_keys:
            raise RecoveryRefusal(
                "SIGNER_ROLE_COLLISION",
                "operator and evidence signer files share a public key",
            )

        # 2. Read raw bytes of approval, evidence, and detached signatures (O_NOFOLLOW).
        approval_bytes, ap_id = _read_regular_file_nofollow(approval_path, "approval")
        approval_sig_bytes, apsig_id = _read_regular_file_nofollow(approval_sig_path, "approval_sig")
        evidence_bytes, ev_id = _read_regular_file_nofollow(evidence_path, "evidence")
        evidence_sig_bytes, evsig_id = _read_regular_file_nofollow(evidence_sig_path, "evidence_sig")
        input_inodes = {ap_id, apsig_id, ev_id, evsig_id}

        approval_sha256 = hashlib.sha256(approval_bytes).hexdigest()
        evidence_sha256 = hashlib.sha256(evidence_bytes).hexdigest()

        # 3. Verify BOTH detached Ed25519 signatures via fixed /usr/bin/ssh-keygen BEFORE trusting fields.
        _verify_ssh_signature(
            payload_bytes=approval_bytes,
            sig_bytes=approval_sig_bytes,
            allowed_signers_bytes=signer_bytes_map["operator.allowed_signers"],
            principal=OPERATOR_PRINCIPAL,
            namespace=APPROVAL_SIG_NAMESPACE,
            label="approval",
            ssh_keygen_bin=_ssh_keygen_bin,
        )
        _verify_ssh_signature(
            payload_bytes=evidence_bytes,
            sig_bytes=evidence_sig_bytes,
            allowed_signers_bytes=signer_bytes_map["evidence.allowed_signers"],
            principal=EVIDENCE_PRINCIPAL,
            namespace=EVIDENCE_SIG_NAMESPACE,
            label="evidence",
            ssh_keygen_bin=_ssh_keygen_bin,
        )

        # 4. Strict JSON decode & schema validation.
        try:
            approval_text = approval_bytes.decode("utf-8")
            evidence_text = evidence_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RecoveryRefusal("INVALID_JSON", "input JSON contains invalid UTF-8") from exc

        approval = _strict_json_loads(approval_text, "approval")
        evidence = _strict_json_loads(evidence_text, "evidence")
        parsed = _validate_approval_schema(approval, expected_repo_id=repo_id, expected_evidence_sha=evidence_sha256)
        author_lab, reviewer_lab = _validate_evidence_schema(evidence, repo_id=repo_id, commit_sha=parsed["commit_sha"])

        # 5. Interactive operator confirmation (UX guard; cryptographic operator signature already verified).
        _validate_interactive_confirmation(run_env, tty_flag, reader, parsed)

        # 6. Acquire separate exclusive lock with timeout; NEVER chmod unexpected files.
        lock_flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            lock_fd = os.open("ledger.lock", lock_flags, dir_fd=dfd)
        except OSError as exc:
            raise RecoveryRefusal("LEDGER_NOT_PROVISIONED", "policy ledger.lock missing or unsafe") from exc
        try:
            lst = os.fstat(lock_fd)
            if not stat.S_ISREG(lst.st_mode) or lst.st_uid != required_owner_uid or lst.st_nlink != 1 or (lst.st_mode & 0o022):
                raise RecoveryRefusal("UNSAFE_PATH", "ledger.lock failed descriptor safety checks")
            _acquire_lock_timed(lock_fd, timeout_sec=_lock_timeout_sec)

            # 7. POST-WAIT, UNDER-LOCK revalidation of real UTC time, expiry, and sanitized git HEAD!
            now = clock().astimezone(dt.timezone.utc)
            if now < parsed["issued_at"]:
                raise RecoveryRefusal("APPROVAL_NOT_YET_VALID", "current time precedes issued_at")
            if now >= parsed["expires_at"]:
                raise RecoveryRefusal("APPROVAL_EXPIRED", "approval expired before lock-held commit")

            repo_head = _git_verify_repo_and_head(repo_path, git_bin=_git_bin, caller_env=run_env)
            if parsed["commit_sha"] != repo_head:
                raise RecoveryRefusal("COMMIT_HASH_MISMATCH", "approved commit_sha != current repo HEAD")

            # 8. Open provisioned ledger relative to dir_fd (NO O_CREAT — missing ledger refuses!).
            led_flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            try:
                led_fd = os.open("ledger.jsonl", led_flags, dir_fd=dfd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise RecoveryRefusal("UNSAFE_PATH", "ledger.jsonl is a symlink") from exc
                if exc.errno == errno.ENOENT:
                    raise RecoveryRefusal("LEDGER_NOT_PROVISIONED", "provisioned ledger.jsonl missing") from exc
                raise RecoveryRefusal("LEDGER_ERROR", "cannot open provisioned ledger.jsonl") from exc

            try:
                st = os.fstat(led_fd)
                if not stat.S_ISREG(st.st_mode):
                    raise RecoveryRefusal("UNSAFE_PATH", "ledger.jsonl is not a regular file")
                if st.st_uid != required_owner_uid:
                    raise RecoveryRefusal("UNSAFE_TRUST_ROOT_OWNER", "ledger.jsonl owner mismatch")
                if st.st_nlink != 1:
                    raise RecoveryRefusal("UNSAFE_PATH", "ledger.jsonl must not have multiple hard links")
                if st.st_mode & 0o022:
                    raise RecoveryRefusal("UNSAFE_PERMISSIONS", "ledger.jsonl is group/world writable")
                if (st.st_dev, st.st_ino) in input_inodes:
                    raise RecoveryRefusal("UNSAFE_PATH", "ledger.jsonl aliases an input file")

                os.lseek(led_fd, 0, os.SEEK_SET)
                chunks: list[bytes] = []
                while True:
                    try:
                        b = os.read(led_fd, 65536)
                    except OSError as exc:
                        raise RecoveryRefusal("LEDGER_ERROR", "ledger read failed") from exc
                    if not b:
                        break
                    chunks.append(b)
                raw_ledger = b"".join(chunks)

                activations, tail_hash = _validate_ledger_bytes(
                    raw_ledger, expected_ledger_id=parsed["ledger_id"], expected_mode=mode
                )

                window_start = now - dt.timedelta(seconds=ROLLING_WINDOW_SECONDS)
                recent_count = 0
                exact_match: Optional[dict] = None
                incident_conflict = False

                for act in activations:
                    rec_at = _parse_utc(act["recorded_at"], "ledger.recorded_at", error_code="CORRUPT_LEDGER")
                    if rec_at >= window_start:
                        recent_count += 1
                    if act["approval_sha256"] == approval_sha256:
                        exact_match = act
                    elif act["incident_id"] == parsed["incident_id"]:
                        # 1 incident, 1 exact commit SHA: any different approval for an
                        # already-recorded incident_id conflicts across ALL commit heads (R1 Opus / R5 Astra).
                        incident_conflict = True

                if exact_match is not None:
                    # Ensure existing record is durably synced to disk before acknowledging replay (R6).
                    _fsync_fd(led_fd, "ledger.jsonl", fsync_fn=_fsync_fn)
                    return RecoveryResult(
                        status="ALREADY_RECORDED",
                        mode=exact_match["mode"],
                        incident_id=exact_match["incident_id"],
                        repo_id=exact_match["repo_id"],
                        commit_sha=exact_match["commit_sha"],
                        scope_class=exact_match["scope_class"],
                        approval_sha256=exact_match["approval_sha256"],
                        activations_in_window=recent_count,
                        ledger_id=exact_match["ledger_id"],
                    )

                if incident_conflict:
                    raise RecoveryRefusal(
                        "REPLAY_CONFLICT",
                        "incident_id already recorded under a different approval digest (1 incident, 1 commit)",
                    )

                if recent_count >= MAX_MONTHLY_ACTIVATIONS:
                    raise RecoveryRefusal(
                        "MONTHLY_CAP_EXCEEDED",
                        f"{recent_count} activations in rolling 30-day window (cap={MAX_MONTHLY_ACTIVATIONS}); route redesign required",
                    )

                new_body = {
                    "schema_version": SCHEMA_VERSION,
                    "type": "activation",
                    "mode": mode,
                    "ledger_id": parsed["ledger_id"],
                    "recorded_at": now.isoformat(),
                    "incident_id": parsed["incident_id"],
                    "repo_id": parsed["repo_id"],
                    "commit_sha": parsed["commit_sha"],
                    "scope_class": parsed["scope_class"],
                    "approval_sha256": approval_sha256,
                    "evidence_sha256": evidence_sha256,
                    "author_lab": author_lab,
                    "reviewer_lab": reviewer_lab,
                    "grants_merge_or_publish": False,
                    "prev_hash": tail_hash,
                }
                new_entry = dict(new_body)
                new_entry["entry_hash"] = _compute_entry_hash(new_body)
                line_bytes = (json.dumps(new_entry, sort_keys=True) + "\n").encode("utf-8")

                os.lseek(led_fd, 0, os.SEEK_END)
                _write_all(led_fd, line_bytes, "ledger.jsonl", write_fn=_write_fn)
                _fsync_fd(led_fd, "ledger.jsonl", fsync_fn=_fsync_fn)

                return RecoveryResult(
                    status="RECORDED",
                    mode=mode,
                    incident_id=parsed["incident_id"],
                    repo_id=parsed["repo_id"],
                    commit_sha=parsed["commit_sha"],
                    scope_class=parsed["scope_class"],
                    approval_sha256=approval_sha256,
                    activations_in_window=recent_count + 1,
                    ledger_id=parsed["ledger_id"],
                )
            finally:
                os.close(led_fd)
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
    finally:
        os.close(dfd)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Record a cryptographically signed, evidence-verified route-only recovery authorization (D2b). "
            "Performs no merge, publish, deploy, or route mutation itself."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Explicitly provision a policy root with hash-chained genesis ledger")
    p_init.add_argument("--policy-dir", required=True, type=Path, help="Operator-owned policy directory")
    p_init.add_argument("--operator-signers", required=True, type=Path, help="SSH allowed_signers for operator key")
    p_init.add_argument("--evidence-signers", required=True, type=Path, help="SSH allowed_signers for evidence issuer key")
    p_init.add_argument("--ledger-id", default=None, help="Optional explicit ledger_id")
    p_init.add_argument(
        "--mode",
        choices=("production", "rehearsal"),
        default="production",
        help="Genesis ledger mode ('production' or 'rehearsal')",
    )

    p_rec = sub.add_parser("record", help="Verify signatures + evidence and record one recovery authorization")
    p_rec.add_argument("--repo", required=True, type=Path, help="Git repository worktree path")
    p_rec.add_argument("--repo-id", required=True, help="Canonical repository identifier (owner/repo)")
    p_rec.add_argument("--approval", required=True, type=Path, help="Signed approval JSON path")
    p_rec.add_argument("--approval-sig", required=True, type=Path, help="Detached SSHSIG for approval JSON")
    p_rec.add_argument("--evidence", required=True, type=Path, help="Signed evidence JSON path")
    p_rec.add_argument("--evidence-sig", required=True, type=Path, help="Detached SSHSIG for evidence JSON")
    p_rec.add_argument("--rehearsal", action="store_true", help="Isolated rehearsal mode (no production credit)")
    p_rec.add_argument(
        "--policy-dir",
        default=None,
        type=Path,
        help="Isolated rehearsal policy directory (forbidden in production mode)",
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            out = init_policy_dir(
                policy_dir=args.policy_dir,
                operator_signers=args.operator_signers,
                evidence_signers=args.evidence_signers,
                ledger_id=args.ledger_id,
                ledger_mode=args.mode,
            )
            print(json.dumps(out, sort_keys=True))
            return 0

        res = record_route_only_recovery(
            repo_path=args.repo,
            repo_id=args.repo_id,
            approval_path=args.approval,
            approval_sig_path=args.approval_sig,
            evidence_path=args.evidence,
            evidence_sig_path=args.evidence_sig,
            rehearsal=args.rehearsal,
            policy_dir=args.policy_dir,
        )
        print(json.dumps({"ok": True, **res.__dict__}, sort_keys=True))
        return 0
    except RecoveryRefusal as err:
        print(json.dumps({"ok": False, "code": err.code, "error": err.message}, sort_keys=True), file=sys.stderr)
        return 2
    except OSError:
        print(json.dumps({"ok": False, "code": "IO_ERROR", "error": "unexpected filesystem error"}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
