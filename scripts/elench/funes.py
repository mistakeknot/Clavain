#!/usr/bin/env python3
"""Interim fail-closed Funes lesson intake registry and pre-reveal checklist injector.

Bridges Elench's validated elench.lesson_handoff.v1 outputs into an integrity-checked,
values-blind lesson registry (funes.lesson_registry.v1) compatible with the planned
mk-f313 Funes consolidation module, and builds deterministic pre-reveal checklists
(funes.lesson_injection.v1) for shadow comparisons.

Note on integrity digests: registry_sha256 and handoff_sha256 are unkeyed SHA-256
corruption-detection checksums (covering updated_utc and all lesson fields), not
cryptographic provenance signatures; pin registry_sha256 out of band when authenticating
a shipped registry. Zero network calls, zero credentials, zero Tier 1 substitution.
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Sequence

import jsonschema

from .engine import (
    format_utc,
    load_regular_json_file,
    parse_utc,
    sha256_canonical,
    validate_def,
)

FUNES_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "elench-funes-registry.schema.json"
)
FUNES_SCHEMA: dict[str, Any] = json.loads(FUNES_SCHEMA_PATH.read_text(encoding="utf-8"))
FUNES_VALIDATOR = jsonschema.Draft202012Validator(FUNES_SCHEMA)
_FUNES_DEF_VALIDATORS: dict[str, jsonschema.Draft202012Validator] = {}

TAG_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,47}\Z")
SHA256_HEX_RE = re.compile(r"\A[a-f0-9]{64}\Z")
SINGLE_LINE_ID_RE = re.compile(r"\A[^\r\n\v\f\x85\u2028\u2029`]{1,200}\Z")

# Fail-closed leakage guard on lesson content (values-blind public/sanitized contract).
FORBIDDEN_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "local_home_path",
        re.compile(
            r"(?:(?:/home/|/Users/|/root/|/private/var/|/tmp/)[^\s\"']+|(?<![A-Za-z0-9_])~/[^\s\"']+|(?<![A-Za-z0-9_])[A-Za-z]:\\Users\\[^\s\"']+|\\\\[A-Za-z0-9._-]+\\[^\s\"']+)",
            re.IGNORECASE,
        ),
    ),
    (
        "remote_host_path",
        re.compile(r"\b[a-z0-9][a-z0-9.-]{1,32}:/(?:srv|home|root|etc|var|opt|Users|data)/[^\s\"']+"),
    ),
    ("private_handoff_doc", re.compile(r"\bHANDOFF\.md\b")),
    ("private_classification", re.compile(r"\b(?:private_non_repo|private_repo_unscanned)\b")),
    (
        "credential_token_marker",
        re.compile(
            r"(?:ANTHROPIC_AUTH_TOKEN|OPENAI_API_KEY|GITHUB_TOKEN|ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|glpat-[A-Za-z0-9_-]{10,}|sk_live_[A-Za-z0-9]{10,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{8,}|(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{16,}|-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----)"
        ),
    ),
)

_ID_FIELDS = (
    "lesson_id",
    "task_class",
    "source_shadow_record_id",
    "heldout_transfer_case_id",
)

_HANDOFF_TEXT_FIELDS = (
    "lesson_id",
    "task_class",
    "source_shadow_record_id",
    "symptom_signature",
    "root_cause",
    "repeatable_check",
    "heldout_transfer_case_id",
    "heldout_transfer_prompt",
)


def validate_funes_def(obj: Any, def_name: str) -> None:
    """Validate an object strictly against a $defs entry in elench-funes-registry.schema.json."""
    validator = _FUNES_DEF_VALIDATORS.get(def_name)
    if validator is None:
        if def_name not in FUNES_SCHEMA.get("$defs", {}):
            raise ValueError(f"unknown_funes_schema_def:{def_name}")
        subschema = {"$ref": f"#/$defs/{def_name}", "$defs": FUNES_SCHEMA["$defs"]}
        validator = jsonschema.Draft202012Validator(subschema)
        _FUNES_DEF_VALIDATORS[def_name] = validator
    validator.validate(obj)


def _assert_values_blind(record: dict[str, Any]) -> None:
    """Reject local paths, credential markers, private-doc refs, and malformed IDs fail-closed."""
    for id_field in _ID_FIELDS:
        val = record.get(id_field)
        if isinstance(val, str) and not SINGLE_LINE_ID_RE.fullmatch(val):
            raise ValueError(f"funes_invalid_identifier:{id_field}")
    for field in _HANDOFF_TEXT_FIELDS:
        val = record.get(field)
        if not isinstance(val, str):
            continue
        for reason, pattern in FORBIDDEN_CONTENT_PATTERNS:
            if pattern.search(val):
                raise ValueError(f"funes_sanitization_violation:{reason}:{field}")


def _compute_registry_sha256(registry: dict[str, Any]) -> str:
    payload = {
        "schema_version": registry["schema_version"],
        "module_target": registry["module_target"],
        "compatible_epic": registry["compatible_epic"],
        "updated_utc": registry["updated_utc"],
        "lessons": registry["lessons"],
    }
    return sha256_canonical(payload)


def _compute_handoff_sha256_from_entry(entry: dict[str, Any]) -> str:
    reconstructed = {
        "schema_version": "elench.lesson_handoff.v1",
        "lesson_id": entry["lesson_id"],
        "target_module": "Funes",
        "task_class": entry["task_class"],
        "source_shadow_record_id": entry["source_shadow_record_id"],
        "symptom_signature": entry["symptom_signature"],
        "root_cause": entry["root_cause"],
        "repeatable_check": entry["repeatable_check"],
        "heldout_transfer_case_id": entry["heldout_transfer_case_id"],
        "heldout_transfer_prompt": entry["heldout_transfer_prompt"],
        "confinement_class": entry["confinement_class"],
        "sanitization_verified": entry["sanitization_verified"],
    }
    return sha256_canonical(reconstructed)


def init_funes_registry(*, updated_utc: str | None = None) -> dict[str, Any]:
    """Initialize an empty integrity-checked funes.lesson_registry.v1 document."""
    ts = updated_utc if updated_utc is not None else format_utc(datetime.now(timezone.utc))
    parse_utc(ts)
    reg: dict[str, Any] = {
        "schema_version": "funes.lesson_registry.v1",
        "module_target": "Funes",
        "compatible_epic": "mk-f313",
        "updated_utc": ts,
        "lessons": [],
        "registry_sha256": "",
    }
    reg["registry_sha256"] = _compute_registry_sha256(reg)
    validate_funes_def(reg, "FunesLessonRegistry")
    FUNES_VALIDATOR.validate(reg)
    return reg


def verify_funes_registry(
    registry: dict[str, Any],
    *,
    public_only: bool = False,
) -> dict[str, Any]:
    """Fail-closed verification of schema, digest, uniqueness, tags, and sanitization of a Funes registry."""
    validate_funes_def(registry, "FunesLessonRegistry")
    FUNES_VALIDATOR.validate(registry)
    parse_utc(registry["updated_utc"])
    if not SHA256_HEX_RE.fullmatch(registry["registry_sha256"]):
        raise ValueError("invalid_registry_sha256")

    expected_reg_sha = _compute_registry_sha256(registry)
    if registry["registry_sha256"] != expected_reg_sha:
        raise ValueError("tampered_funes_registry")

    seen_ids: set[str] = set()
    active_count = 0
    for entry in registry["lessons"]:
        lid = entry["lesson_id"]
        if lid in seen_ids:
            raise ValueError(f"duplicate_lesson_id:{lid}")
        seen_ids.add(lid)
        if public_only and entry["confinement_class"] != "public_repo":
            raise ValueError(f"non_public_confinement_class:{lid}:{entry['confinement_class']}")
        parse_utc(entry["ingested_utc"])
        if not SHA256_HEX_RE.fullmatch(entry["handoff_sha256"]):
            raise ValueError(f"invalid_lesson_handoff_sha:{lid}")
        _normalize_tags(entry["tags"])
        _assert_values_blind(entry)
        expected_handoff_sha = _compute_handoff_sha256_from_entry(entry)
        if entry["handoff_sha256"] != expected_handoff_sha:
            raise ValueError(f"tampered_lesson_handoff_sha:{lid}")
        if entry["active"]:
            active_count += 1

    return {
        "verified": True,
        "schema_version": registry["schema_version"],
        "module_target": registry["module_target"],
        "compatible_epic": registry["compatible_epic"],
        "lesson_count": len(registry["lessons"]),
        "active_lesson_count": active_count,
        "registry_sha256": expected_reg_sha,
    }


def _normalize_tags(tags: Sequence[str] | None) -> list[str]:
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        if not isinstance(raw, str) or "\n" in raw or "\r" in raw or not TAG_RE.fullmatch(raw):
            raise ValueError(f"invalid_lesson_tag:{raw!r}")
        if raw not in seen:
            seen.add(raw)
            out.append(raw)
    out.sort()
    return out


def ingest_lesson_handoff(
    registry: dict[str, Any],
    handoff: dict[str, Any],
    *,
    tags: Sequence[str] | None = None,
    ingested_utc: str | None = None,
    public_only: bool = False,
) -> dict[str, Any]:
    """Verify and ingest a values-blind elench.lesson_handoff.v1 into the interim Funes registry."""
    verify_funes_registry(registry, public_only=public_only)
    validate_def(handoff, "LessonHandoff")
    if handoff.get("target_module") != "Funes":
        raise ValueError("invalid_target_module")
    if handoff.get("sanitization_verified") is not True:
        raise ValueError("unsanitized_handoff_rejected")
    allowed_confinement = ("public_repo",) if public_only else ("public_repo", "sanitized_interop")
    if handoff.get("confinement_class") not in allowed_confinement:
        if public_only and handoff.get("confinement_class") == "sanitized_interop":
            raise ValueError("non_public_confinement_class:sanitized_interop")
        raise ValueError("forbidden_confinement_class")
    _assert_values_blind(handoff)

    handoff_sha = sha256_canonical(handoff)
    norm_tags = _normalize_tags(tags)
    ts = ingested_utc if ingested_utc is not None else format_utc(datetime.now(timezone.utc))
    parse_utc(ts)

    nxt = copy.deepcopy(registry)
    for existing in nxt["lessons"]:
        if existing["lesson_id"] == handoff["lesson_id"]:
            if existing["handoff_sha256"] != handoff_sha:
                raise ValueError(f"conflicting_lesson_id:{handoff['lesson_id']}")
            # Idempotent re-ingest: merge any newly supplied tags deterministically.
            merged_tags = sorted(set(existing["tags"]) | set(norm_tags))
            if merged_tags != existing["tags"]:
                existing["tags"] = merged_tags
                nxt["updated_utc"] = ts
                nxt["registry_sha256"] = _compute_registry_sha256(nxt)
            verify_funes_registry(nxt)
            return nxt

    entry = {
        "lesson_id": handoff["lesson_id"],
        "task_class": handoff["task_class"],
        "source_shadow_record_id": handoff["source_shadow_record_id"],
        "symptom_signature": handoff["symptom_signature"],
        "root_cause": handoff["root_cause"],
        "repeatable_check": handoff["repeatable_check"],
        "heldout_transfer_case_id": handoff["heldout_transfer_case_id"],
        "heldout_transfer_prompt": handoff["heldout_transfer_prompt"],
        "confinement_class": handoff["confinement_class"],
        "sanitization_verified": True,
        "ingested_utc": ts,
        "handoff_sha256": handoff_sha,
        "tags": norm_tags,
        "active": True,
    }
    nxt["lessons"].append(entry)
    nxt["lessons"].sort(key=lambda item: item["lesson_id"])
    nxt["updated_utc"] = ts
    nxt["registry_sha256"] = _compute_registry_sha256(nxt)
    verify_funes_registry(nxt, public_only=public_only)
    return nxt


def build_pre_reveal_injection(
    registry: dict[str, Any],
    *,
    task_class: str | None = None,
    tags: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build a verified, blindness-safe pre-reveal lesson injection bundle for shadow runs."""
    verify_funes_registry(registry)
    if task_class is not None and (
        not isinstance(task_class, str) or not SINGLE_LINE_ID_RE.fullmatch(task_class)
    ):
        raise ValueError("funes_invalid_identifier:filter_task_class")
    filter_tags = _normalize_tags(tags)
    filter_tag_set = set(filter_tags)

    selected: list[dict[str, Any]] = []
    for entry in registry["lessons"]:
        if not entry["active"]:
            continue
        if task_class is not None and entry["task_class"] != task_class:
            continue
        if filter_tag_set and not (set(entry["tags"]) & filter_tag_set):
            continue
        selected.append({
            "lesson_id": entry["lesson_id"],
            "task_class": entry["task_class"],
            "tags": list(entry["tags"]),
            "handoff_sha256": entry["handoff_sha256"],
            "symptom_signature": entry["symptom_signature"],
            "root_cause": entry["root_cause"],
            "repeatable_check": entry["repeatable_check"],
        })

    selected.sort(key=lambda item: item["lesson_id"])
    lesson_ids = [item["lesson_id"] for item in selected]
    digest_payload = {
        "schema_version": "funes.lesson_injection.v1",
        "registry_sha256": registry["registry_sha256"],
        "filter_task_class": task_class,
        "filter_tags": filter_tags,
        "lessons": selected,
    }
    injection = {
        "schema_version": "funes.lesson_injection.v1",
        "module_target": "Funes",
        "registry_sha256": registry["registry_sha256"],
        "filter_task_class": task_class,
        "filter_tags": filter_tags,
        "pre_reveal_only": True,
        "substitutes_for_tier1_review": False,
        "injected_lesson_ids": lesson_ids,
        "lessons": selected,
        "injection_digest_sha256": sha256_canonical(digest_payload),
    }
    validate_funes_def(injection, "FunesLessonInjection")
    FUNES_VALIDATOR.validate(injection)
    return injection


def verify_pre_reveal_injection(injection: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed verification of a funes.lesson_injection.v1 bundle (schema, digest, blindness, values-blind)."""
    validate_funes_def(injection, "FunesLessonInjection")
    FUNES_VALIDATOR.validate(injection)
    if injection.get("pre_reveal_only") is not True or injection.get("substitutes_for_tier1_review") is not False:
        raise ValueError("funes_injection_blinding_invariant_violation")
    if not SHA256_HEX_RE.fullmatch(injection["registry_sha256"]):
        raise ValueError("invalid_injection_registry_sha256")
    if not SHA256_HEX_RE.fullmatch(injection["injection_digest_sha256"]):
        raise ValueError("invalid_injection_digest_sha256")
    filter_tc = injection.get("filter_task_class")
    if filter_tc is not None and not SINGLE_LINE_ID_RE.fullmatch(filter_tc):
        raise ValueError("funes_invalid_identifier:filter_task_class")
    _normalize_tags(injection["filter_tags"])
    for item in injection["lessons"]:
        _normalize_tags(item["tags"])
        if not SHA256_HEX_RE.fullmatch(item["handoff_sha256"]):
            raise ValueError(f"invalid_lesson_handoff_sha:{item['lesson_id']}")
        _assert_values_blind(item)
    expected_ids = [item["lesson_id"] for item in injection["lessons"]]
    if injection["injected_lesson_ids"] != expected_ids:
        raise ValueError("funes_injection_lesson_ids_mismatch")
    digest_payload = {
        "schema_version": "funes.lesson_injection.v1",
        "registry_sha256": injection["registry_sha256"],
        "filter_task_class": filter_tc,
        "filter_tags": injection["filter_tags"],
        "lessons": injection["lessons"],
    }
    expected_digest = sha256_canonical(digest_payload)
    if injection["injection_digest_sha256"] != expected_digest:
        raise ValueError("tampered_funes_injection")
    return {
        "verified": True,
        "registry_sha256": injection["registry_sha256"],
        "injection_digest_sha256": expected_digest,
        "lesson_count": len(injection["lessons"]),
    }


def _escape_md_inline(text: str) -> str:
    """Collapse line/control separators and escape Markdown control characters in lesson fields."""
    collapsed = re.sub(r"[\r\n\t\v\f\x85\u2028\u2029]+", " ", text).strip()
    collapsed = collapsed.replace("\\", "\\\\").replace("`", "\\`")
    collapsed = collapsed.replace("[", "\\[").replace("]", "\\]")
    collapsed = collapsed.replace("<", "&lt;").replace(">", "&gt;")
    return collapsed


def format_pre_reveal_injection_markdown(injection: dict[str, Any]) -> str:
    """Render a deterministic Markdown pre-reveal review checklist from FunesLessonInjection."""
    verify_pre_reveal_injection(injection)
    lines = [
        "# Funes Pre-Reveal Shadow Checklist (`funes.lesson_injection.v1`)",
        "",
        f"- **Registry SHA-256:** `{injection['registry_sha256']}`",
        f"- **Injection Digest SHA-256:** `{injection['injection_digest_sha256']}`",
        f"- **Task Class Filter:** `{_escape_md_inline(injection['filter_task_class'] or 'all')}`",
        f"- **Tag Filter:** `{', '.join(_escape_md_inline(t) for t in injection['filter_tags']) if injection['filter_tags'] else 'all'}`",
        f"- **Pre-Reveal Only / Substitutes for Tier 1 Review:** `{injection['pre_reveal_only']}` / `{injection['substitutes_for_tier1_review']}`",
        "",
    ]
    if not injection["lessons"]:
        lines.append("_No active verified Funes lessons matched the requested filter._")
        lines.append("")
        return "\n".join(lines)

    for idx, item in enumerate(injection["lessons"], start=1):
        tag_str = ", ".join(f"`{_escape_md_inline(t)}`" for t in item["tags"]) if item["tags"] else "_none_"
        lines.extend([
            f"## {idx}. `{_escape_md_inline(item['lesson_id'])}`",
            f"- **Task Class:** `{_escape_md_inline(item['task_class'])}` · **Tags:** {tag_str} · **Handoff SHA:** `{item['handoff_sha256'][:12]}`",
            f"- **Symptom Signature:** {_escape_md_inline(item['symptom_signature'])}",
            f"- **Root Cause:** {_escape_md_inline(item['root_cause'])}",
            f"- **Mandatory Pre-Reveal Check:** {_escape_md_inline(item['repeatable_check'])}",
            "",
        ])
    return "\n".join(lines)


def _load_json(path_str: str) -> Any:
    return load_regular_json_file(path_str, label="funes_file")


def _dump_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=True, allow_nan=False)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="elench funes",
        description="Interim Funes lesson intake registry & pre-reveal checklist injector (mk-f313 compatible).",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="funes_command", required=True)

    p_init = sub.add_parser("init", help="Initialize an empty Funes lesson registry.", allow_abbrev=False)
    p_init.add_argument("--updated-utc", default=None, help="Optional Z-terminated UTC timestamp.")

    p_ingest = sub.add_parser(
        "ingest",
        help="Validate and ingest one or more elench.lesson_handoff.v1 JSON files.",
        allow_abbrev=False,
    )
    p_ingest.add_argument("--registry", required=True, help="Path to existing funes.lesson_registry.v1 JSON.")
    p_ingest.add_argument(
        "--handoff",
        action="append",
        required=True,
        help="Path to elench.lesson_handoff.v1 JSON (repeatable).",
    )
    p_ingest.add_argument(
        "--tag",
        action="append",
        default=[],
        help="Optional lowercase tag attached to ingested lessons (repeatable).",
    )
    p_ingest.add_argument("--ingested-utc", default=None, help="Optional Z-terminated UTC timestamp.")
    p_ingest.add_argument(
        "--public-only",
        action="store_true",
        help="Reject any non-public confinement_class (e.g. sanitized_interop) fail-closed.",
    )

    p_verify = sub.add_parser("verify", help="Verify Funes registry integrity fail-closed.", allow_abbrev=False)
    p_verify.add_argument("--registry", required=True, help="Path to funes.lesson_registry.v1 JSON.")
    p_verify.add_argument(
        "--public-only",
        action="store_true",
        help="Require every lesson in the registry to have confinement_class == public_repo.",
    )

    p_list = sub.add_parser("list", help="List verified lessons in a Funes registry.", allow_abbrev=False)
    p_list.add_argument("--registry", required=True, help="Path to funes.lesson_registry.v1 JSON.")

    p_inject = sub.add_parser(
        "inject",
        help="Emit a verified pre-reveal lesson checklist for shadow runs.",
        allow_abbrev=False,
    )
    p_inject.add_argument("--registry", required=True, help="Path to funes.lesson_registry.v1 JSON.")
    p_inject.add_argument("--task-class", default=None, help="Optional task_class filter.")
    p_inject.add_argument("--tag", action="append", default=[], help="Optional tag filter (repeatable).")
    fmt = p_inject.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="Emit funes.lesson_injection.v1 JSON (default).")
    fmt.add_argument("--markdown", action="store_true", help="Emit Markdown pre-reveal checklist.")

    return parser


def run_funes_cli(argv: Sequence[str]) -> int:
    """Entry point for `elench funes` subcommands (exit 0 success, 2 fail-closed error)."""
    parser = _build_parser()
    try:
        ns = parser.parse_args(list(argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2

    try:
        if ns.funes_command == "init":
            print(_dump_json(init_funes_registry(updated_utc=ns.updated_utc)))
            return 0
        if ns.funes_command == "verify":
            reg = _load_json(ns.registry)
            print(_dump_json(verify_funes_registry(reg, public_only=ns.public_only)))
            return 0
        if ns.funes_command == "list":
            reg = _load_json(ns.registry)
            receipt = verify_funes_registry(reg)
            summary = {
                "registry_sha256": receipt["registry_sha256"],
                "lesson_count": receipt["lesson_count"],
                "lessons": [
                    {
                        "lesson_id": item["lesson_id"],
                        "task_class": item["task_class"],
                        "tags": item["tags"],
                        "active": item["active"],
                        "handoff_sha256": item["handoff_sha256"],
                    }
                    for item in reg["lessons"]
                ],
            }
            print(_dump_json(summary))
            return 0
        if ns.funes_command == "ingest":
            reg = _load_json(ns.registry)
            for h_path in ns.handoff:
                handoff = _load_json(h_path)
                reg = ingest_lesson_handoff(
                    reg,
                    handoff,
                    tags=ns.tag,
                    ingested_utc=ns.ingested_utc,
                    public_only=ns.public_only,
                )
            print(_dump_json(reg))
            return 0
        if ns.funes_command == "inject":
            reg = _load_json(ns.registry)
            inj = build_pre_reveal_injection(
                reg,
                task_class=ns.task_class,
                tags=ns.tag or None,
            )
            if ns.markdown:
                print(format_pre_reveal_injection_markdown(inj))
            else:
                print(_dump_json(inj))
            return 0
        print(f"error: unknown_funes_command:{ns.funes_command}", file=sys.stderr)
        return 2
    except (ValueError, KeyError, TypeError, jsonschema.ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: internal_error:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(run_funes_cli(sys.argv[1:]))
