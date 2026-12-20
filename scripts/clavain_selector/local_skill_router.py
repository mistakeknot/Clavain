"""Shadow-only local skill-routing strict cross-model consensus funnel.

Evaluates a two-stage local routing funnel against a loopback inference gateway
implementing the ``/v1/systemone`` protocol:

  Stage 0 (d3-lite): full skill catalog + "none" -> ranked top-K shortlist
                     (always retaining "none").
  Stage 1 (nemotron-3.5-decision-8b): forward + reverse dual-order verification
                     over the Stage 0 shortlist with untruncated descriptions.

Strict consensus requires Stage 0 and both Stage 1 orders to pick the exact
same candidate with finite confidence >= ``min_confidence`` (default 0.80).
Any disagreement, low confidence, secret/sensitive-path hit, non-loopback URL,
timeout, or backend/schema error fails closed to native/frontier routing.

Live ``enforce`` mode is intentionally locked out in this module until a 7-day
shadow soak passes: ``applied`` is always ``"native"``.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import statistics
import sys
import threading
import time
from typing import Any, Mapping, Sequence
import urllib.parse
import uuid

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    yaml = None  # type: ignore[assignment]

from clavain_selector import egress, flags, records
from clavain_selector.accounting import digest, stamp
from clavain_selector.contract import Point
from clavain_selector.jev_client import MAX_RESPONSE_BYTES, _PROBABILITY_SUM_TOLERANCE

SCHEMA = "clavain-local-skill-consensus-v1"
DEFAULT_GATEWAY_URL = "http://127.0.0.1:18620/v1/systemone"
DEFAULT_STAGE0_MODEL = "d3-lite"
DEFAULT_STAGE1_MODEL = "nemotron-3.5-decision-8b"
DEFAULT_STAGE0_TOP_K = 8
DEFAULT_MIN_CONFIDENCE = 0.80
DEFAULT_DEADLINE_MS = 2000
MIN_DEADLINE_MS = 50
MAX_DEADLINE_MS = 5000
DEFAULT_TRUNCATE_CHARS = 220
MAX_STDIN_BYTES = 512 * 1024

PAUSE_ENV_VAR = "CLAVAIN_LOCAL_ROUTER_PAUSE"
TOKEN_FILE_ENV_VAR = "CLAVAIN_LOCAL_ROUTER_TOKEN_FILE"

NONE_CANDIDATE_ID = "none"
NONE_CANDIDATE_DESCRIPTION = "No specialized skill applies; handle directly"
RETIRED_SHADOWED_COMMANDS = frozenset({"tdd", "verify"})

ROUTING_INSTRUCTIONS = (
    "Select the single skill to load for this user request based strictly on the skill "
    "descriptions, or choose 'none' if no listed skill directly applies or the request "
    "is a plain question or trivial task."
)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_TIE_EPSILON = 1e-9
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_SKILL_ID_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_WORKER_TAG_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,64}$")
_FORBIDDEN_TELEMETRY_KEYS = frozenset({"task", "context", "payload", "prompt", "raw", "key", "authorization"})
_MAX_TOKEN_FILE_BYTES = 4096

# Explicit high-signal secret & sensitive-path rules layered on top of
# clavain_selector.egress.scan_text().
_LOCAL_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("local.pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")),
    ("local.github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}|\bgithub_pat_[A-Za-z0-9_]{10,}")),
    ("local.api_key_prefix", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{8,}|\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{16,}")),
    ("local.aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    (
        "local.bearer_token",
        re.compile(
            r"(?i)\bbearer\s+(?=[A-Za-z0-9._~+/=-]*[0-9._~+/=-])[A-Za-z0-9._~+/=-]{12,}"
            r"|\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"
        ),
    ),
    (
        "local.sensitive_path",
        re.compile(
            r"(?i)(?<![A-Za-z0-9_.-])"
            r"(?:\.bb-machines|\.env(?:\.[A-Za-z0-9_-]+)*|credentials\.json|id_rsa|id_ed25519)"
            r"(?![A-Za-z0-9_-])"
        ),
    ),
    (
        "local.sensitive_dir",
        re.compile(r"(?i)(?<![A-Za-z0-9_.-])(?:\.ssh|\.aws|\.gnupg)(?![A-Za-z0-9_-])"),
    ),
)

_SENSITIVE_FILENAMES = frozenset({
    ".bb-machines",
    ".env",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
    "id_rsa.pub",
    "id_ed25519.pub",
})
_SENSITIVE_FILE_SUFFIXES = (".env", ".pem", ".key")
_SENSITIVE_DIR_PARTS = frozenset({".ssh", ".aws", ".gnupg"})


# ---------------------------------------------------------------------------
# Basic numeric & deadline helpers
# ---------------------------------------------------------------------------


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError, TypeError):
        return False


def clamp_deadline_ms(value: Any) -> int:
    """Clamp deadline budget in milliseconds to [MIN_DEADLINE_MS, MAX_DEADLINE_MS]."""
    if not _is_finite_number(value):
        return DEFAULT_DEADLINE_MS
    return max(MIN_DEADLINE_MS, min(MAX_DEADLINE_MS, int(value)))


@dataclass(frozen=True)
class Deadline:
    """Shared monotonic wall-clock budget spanning all local inference calls."""

    started_ns: int
    budget_ms: int

    @classmethod
    def start(cls, budget_ms: int = DEFAULT_DEADLINE_MS) -> "Deadline":
        return cls(started_ns=time.monotonic_ns(), budget_ms=clamp_deadline_ms(budget_ms))

    def remaining_ms(self) -> int:
        elapsed_ms = (time.monotonic_ns() - self.started_ns) // 1_000_000
        return max(0, self.budget_ms - elapsed_ms)

    def remaining_s(self) -> float:
        rem_ns = self.budget_ms * 1_000_000 - (time.monotonic_ns() - self.started_ns)
        return max(0.0, rem_ns / 1_000_000_000.0)


# ---------------------------------------------------------------------------
# Guard 1: Loopback-only transport guard
# ---------------------------------------------------------------------------


def validate_gateway_url(gateway_url: Any) -> tuple[str, int, str] | None:
    """Validate that ``gateway_url`` is a strict loopback ``http://`` URL.

    Returns ``(host, port, path)`` on success, or ``None`` for any non-HTTP
    scheme, remote host, userinfo, malformed/out-of-range port, control
    characters, or query/fragment components.
    """
    if not isinstance(gateway_url, str) or not gateway_url:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 for ch in gateway_url):
        return None
    try:
        parsed = urllib.parse.urlparse(gateway_url)
    except ValueError:
        return None
    if parsed.scheme != "http":
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    hostname = (parsed.hostname or "").lower()
    if hostname not in _LOOPBACK_HOSTS:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        netloc = parsed.netloc
        if netloc.startswith("["):
            if "]:" in netloc:
                return None
        elif ":" in netloc:
            return None
        port = 80
    if not (1 <= port <= 65535):
        return None
    if parsed.params or parsed.query or parsed.fragment:
        return None
    path = parsed.path or "/"
    if not path.startswith("/"):
        return None
    return hostname, port, path


# ---------------------------------------------------------------------------
# Guard 2: Global kill switch, shadow-only enforce lock, and pause gate
# ---------------------------------------------------------------------------


def check_policy_gates(
    policy: Mapping[str, Any] | None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return a fail-closed stop reason if routing must not run, else ``None``.

    Enforces:
      - ``CLAVAIN_SELECTOR=off`` (case-insensitive) -> ``kill_switch_off``
      - ``mode: off`` (or YAML 1.1 ``False``) -> ``off``
      - ``mode: enforce`` -> ``enforce_disabled`` (locked out during shadow soak)
      - unknown mode -> ``invalid_mode``
      - ``paused: true`` / ``gaming_pause: true`` / pause env -> ``paused``
    """
    active_env = os.environ if env is None else env
    if str(active_env.get(flags.GLOBAL_KILL_SWITCH, "")).strip().lower() == "off":
        return "kill_switch_off"

    if policy is None:
        return "off"
    if not isinstance(policy, Mapping):
        return "invalid_mode"

    if "mode" not in policy:
        return "off"
    raw_mode = policy.get("mode")
    if raw_mode is False or raw_mode == "off":
        return "off"
    if raw_mode == "enforce":
        return "enforce_disabled"
    if raw_mode != "shadow":
        return "invalid_mode"

    for pause_key in ("paused", "gaming_pause"):
        if pause_key in policy:
            pause_val = policy.get(pause_key)
            if pause_val is not False and pause_val is not None:
                return "paused"

    pause_vars = [PAUSE_ENV_VAR]
    custom_pause_env = policy.get("pause_env")
    if isinstance(custom_pause_env, str) and custom_pause_env.strip():
        pause_vars.append(custom_pause_env.strip())
    for env_key in pause_vars:
        if str(active_env.get(env_key, "")).strip().lower() in _TRUTHY_ENV_VALUES:
            return "paused"

    return None


# ---------------------------------------------------------------------------
# Guard 3: Secret & sensitive-path fail-closed gate
# ---------------------------------------------------------------------------


def _scan_sensitive_file_path(raw_path: str | Path) -> list[str]:
    text = str(raw_path)
    hits: list[str] = []
    if not text:
        return hits

    name = Path(text).name.lower()
    if (
        name in _SENSITIVE_FILENAMES
        or name.startswith(".env.")
        or name.endswith(_SENSITIVE_FILE_SUFFIXES)
    ):
        hits.append("local.sensitive_path")

    parts = [part.lower() for part in Path(text).parts]
    if any(part in _SENSITIVE_DIR_PARTS for part in parts):
        hits.append("local.sensitive_dir")
    if ".config" in parts:
        cfg_idx = parts.index(".config")
        tail = parts[cfg_idx + 1 :]
        if (tail and tail[0] == "jev") or any(part.startswith("secrets") for part in tail):
            hits.append("local.sensitive_path")

    return hits


def _text_scan_variants(text: str) -> list[str]:
    variants = [text]
    current = text
    for _ in range(2):
        unquoted = urllib.parse.unquote(current)
        if unquoted == current:
            break
        variants.append(unquoted)
        current = unquoted
    return variants


def detect_secrets(
    texts: Sequence[str],
    file_paths: Sequence[str | Path] | str | Path = (),
    *,
    key_literal: str | None = None,
) -> tuple[str, ...]:
    """Scan texts and optional file paths for credentials or sensitive paths.

    Returns unique rule IDs only (never the matched substring or raw path).
    """
    hits: list[str] = []

    def _add(rule_id: str) -> None:
        if rule_id and rule_id not in hits:
            hits.append(rule_id)

    norm_paths: Sequence[str | Path] = (file_paths,) if isinstance(file_paths, (str, Path)) else file_paths

    all_texts: list[str] = [t for t in texts if isinstance(t, str) and t]
    for path in norm_paths:
        if path is None:
            continue
        p_str = str(path)
        if p_str:
            all_texts.append(p_str)
            for variant in _text_scan_variants(p_str):
                for rule_id in _scan_sensitive_file_path(variant):
                    _add(rule_id)

    for text in all_texts:
        for variant in _text_scan_variants(text):
            for rule_id in egress.scan_text(variant, Point.LIBRARY, high_entropy=True):
                _add(rule_id)
            for rule_id, pattern in _LOCAL_SECRET_RULES:
                if pattern.search(variant):
                    _add(rule_id)
            if key_literal and key_literal in variant:
                _add("cred.loaded_key")

    return tuple(hits)


# ---------------------------------------------------------------------------
# Guard 4: Untruncated catalog loading
# ---------------------------------------------------------------------------


def _extract_frontmatter_description(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if text.startswith("---") and yaml is not None:
        parts = text.split("---", 2)
        if len(parts) >= 3:
            try:
                frontmatter = yaml.safe_load(parts[1])
                if isinstance(frontmatter, dict) and isinstance(frontmatter.get("description"), str):
                    return " ".join(frontmatter["description"].split())
            except Exception:
                pass
    match = re.search(r"^description:\s*(.+)$", text, re.MULTILINE)
    if not match:
        return ""
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value.strip()


def _apply_truncation(description: str, truncate_chars: int | None) -> str:
    if truncate_chars is None:
        return description
    return description[:truncate_chars]


def load_catalog(
    plugin_root: str | Path,
    external_descriptions: Mapping[str, str] | None = None,
    truncate_chars: int | None = None,
) -> dict[str, str]:
    """Load skill and command descriptions from ``plugin_root`` without truncation by default.

    Reads ``skills/*/SKILL.md`` and ``commands/*.md`` (omitting retired shadowed
    commands ``tdd`` and ``verify``) and optionally merges ``external_descriptions``.
    Descriptions are preserved intact unless ``truncate_chars`` is an explicit
    positive integer.
    """
    if truncate_chars is not None and (isinstance(truncate_chars, bool) or not isinstance(truncate_chars, int) or truncate_chars <= 0):
        raise ValueError("truncate_chars must be None or a positive integer")

    root = Path(plugin_root)
    catalog: dict[str, str] = {}

    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            name = skill_md.parent.name
            catalog[name] = _apply_truncation(_extract_frontmatter_description(skill_md), truncate_chars)

    commands_dir = root / "commands"
    if commands_dir.is_dir():
        for cmd_md in sorted(commands_dir.glob("*.md")):
            name = cmd_md.stem
            if name in RETIRED_SHADOWED_COMMANDS:
                continue
            catalog.setdefault(name, _apply_truncation(_extract_frontmatter_description(cmd_md), truncate_chars))

    if external_descriptions:
        for name, desc in sorted(external_descriptions.items()):
            if isinstance(name, str) and name.strip() and isinstance(desc, str):
                catalog[name.strip()] = _apply_truncation(desc, truncate_chars)

    return catalog


def normalize_candidates(
    candidates: Mapping[str, str] | Sequence[Mapping[str, Any]] | Sequence[tuple[str, str]],
    *,
    truncate_chars: int | None = None,
) -> list[tuple[str, str]]:
    """Normalize candidate inputs into an ordered ``[(id, description), ...]`` list.

    Ensures at least one non-``"none"`` candidate is present and always appends
    the ``"none"`` candidate if not already provided.
    """
    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()

    if isinstance(candidates, Mapping):
        raw_items: list[tuple[Any, Any]] = list(candidates.items())
    elif isinstance(candidates, Sequence) and not isinstance(candidates, (str, bytes, bytearray)):
        raw_items = []
        for entry in candidates:
            if isinstance(entry, Mapping):
                raw_items.append((entry.get("id"), entry.get("description", "")))
            elif isinstance(entry, (tuple, list)) and len(entry) == 2:
                raw_items.append((entry[0], entry[1]))
            else:
                raise ValueError("invalid candidate entry")
    else:
        raise ValueError("candidates must be a mapping or sequence")

    for cid, desc in raw_items:
        if not isinstance(cid, str) or not cid.strip() or not isinstance(desc, str):
            raise ValueError("candidate id and description must be strings")
        clean_id = cid.strip()
        if not _SKILL_ID_RE.fullmatch(clean_id):
            raise ValueError("candidate id must match identifier pattern")
        if clean_id in seen:
            continue
        seen.add(clean_id)
        ordered.append((clean_id, _apply_truncation(desc, truncate_chars)))

    non_none = [cid for cid, _ in ordered if cid != NONE_CANDIDATE_ID]
    if not non_none:
        return []

    if NONE_CANDIDATE_ID not in seen:
        ordered.append((NONE_CANDIDATE_ID, _apply_truncation(NONE_CANDIDATE_DESCRIPTION, truncate_chars)))

    return ordered


# ---------------------------------------------------------------------------
# Guard 5: Two-stage /v1/systemone strict cross-model consensus engine
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SystemOneCallResult:
    ok: bool
    reason: str
    choice: str | None = None
    confidence: float | None = None
    probabilities: dict[str, float] | None = None
    latency_ms: float = 0.0
    worker: str | None = None
    http_status: int | None = None


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _sanitize_worker_header(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if cleaned and _WORKER_TAG_RE.fullmatch(cleaned):
        return cleaned
    return None


def validate_systemone_response(
    *,
    raw_bytes: bytes,
    expected_model: str,
    expected_ids: set[str],
    require_probabilities: bool = False,
) -> tuple[bool, str, str | None, float | None, dict[str, float] | None]:
    """Strictly validate one ``/v1/systemone`` HTTP 200 JSON payload."""
    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        return False, "response_oversize", None, None, None

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_json_constant)
    except (ValueError, UnicodeDecodeError, OverflowError, RecursionError):
        return False, "invalid_json", None, None, None

    if not isinstance(parsed, dict):
        return False, "invalid_response", None, None, None

    if parsed.get("model") != expected_model:
        return False, "model_mismatch", None, None, None

    answers = parsed.get("answers")
    if not isinstance(answers, dict):
        return False, "invalid_response", None, None, None

    route = answers.get("route")
    if not isinstance(route, dict):
        return False, "invalid_response", None, None, None
    if "type" in route and route.get("type") != "choice":
        return False, "invalid_response", None, None, None

    choice = route.get("choice")
    confidence = route.get("confidence")
    if not isinstance(choice, str) or choice not in expected_ids:
        return False, "invalid_response", None, None, None
    if not _is_finite_number(confidence):
        return False, "invalid_response", None, None, None
    conf_val = float(confidence)
    if not (0.0 <= conf_val <= 1.0):
        return False, "invalid_response", None, None, None

    probabilities_raw = route.get("probabilities")
    prob_floats: dict[str, float] | None = None
    if probabilities_raw is None:
        if require_probabilities:
            return False, "invalid_response", None, None, None
    else:
        if not isinstance(probabilities_raw, dict):
            return False, "invalid_response", None, None, None
        if set(probabilities_raw.keys()) != expected_ids:
            return False, "invalid_response", None, None, None
        prob_floats = {}
        total = 0.0
        for cid, prob in probabilities_raw.items():
            if not _is_finite_number(prob):
                return False, "invalid_response", None, None, None
            p_val = float(prob)
            if not (0.0 <= p_val <= 1.0):
                return False, "invalid_response", None, None, None
            prob_floats[cid] = p_val
            total += p_val
        if abs(total - 1.0) > _PROBABILITY_SUM_TOLERANCE:
            return False, "invalid_response", None, None, None
        max_prob = max(prob_floats.values())
        if prob_floats[choice] < max_prob - _TIE_EPSILON:
            return False, "invalid_response", None, None, None

    return True, "ok", choice, conf_val, prob_floats


def _build_systemone_payload(
    *,
    model: str,
    prompt: str,
    ordered_candidates: Sequence[tuple[str, str]],
) -> bytes:
    """Serialize ``/v1/systemone`` request preserving exact candidate order."""
    criteria = {cid: desc for cid, desc in ordered_candidates}
    payload = {
        "model": model,
        "state": f"User request: {prompt}",
        "questions": {
            "route": {
                "type": "choice",
                "instructions": ROUTING_INSTRUCTIONS,
                "criteria": criteria,
            }
        },
    }
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=False,
    ).encode("utf-8")


def _call_systemone(
    *,
    host: str,
    port: int,
    path: str,
    model: str,
    prompt: str,
    ordered_candidates: Sequence[tuple[str, str]],
    deadline: Deadline,
    auth_token: str | None = None,
    require_probabilities: bool = False,
) -> SystemOneCallResult:
    """Execute one deadline-bounded direct HTTP call to ``/v1/systemone``.

    Uses ``http.client.HTTPConnection`` directly (never honoring HTTP_PROXY or
    HTTPS_PROXY) inside a daemon thread joined for the remaining deadline so a
    slow or trickling server can never overrun the shared budget.
    """
    rem_s = deadline.remaining_s()
    if deadline.remaining_ms() <= 0 or rem_s <= 0.0:
        return SystemOneCallResult(ok=False, reason="deadline_exceeded", latency_ms=0.0)

    body = _build_systemone_payload(model=model, prompt=prompt, ordered_candidates=ordered_candidates)
    headers = {"Content-Type": "application/json"}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    connect_host = "127.0.0.1" if host == "localhost" else host
    box: dict[str, Any] = {}
    sock_holder: list[socket.socket] = []
    started = time.perf_counter()

    def _worker() -> None:
        conn: http.client.HTTPConnection | None = None
        try:
            conn = http.client.HTTPConnection(connect_host, port, timeout=max(0.001, rem_s))
            conn.connect()
            if conn.sock is not None:
                sock_holder.append(conn.sock)
            conn.request("POST", path, body=body, headers=headers)
            if conn.sock is not None and (not sock_holder or sock_holder[-1] is not conn.sock):
                sock_holder.append(conn.sock)
            resp = conn.getresponse()
            box["status"] = resp.status
            box["worker"] = resp.getheader("X-Inference-Worker")
            box["data"] = resp.read(MAX_RESPONSE_BYTES + 1)
        except BaseException as exc:  # noqa: BLE001
            box["exception"] = exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    thread.join(timeout=rem_s)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)

    if thread.is_alive():
        if sock_holder:
            try:
                sock_holder[-1].shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        return SystemOneCallResult(ok=False, reason="deadline_exceeded", latency_ms=elapsed_ms)

    if "exception" in box:
        exc = box["exception"]
        if isinstance(exc, TimeoutError):
            return SystemOneCallResult(ok=False, reason="deadline_exceeded", latency_ms=elapsed_ms)
        return SystemOneCallResult(ok=False, reason="backend_unreachable", latency_ms=elapsed_ms)

    status = box.get("status")
    worker = _sanitize_worker_header(box.get("worker"))
    if status == 503:
        return SystemOneCallResult(ok=False, reason="backend_503", latency_ms=elapsed_ms, worker=worker, http_status=status)
    if status in (401, 403):
        return SystemOneCallResult(ok=False, reason="auth_error", latency_ms=elapsed_ms, worker=worker, http_status=status)
    if status != 200:
        return SystemOneCallResult(ok=False, reason=f"http_{status}", latency_ms=elapsed_ms, worker=worker, http_status=status)

    expected_ids = {cid for cid, _ in ordered_candidates}
    ok, reason, choice, conf, probs = validate_systemone_response(
        raw_bytes=box.get("data", b""),
        expected_model=model,
        expected_ids=expected_ids,
        require_probabilities=require_probabilities,
    )
    if not ok:
        return SystemOneCallResult(ok=False, reason=reason, latency_ms=elapsed_ms, worker=worker, http_status=status)

    return SystemOneCallResult(
        ok=True,
        reason="ok",
        choice=choice,
        confidence=conf,
        probabilities=probs,
        latency_ms=elapsed_ms,
        worker=worker,
        http_status=status,
    )


def build_stage0_shortlist(
    candidates: Sequence[tuple[str, str]],
    probabilities: Mapping[str, float] | None,
    d3_pick: str,
    top_k: int,
) -> list[tuple[str, str]]:
    """Rank candidates by Stage 0 probability descending and keep top-K including ``"none"``."""
    desc_map = dict(candidates)
    k = min(max(2, top_k), len(candidates)) if len(candidates) >= 2 else len(candidates)

    if probabilities is not None:
        indexed = list(enumerate(candidates))
        indexed.sort(key=lambda item: (-float(probabilities.get(item[1][0], 0.0)), item[0]))
        ranked = [pair for _, pair in indexed]
    else:
        ranked = [(d3_pick, desc_map[d3_pick])] + [pair for pair in candidates if pair[0] != d3_pick]

    shortlist = list(ranked[:k])

    if not any(cid == d3_pick for cid, _ in shortlist) and d3_pick in desc_map:
        shortlist[-1] = (d3_pick, desc_map[d3_pick])

    if not any(cid == NONE_CANDIDATE_ID for cid, _ in shortlist) and NONE_CANDIDATE_ID in desc_map:
        replace_idx = len(shortlist) - 1
        while replace_idx > 0 and shortlist[replace_idx][0] == d3_pick:
            replace_idx -= 1
        shortlist[replace_idx] = (NONE_CANDIDATE_ID, desc_map[NONE_CANDIDATE_ID])

    return shortlist


def evaluate_consensus(
    *,
    d3_pick: str | None,
    d3_conf: float | None,
    nem_fwd_pick: str | None,
    nem_fwd_conf: float | None,
    nem_rev_pick: str | None,
    nem_rev_conf: float | None,
    min_confidence: float,
    dual_order: bool = True,
) -> tuple[bool, str | None, bool, str]:
    """Compute strict cross-model consensus verdict.

    Returns ``(consensus_agreed, consensus_choice, escalated, reason)``.
    """
    if not _is_finite_number(min_confidence) or not (0.0 <= float(min_confidence) <= 1.0):
        return False, None, True, "invalid_config"
    threshold = float(min_confidence)

    if not isinstance(d3_pick, str) or not isinstance(nem_fwd_pick, str):
        return False, None, True, "invalid_response"
    if not (_is_finite_number(d3_conf) and _is_finite_number(nem_fwd_conf)):
        return False, None, True, "invalid_response"

    if dual_order:
        if not isinstance(nem_rev_pick, str) or not _is_finite_number(nem_rev_conf):
            return False, None, True, "invalid_response"
        picks_agreed = d3_pick == nem_fwd_pick == nem_rev_pick
        conf_ok = (
            float(d3_conf) >= threshold
            and float(nem_fwd_conf) >= threshold
            and float(nem_rev_conf) >= threshold
        )
    else:
        picks_agreed = d3_pick == nem_fwd_pick
        conf_ok = float(d3_conf) >= threshold and float(nem_fwd_conf) >= threshold

    consensus_agreed = bool(picks_agreed and conf_ok)
    if consensus_agreed:
        return True, d3_pick, False, "shadow_consensus"
    if not picks_agreed:
        return False, None, True, "consensus_disagreement"
    return False, None, True, "low_confidence"


# ---------------------------------------------------------------------------
# Policy loading, token loading, and durable zero-prose shadow telemetry
# ---------------------------------------------------------------------------


def _default_plugin_root() -> Path:
    return Path(__file__).resolve().parents[2]


def load_policy(config_path: str | Path | None = None, *, plugin_root: str | Path | None = None) -> dict[str, Any] | None:
    """Load the ``local_skill_router`` policy mapping from ``config/routing.yaml``."""
    if yaml is None:
        return None
    root = Path(plugin_root) if plugin_root is not None else _default_plugin_root()
    path = Path(config_path) if config_path is not None else root / "config" / "routing.yaml"
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(loaded, dict):
        return None
    section = loaded.get("local_skill_router")
    return section if isinstance(section, dict) else None


def _load_optional_token(policy: Mapping[str, Any], env: Mapping[str, str]) -> tuple[str | None, bool]:
    """Load an optional loopback bearer token if explicitly configured.

    Refuses symlinks (``O_NOFOLLOW``), non-regular files (e.g., FIFOs or
    directories), oversized files, invalid UTF-8, and tokens containing
    embedded control characters (including CR/LF).

    Returns ``(token, ok)``. When no token file is configured, returns
    ``(None, True)``. When configured but invalid or unreadable, returns
    ``(None, False)``.
    """
    token_path_raw = env.get(TOKEN_FILE_ENV_VAR) or policy.get("token_file")
    if not token_path_raw:
        return None, True
    if not isinstance(token_path_raw, str):
        return None, False
    fd: int | None = None
    try:
        expanded = Path(token_path_raw).expanduser()
        open_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(expanded), open_flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_size > _MAX_TOKEN_FILE_BYTES:
            return None, False
        raw = os.read(fd, _MAX_TOKEN_FILE_BYTES + 1)
        if len(raw) > _MAX_TOKEN_FILE_BYTES:
            return None, False
        decoded = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return None, False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    token = decoded.rstrip("\r\n")
    if not token or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
        return None, False
    return token, True


def _sanitize_native_choice(value: Any, *, key_literal: str | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or not _SKILL_ID_RE.fullmatch(cleaned):
        return None
    if detect_secrets([cleaned], key_literal=key_literal):
        return None
    return cleaned


def _no_forbidden_keys(obj: Any) -> bool:
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if k in _FORBIDDEN_TELEMETRY_KEYS or not _no_forbidden_keys(v):
                return False
        return True
    if isinstance(obj, (list, tuple)):
        return all(_no_forbidden_keys(item) for item in obj)
    return True


def _persist_shadow_record(record: Mapping[str, Any], project_root: str | Path | None) -> None:
    if project_root is None:
        return
    if not _no_forbidden_keys(record):
        return
    try:
        root = Path(project_root).resolve()
        records.append_record(
            record,
            record_dir=root / ".clavain" / "decisions",
            project_root=root,
            max_bytes=records.PROJECT_LOG_MAX_BYTES,
            nonblocking=True,
        )
    except Exception:
        # Fail silently on lock contention, unwritable, full, or unsafe paths; never block caller.
        pass


def _build_record(
    *,
    prompt_sha256: str,
    catalog_sha256: str | None,
    catalog_size: int,
    stage0_model: str,
    stage1_model: str,
    stage0_top_k_ids: list[str],
    d3_pick: str | None,
    d3_conf: float | None,
    nem_fwd_pick: str | None,
    nem_fwd_conf: float | None,
    nem_rev_pick: str | None,
    nem_rev_conf: float | None,
    min_confidence: float,
    consensus_agreed: bool,
    picks_agreed: bool = False,
    consensus_choice: str | None,
    escalated: bool,
    reason: str,
    native_choice: str | None,
    latency_ms: dict[str, float | None],
    workers: list[str],
) -> dict[str, Any]:
    agreement_with_native: bool | None = None
    if native_choice is not None and consensus_choice is not None:
        agreement_with_native = consensus_choice == native_choice

    return {
        "schema": SCHEMA,
        "decision_id": f"lsr_{uuid.uuid4().hex}",
        "created_at": stamp(),
        "mode": "shadow",
        "applied": "native",
        "prompt_sha256": prompt_sha256,
        "catalog_sha256": catalog_sha256,
        "catalog_size": catalog_size,
        "stage0_model": stage0_model,
        "stage1_model": stage1_model,
        "stage0_top_k_ids": stage0_top_k_ids,
        "d3_pick": d3_pick,
        "d3_conf": round(float(d3_conf), 6) if _is_finite_number(d3_conf) else None,
        "nem_fwd_pick": nem_fwd_pick,
        "nem_fwd_conf": round(float(nem_fwd_conf), 6) if _is_finite_number(nem_fwd_conf) else None,
        "nem_rev_pick": nem_rev_pick,
        "nem_rev_conf": round(float(nem_rev_conf), 6) if _is_finite_number(nem_rev_conf) else None,
        "min_confidence": round(float(min_confidence), 6) if _is_finite_number(min_confidence) else DEFAULT_MIN_CONFIDENCE,
        "picks_agreed": bool(picks_agreed),
        "consensus_agreed": bool(consensus_agreed),
        "consensus_choice": consensus_choice,
        "escalated": bool(escalated),
        "reason": reason,
        "native_choice": native_choice,
        "agreement_with_native": agreement_with_native,
        "latency_ms": latency_ms,
        "workers": workers,
    }


def route_skill(
    prompt: str,
    policy: Mapping[str, Any] | None = None,
    *,
    candidates: Mapping[str, str] | Sequence[Mapping[str, Any]] | Sequence[tuple[str, str]] | None = None,
    plugin_root: str | Path | None = None,
    project_root: str | Path | None = None,
    native_choice: str | None = None,
    context: str | None = None,
    file_paths: Sequence[str | Path] = (),
    external_descriptions: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run one shadow-only local skill-routing consensus observation.

    Never raises and never overrides live routing (``applied`` is always
    ``"native"``). Writes a zero-prose telemetry record under
    ``<project_root>/.clavain/decisions/`` when ``project_root`` is provided
    and the policy is active in ``shadow`` mode.
    """
    started_total = time.perf_counter()
    prompt_hash = digest(prompt.encode("utf-8")) if isinstance(prompt, str) else digest(b"")

    def _fail_record(
        reason: str,
        *,
        persist: bool,
        stage0_model: str = DEFAULT_STAGE0_MODEL,
        stage1_model: str = DEFAULT_STAGE1_MODEL,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        catalog_sha256: str | None = None,
        catalog_size: int = 0,
        stage0_top_k_ids: list[str] | None = None,
        d3_pick: str | None = None,
        d3_conf: float | None = None,
        nem_fwd_pick: str | None = None,
        nem_fwd_conf: float | None = None,
        nem_rev_pick: str | None = None,
        nem_rev_conf: float | None = None,
        stage0_ms: float | None = None,
        stage1_fwd_ms: float | None = None,
        stage1_rev_ms: float | None = None,
        workers: list[str] | None = None,
        safe_native: str | None = None,
    ) -> dict[str, Any]:
        total_ms = round((time.perf_counter() - started_total) * 1000.0, 3)
        rec = _build_record(
            prompt_sha256=prompt_hash,
            catalog_sha256=catalog_sha256,
            catalog_size=catalog_size,
            stage0_model=stage0_model,
            stage1_model=stage1_model,
            stage0_top_k_ids=list(stage0_top_k_ids or ()),
            d3_pick=d3_pick,
            d3_conf=d3_conf,
            nem_fwd_pick=nem_fwd_pick,
            nem_fwd_conf=nem_fwd_conf,
            nem_rev_pick=nem_rev_pick,
            nem_rev_conf=nem_rev_conf,
            min_confidence=min_confidence,
            consensus_agreed=False,
            consensus_choice=None,
            escalated=True,
            reason=reason,
            native_choice=safe_native,
            latency_ms={
                "total": total_ms,
                "stage0": stage0_ms,
                "stage1_fwd": stage1_fwd_ms,
                "stage1_rev": stage1_rev_ms,
            },
            workers=list(workers or ()),
        )
        if persist:
            _persist_shadow_record(rec, project_root)
        return rec

    try:
        active_env = os.environ if env is None else env
        active_policy = policy if policy is not None else load_policy(config_path, plugin_root=plugin_root)

        gate_reason = check_policy_gates(active_policy, active_env)
        if gate_reason is not None:
            return _fail_record(gate_reason, persist=False)

        assert isinstance(active_policy, Mapping)
        stage0_model = active_policy.get("stage0_model", DEFAULT_STAGE0_MODEL)
        stage1_model = active_policy.get("stage1_model", DEFAULT_STAGE1_MODEL)
        stage0_top_k = active_policy.get("stage0_top_k", DEFAULT_STAGE0_TOP_K)
        min_confidence = active_policy.get("min_confidence", DEFAULT_MIN_CONFIDENCE)
        dual_order = active_policy.get("dual_order", True)
        deadline_ms = active_policy.get("deadline_ms", DEFAULT_DEADLINE_MS)
        truncate_descriptions = active_policy.get("truncate_descriptions", False)
        gateway_url = active_policy.get("gateway_url", DEFAULT_GATEWAY_URL)

        if (
            not isinstance(stage0_model, str) or not stage0_model.strip()
            or not isinstance(stage1_model, str) or not stage1_model.strip()
            or isinstance(stage0_top_k, bool) or not isinstance(stage0_top_k, int) or stage0_top_k < 1
            or not _is_finite_number(min_confidence) or not (0.0 <= float(min_confidence) <= 1.0)
            or not isinstance(dual_order, bool)
            or not isinstance(truncate_descriptions, bool)
            or isinstance(deadline_ms, bool) or not isinstance(deadline_ms, int) or deadline_ms <= 0
        ):
            return _fail_record("invalid_config", persist=True)

        min_conf_val = float(min_confidence)
        stage0_model = stage0_model.strip()
        stage1_model = stage1_model.strip()

        if not isinstance(prompt, str) or not prompt.strip():
            return _fail_record(
                "invalid_input",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
            )

        endpoint = validate_gateway_url(gateway_url)
        if endpoint is None:
            return _fail_record(
                "non_loopback_gateway",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
            )
        host, port, path = endpoint

        auth_token, token_ok = _load_optional_token(active_policy, active_env)
        if not token_ok:
            return _fail_record(
                "credential_unavailable",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
            )

        safe_native = _sanitize_native_choice(native_choice, key_literal=auth_token)

        texts_to_scan: list[str] = [prompt]
        if isinstance(context, str) and context:
            texts_to_scan.append(context)
        if isinstance(native_choice, str) and native_choice:
            texts_to_scan.append(native_choice)

        if detect_secrets(texts_to_scan, file_paths, key_literal=auth_token):
            return _fail_record(
                "skipped:secret",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
                safe_native=safe_native,
            )

        truncate_chars: int | None = None
        if truncate_descriptions:
            raw_cap = active_policy.get("truncate_chars", DEFAULT_TRUNCATE_CHARS)
            if isinstance(raw_cap, bool) or not isinstance(raw_cap, int) or raw_cap <= 0:
                return _fail_record(
                    "invalid_config",
                    persist=True,
                    stage0_model=stage0_model,
                    stage1_model=stage1_model,
                    min_confidence=min_conf_val,
                    safe_native=safe_native,
                )
            truncate_chars = raw_cap

        if candidates is None:
            root_for_catalog = Path(plugin_root) if plugin_root is not None else _default_plugin_root()
            raw_candidates: Any = load_catalog(
                root_for_catalog,
                external_descriptions=external_descriptions,
                truncate_chars=truncate_chars,
            )
        else:
            raw_candidates = candidates

        try:
            full_candidates = normalize_candidates(raw_candidates, truncate_chars=truncate_chars)
        except ValueError:
            return _fail_record(
                "invalid_input",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
                safe_native=safe_native,
            )

        if not full_candidates:
            return _fail_record(
                "empty_catalog",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
                safe_native=safe_native,
            )

        # Always scan the final normalized candidate list (regardless of whether
        # it came from load_catalog, external_descriptions, or caller-injected
        # candidates) before any network call.
        cand_texts = [text for pair in full_candidates for text in pair]
        if detect_secrets(cand_texts, key_literal=auth_token):
            return _fail_record(
                "skipped:secret",
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
                safe_native=safe_native,
            )

        catalog_canonical = json.dumps(
            full_candidates, ensure_ascii=True, separators=(",", ":")
        ).encode("utf-8")
        catalog_sha256 = digest(catalog_canonical)
        catalog_size = len(full_candidates)

        deadline = Deadline.start(int(deadline_ms))
        workers: list[str] = []

        def _record_worker(worker_tag: str | None) -> None:
            if worker_tag and worker_tag not in workers:
                workers.append(worker_tag)

        # Stage 0: Full-catalog shortlist via stage0_model (d3-lite).
        need_stage0_probs = len(full_candidates) > stage0_top_k
        s0 = _call_systemone(
            host=host,
            port=port,
            path=path,
            model=stage0_model,
            prompt=prompt,
            ordered_candidates=full_candidates,
            deadline=deadline,
            auth_token=auth_token,
            require_probabilities=need_stage0_probs,
        )
        _record_worker(s0.worker)
        if not s0.ok or s0.choice is None or s0.confidence is None:
            return _fail_record(
                s0.reason,
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
                catalog_sha256=catalog_sha256,
                catalog_size=catalog_size,
                stage0_ms=s0.latency_ms,
                workers=workers,
                safe_native=safe_native,
            )

        shortlist = build_stage0_shortlist(full_candidates, s0.probabilities, s0.choice, stage0_top_k)
        shortlist_ids = [cid for cid, _ in shortlist]

        # Stage 1 Forward: stage1_model over top-K shortlist (untruncated descriptions).
        s1_fwd = _call_systemone(
            host=host,
            port=port,
            path=path,
            model=stage1_model,
            prompt=prompt,
            ordered_candidates=shortlist,
            deadline=deadline,
            auth_token=auth_token,
            require_probabilities=False,
        )
        _record_worker(s1_fwd.worker)
        if not s1_fwd.ok or s1_fwd.choice is None or s1_fwd.confidence is None:
            return _fail_record(
                s1_fwd.reason,
                persist=True,
                stage0_model=stage0_model,
                stage1_model=stage1_model,
                min_confidence=min_conf_val,
                catalog_sha256=catalog_sha256,
                catalog_size=catalog_size,
                stage0_top_k_ids=shortlist_ids,
                d3_pick=s0.choice,
                d3_conf=s0.confidence,
                stage0_ms=s0.latency_ms,
                stage1_fwd_ms=s1_fwd.latency_ms,
                workers=workers,
                safe_native=safe_native,
            )

        # Stage 1 Reverse: exact reversed shortlist when dual_order is enabled.
        nem_rev_pick: str | None = None
        nem_rev_conf: float | None = None
        stage1_rev_ms: float | None = None
        if dual_order:
            rev_shortlist = list(reversed(shortlist))
            s1_rev = _call_systemone(
                host=host,
                port=port,
                path=path,
                model=stage1_model,
                prompt=prompt,
                ordered_candidates=rev_shortlist,
                deadline=deadline,
                auth_token=auth_token,
                require_probabilities=False,
            )
            _record_worker(s1_rev.worker)
            stage1_rev_ms = s1_rev.latency_ms
            if not s1_rev.ok or s1_rev.choice is None or s1_rev.confidence is None:
                return _fail_record(
                    s1_rev.reason,
                    persist=True,
                    stage0_model=stage0_model,
                    stage1_model=stage1_model,
                    min_confidence=min_conf_val,
                    catalog_sha256=catalog_sha256,
                    catalog_size=catalog_size,
                    stage0_top_k_ids=shortlist_ids,
                    d3_pick=s0.choice,
                    d3_conf=s0.confidence,
                    nem_fwd_pick=s1_fwd.choice,
                    nem_fwd_conf=s1_fwd.confidence,
                    stage0_ms=s0.latency_ms,
                    stage1_fwd_ms=s1_fwd.latency_ms,
                    stage1_rev_ms=stage1_rev_ms,
                    workers=workers,
                    safe_native=safe_native,
                )
            nem_rev_pick = s1_rev.choice
            nem_rev_conf = s1_rev.confidence

        consensus_agreed, consensus_choice, escalated, reason = evaluate_consensus(
            d3_pick=s0.choice,
            d3_conf=s0.confidence,
            nem_fwd_pick=s1_fwd.choice,
            nem_fwd_conf=s1_fwd.confidence,
            nem_rev_pick=nem_rev_pick,
            nem_rev_conf=nem_rev_conf,
            min_confidence=min_conf_val,
            dual_order=dual_order,
        )
        picks_agreed = bool(consensus_agreed or reason == "low_confidence")

        total_ms = round((time.perf_counter() - started_total) * 1000.0, 3)
        record = _build_record(
            prompt_sha256=prompt_hash,
            catalog_sha256=catalog_sha256,
            catalog_size=catalog_size,
            stage0_model=stage0_model,
            stage1_model=stage1_model,
            stage0_top_k_ids=shortlist_ids,
            d3_pick=s0.choice,
            d3_conf=s0.confidence,
            nem_fwd_pick=s1_fwd.choice,
            nem_fwd_conf=s1_fwd.confidence,
            nem_rev_pick=nem_rev_pick,
            nem_rev_conf=nem_rev_conf,
            min_confidence=min_conf_val,
            consensus_agreed=consensus_agreed,
            picks_agreed=picks_agreed,
            consensus_choice=consensus_choice,
            escalated=escalated,
            reason=reason,
            native_choice=safe_native,
            latency_ms={
                "total": total_ms,
                "stage0": s0.latency_ms,
                "stage1_fwd": s1_fwd.latency_ms,
                "stage1_rev": stage1_rev_ms,
            },
            workers=workers,
        )
        _persist_shadow_record(record, project_root)
        return record
    except Exception:
        # Never echo exception details (may carry local paths or payloads).
        return _fail_record("internal_error", persist=False)


# ---------------------------------------------------------------------------
# 7-day shadow soak telemetry summary
# ---------------------------------------------------------------------------


def _nearest_rank_percentile(sorted_values: Sequence[float], pct: float) -> float:
    n = len(sorted_values)
    if n == 0:
        return 0.0
    idx = min(n - 1, max(0, math.ceil(pct * n) - 1))
    return round(float(sorted_values[idx]), 3)


def summarize_shadow_log(path: str | Path) -> dict[str, Any]:
    """Compute shadow-soak metrics over one JSONL file or a decisions directory."""
    target = Path(path)
    files: list[Path] = []
    if target.is_dir():
        files = sorted(target.glob("*.jsonl"))
    elif target.is_file():
        files = [target]

    rows: list[dict[str, Any]] = []
    for file_path in files:
        try:
            raw_bytes = file_path.read_bytes()
        except OSError:
            continue
        for raw_line in raw_bytes.splitlines():
            if not raw_line.strip():
                continue
            try:
                line = raw_line.decode("utf-8").strip()
                entry = json.loads(line)
            except (UnicodeDecodeError, ValueError, OverflowError, RecursionError):
                continue
            if not isinstance(entry, dict):
                continue
            if entry.get("schema") != SCHEMA:
                continue
            rows.append(entry)

    total = len(rows)
    consensus_count = 0
    escalated_count = 0
    reason_counts: Counter[str] = Counter()
    latencies: list[float] = []
    native_comparable = 0
    native_agreed = 0

    for row in rows:
        reason = str(row.get("reason") or "unknown")
        reason_counts[reason] += 1

        escalated = bool(row.get("escalated", row.get("consensus_choice") is None))
        if not escalated and row.get("consensus_choice") is not None:
            consensus_count += 1
        else:
            escalated_count += 1

        native = row.get("native_choice")
        if isinstance(native, str) and native:
            agreement = row.get("agreement_with_native")
            if isinstance(agreement, bool):
                native_comparable += 1
                if agreement:
                    native_agreed += 1
            elif agreement is None and row.get("consensus_choice") is not None:
                native_comparable += 1
                if row.get("consensus_choice") == native:
                    native_agreed += 1

        lat_block = row.get("latency_ms")
        lat_val: Any = lat_block.get("total") if isinstance(lat_block, Mapping) else lat_block
        if _is_finite_number(lat_val) and float(lat_val) >= 0.0:
            latencies.append(float(lat_val))

    latencies.sort()
    p50_ms = round(float(statistics.median(latencies)), 3) if latencies else 0.0
    p95_ms = _nearest_rank_percentile(latencies, 0.95) if latencies else 0.0
    offload_rate = round(consensus_count / total, 4) if total > 0 else 0.0
    agreement_rate = round(native_agreed / native_comparable, 4) if native_comparable > 0 else None

    auth_error_count = reason_counts.get("auth_error", 0)
    auth_error_warning = bool(total > 0 and auth_error_count * 2 >= total)
    warnings: list[str] = []
    if auth_error_warning:
        warnings.append(
            "High auth_error rate (>=50%): configure CLAVAIN_LOCAL_ROUTER_TOKEN_FILE "
            "or local_skill_router.token_file for authenticated loopback gateways."
        )

    return {
        "schema": SCHEMA,
        "total": total,
        "consensus_count": consensus_count,
        "offload_rate": offload_rate,
        "escalated_count": escalated_count,
        "native_comparable_count": native_comparable,
        "native_agreed_count": native_agreed,
        "agreement_with_native_rate": agreement_rate,
        "reason_counts": dict(sorted(reason_counts.items())),
        "p50_latency_ms": p50_ms,
        "p95_latency_ms": p95_ms,
        "auth_error_warning": auth_error_warning,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Fail-closed CLI entry point
# ---------------------------------------------------------------------------


class _SilentArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def main(argv: Sequence[str] | None = None) -> int:
    """Safe fail-closed CLI reading JSON ``{prompt, native_choice?, candidates?}`` from stdin."""
    try:
        parser = _SilentArgParser(prog="local_skill_router.py")
        parser.add_argument("--config", default=None, help="Path to routing.yaml")
        parser.add_argument("--plugin-root", default=None, help="Path to Clavain plugin root")
        parser.add_argument("--project-root", default=None, help="Project root for .clavain/decisions JSONL telemetry")
        parser.add_argument("--summary", default=None, help="Summarize shadow JSONL file or decisions directory")
        args = parser.parse_args(list(argv) if argv is not None else None)

        if args.summary is not None:
            summary = summarize_shadow_log(args.summary)
            print(json.dumps(summary, allow_nan=False, sort_keys=True))
            return 0

        raw = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
        if len(raw) > MAX_STDIN_BYTES or not raw.strip():
            raise ValueError("invalid stdin payload")
        payload = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
        if not isinstance(payload, dict):
            raise ValueError("stdin payload must be an object")

        raw_paths = payload.get("file_paths") if "file_paths" in payload else payload.get("sources")
        if raw_paths is None:
            cli_paths: Sequence[str] = ()
        elif isinstance(raw_paths, str):
            cli_paths = (raw_paths,)
        elif isinstance(raw_paths, list) and all(isinstance(item, str) for item in raw_paths):
            cli_paths = raw_paths
        else:
            raise ValueError("file_paths must be a string or list of strings")

        result = route_skill(
            prompt=payload.get("prompt"),  # type: ignore[arg-type]
            candidates=payload.get("candidates"),
            plugin_root=args.plugin_root,
            project_root=args.project_root,
            native_choice=payload.get("native_choice"),
            context=payload.get("context"),
            file_paths=cli_paths,
            config_path=args.config,
        )
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    except Exception:
        result = _build_record(
            prompt_sha256=digest(b""),
            catalog_sha256=None,
            catalog_size=0,
            stage0_model=DEFAULT_STAGE0_MODEL,
            stage1_model=DEFAULT_STAGE1_MODEL,
            stage0_top_k_ids=[],
            d3_pick=None,
            d3_conf=None,
            nem_fwd_pick=None,
            nem_fwd_conf=None,
            nem_rev_pick=None,
            nem_rev_conf=None,
            min_confidence=DEFAULT_MIN_CONFIDENCE,
            consensus_agreed=False,
            consensus_choice=None,
            escalated=True,
            reason="invalid_input",
            native_choice=None,
            latency_ms={"total": 0.0, "stage0": None, "stage1_fwd": None, "stage1_rev": None},
            workers=[],
        )

    print(json.dumps(result, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
