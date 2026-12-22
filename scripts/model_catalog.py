#!/usr/bin/env python3
"""Shared model-catalog reader for Clavain config/routing.yaml.

Single source of truth for:
  - dispatch.required_capabilities
  - dispatch.models (lab, backend, efforts, min_cli, status)
  - dispatch.model_aliases (capability slots + legacy short aliases)
  - dispatch.model_effort_caps (highest effort each Claude model may run at)
  - dispatch.provider_fallbacks (models a provider may serve for a requested one)

Uses PyYAML when installed, with a stdlib-only line parser fallback for the
dispatch catalog subsections so minimal environments remain functional.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    yaml = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY_PATH = ROOT / "config" / "routing.yaml"
_VALID_STATUSES = frozenset({"active", "deprecated", "forbidden"})
_EFFORT_ORDER = ("low", "medium", "high", "xhigh", "max")
_EFFORT_CAP_DEFAULT = "xhigh"  # a Claude model with no stated cap
# mk-hpwq: permanent per-model safety cap (Sonnet 5.5 is capped at xhigh; max refused
# regardless of which model anthropic_fast currently targets, whether a policy has slots,
# or what dispatch.model_effort_caps says). Every other cap is catalog data.
_EFFORT_CAP_MAX_REFUSED_PREFIXES = ("claude-sonnet-5-5",)  # mk-hpwq


# The spellings below mirror intercore internal/routing/identity.go, so both sides
# give a model the same identity and lab.
_PROVIDER_PREFIX = re.compile(r"(?:openai|anthropic|codex|claude|claude-code|moonshot)[/:]")
_CONTEXT_TAG = re.compile(r"\[(?:1m|200k)\]$")
_SNAPSHOT_DATE = re.compile(r"-(?:\d{4}-\d{2}-\d{2}|\d{8})$")
# The whole ID must be well formed. A bare prefix ("claude-") or a name with no
# version ("claude-opus") is not evidence of who wrote the work.
_LAB_OF_MODEL_ID = (
    ("anthropic", re.compile(r"claude-(?:[a-z]+-\d+(?:-\d+)*|\d+(?:-\d+)*-[a-z]+)")),
    ("openai", re.compile(r"gpt-\d+[a-z]?(?:\.\d+)*(?:-[a-z0-9]+)*")),
    ("moonshot", re.compile(r"kimi[-/][a-z0-9]+(?:[./-][a-z0-9]+)*")),
    ("google", re.compile(r"gemini-\d+(?:\.\d+)*(?:-[a-z0-9]+)*")),
)


def _normalize_model_id(name: str) -> str:
    """Strip the provider prefix and the known context tag from a spelling.

    Any other bracket text stays, so the result matches no catalog entry.
    """
    norm = name.strip().lower()
    while match := _PROVIDER_PREFIX.match(norm):
        norm = norm[match.end():]
    return _CONTEXT_TAG.sub("", norm)


def resolve_policy_path(policy_path: str | Path | None = None) -> Path:
    """Resolve the active routing policy path using Clavain precedence."""
    if policy_path is not None:
        return Path(policy_path)
    for env_key in ("CLAVAIN_ROUTING_POLICY", "CLAVAIN_ROUTING_CONFIG"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return Path(val)
    return DEFAULT_POLICY_PATH


def same_model(left: str, right: str) -> bool:
    """Return True if two spellings (date or context suffix) name one model."""
    return bool(left) and _undated(left) == _undated(right)


def _undated(model: str) -> str:
    """Drop the release date that a provider may add to the ID it reports."""
    return _SNAPSHOT_DATE.sub("", _normalize_model_id(model))


def _is_claude_id(model_id: str) -> bool:
    return model_id.startswith("claude-")


def _strip_comment(value: str) -> str:
    """Strip an unquoted trailing YAML comment and surrounding quotes."""
    in_single = False
    in_double = False
    out: list[str] = []
    for ch in value:
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            break
        out.append(ch)
    cleaned = "".join(out).strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1]
    return cleaned


def _parse_inline_list(value: str) -> list[str]:
    text = _strip_comment(value)
    if not (text.startswith("[") and text.endswith("]")):
        return []
    inner = text[1:-1].strip()
    if not inner:
        return []
    return [_strip_comment(part) for part in inner.split(",") if _strip_comment(part)]


def _parse_dispatch_stdlib(text: str) -> dict[str, Any]:
    """Minimal stdlib-only parser for the dispatch catalog subsections."""
    required_capabilities: list[str] = []
    models: dict[str, dict[str, Any]] = {}
    aliases: dict[str, str] = {}
    roles: dict[str, str] = {}
    tiers: dict[str, dict[str, Any]] = {}
    current_tier = ""
    # Stay absent unless the policy states them: absent means "use packaged data".
    extra: dict[str, dict[str, Any]] = {}

    section = ""
    subsection = ""
    current_model = ""
    in_model_efforts = False

    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue

        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()

        if indent == 0:
            section = stripped[:-1] if stripped.endswith(":") else ""
            subsection = ""
            current_model = ""
            in_model_efforts = False
            continue

        if section != "dispatch":
            continue

        if indent == 2:
            current_model = ""
            in_model_efforts = False
            if stripped.startswith("required_capabilities:"):
                rest = stripped.split(":", 1)[1].strip()
                if rest.startswith("["):
                    required_capabilities.extend(_parse_inline_list(rest))
                    subsection = ""
                else:
                    subsection = "required_capabilities"
            elif stripped.startswith("models:"):
                subsection = "models"
            elif stripped.startswith("model_aliases:"):
                subsection = "model_aliases"
            elif stripped.startswith(("roles:", "tiers:")):
                subsection = stripped.split(":", 1)[0]
                current_tier = ""
            elif stripped.startswith(("model_effort_caps:", "provider_fallbacks:")):
                subsection = stripped.split(":", 1)[0]
                if _strip_comment(stripped.split(":", 1)[1]) not in ("", "{}"):
                    raise ValueError(f"dispatch.{subsection} must be a block mapping")
                extra[subsection] = {}
            else:
                subsection = ""
            continue

        if subsection == "required_capabilities" and indent >= 4:
            if stripped.startswith("- "):
                item = _strip_comment(stripped[2:])
                if item:
                    required_capabilities.append(item)
            continue

        if subsection == "model_aliases" and indent == 4 and ":" in stripped:
            key, val = stripped.split(":", 1)
            k = _strip_comment(key)
            v = _strip_comment(val)
            if k and v:
                aliases[k] = v
            continue

        if subsection == "roles" and indent == 4 and ":" in stripped:
            key, val = stripped.split(":", 1)
            roles[_strip_comment(key)] = _strip_comment(val)
            continue

        if subsection == "tiers":
            # Only what decides who may fill a seat. Other keys can hold prose.
            if indent == 4 and ":" in stripped:
                current_tier = _strip_comment(stripped.split(":", 1)[0])
                tiers[current_tier] = {}
            elif indent == 6 and current_tier and ":" in stripped:
                key, val = stripped.split(":", 1)
                if key in ("role", "model"):
                    tiers[current_tier][key] = _strip_comment(val)
                elif key == "fallbacks":
                    if not val.strip().startswith("["):
                        raise ValueError(f"dispatch.tiers.{current_tier}.fallbacks must be an inline list")
                    tiers[current_tier][key] = _parse_inline_list(val)
            continue

        if subsection in extra:
            if indent != 4 or ":" not in stripped:
                raise ValueError(f"unsupported dispatch.{subsection} line: {stripped!r}")
            key, val = stripped.split(":", 1)
            extra[subsection][_strip_comment(key)] = (
                _parse_inline_list(val)
                if subsection == "provider_fallbacks"
                else _strip_comment(val)
            )
            continue

        if subsection == "models":
            if indent == 4 and ":" in stripped:
                key, rest = stripped.split(":", 1)
                current_model = _strip_comment(key)
                in_model_efforts = False
                entry: dict[str, Any] = {}
                rest_clean = _strip_comment(rest)
                if rest_clean.startswith("{") and rest_clean.endswith("}"):
                    # Handle inline flow mapping if present
                    inner = rest_clean[1:-1]
                    for match in re.finditer(
                        r"([A-Za-z0-9_.-]+)\s*:\s*(\[[^\]]*\]|\"[^\"]*\"|'[^']*'|[^,}]+)",
                        inner,
                    ):
                        fk = match.group(1).strip()
                        fv = match.group(2).strip()
                        if fv.startswith("["):
                            entry[fk] = _parse_inline_list(fv)
                        else:
                            entry[fk] = _strip_comment(fv)
                if current_model:
                    models[current_model] = entry
                continue
            if current_model and indent == 6:
                in_model_efforts = False
                if ":" in stripped:
                    fk, fv = stripped.split(":", 1)
                    fk = _strip_comment(fk)
                    fv_stripped = fv.strip()
                    if fk == "efforts":
                        if fv_stripped.startswith("["):
                            models[current_model][fk] = _parse_inline_list(fv_stripped)
                        else:
                            models[current_model][fk] = []
                            in_model_efforts = True
                    else:
                        models[current_model][fk] = _strip_comment(fv_stripped)
                continue
            if current_model and in_model_efforts and indent >= 8 and stripped.startswith("- "):
                item = _strip_comment(stripped[2:])
                if item:
                    models[current_model].setdefault("efforts", []).append(item)
                continue

    return {
        "dispatch": {
            "required_capabilities": required_capabilities,
            "models": models,
            "model_aliases": aliases,
            "roles": roles,
            "tiers": tiers,
            **extra,
        }
    }


def _load_raw_policy(policy_path: Path) -> dict[str, Any]:
    text = policy_path.read_text(encoding="utf-8")
    if yaml is not None:
        loaded = yaml.safe_load(text)
        if loaded is None:
            return {}
        if not isinstance(loaded, dict):
            raise ValueError(f"routing policy {policy_path} must be a YAML mapping")
        return loaded
    return _parse_dispatch_stdlib(text)


def _parse_effort_caps(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("dispatch.model_effort_caps must be a mapping")
    for model, cap in raw.items():
        if not isinstance(model, str) or cap not in _EFFORT_ORDER:
            raise ValueError(
                f"dispatch.model_effort_caps.{model} must be one of {list(_EFFORT_ORDER)}, got {cap!r}"
            )
    return {_normalize_model_id(model): cap for model, cap in raw.items()}


def _parse_provider_fallbacks(raw: Any) -> dict[str, tuple[str, ...]] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("dispatch.provider_fallbacks must be a mapping")
    pairs: dict[str, tuple[str, ...]] = {}
    for model, served in raw.items():
        if not isinstance(model, str) or not isinstance(served, list) or not served or any(
            not isinstance(s, str) or not s.strip() for s in served
        ):
            raise ValueError(f"dispatch.provider_fallbacks.{model} must be a list of model IDs")
        pairs[_normalize_model_id(model)] = tuple(_normalize_model_id(s) for s in served)
    return pairs


# These judge another producer's work, so the producer's lab may not fill them.
REVIEW_ROLES = ("validation", "cross-lab-review", "plan-review")
# Fleet policy: a Claude review counts only at this effort, neither lower nor
# higher. A lab without an entry has no such rule.
REVIEW_EFFORT = {"anthropic": "high"}


class ModelCatalog:
    """Immutable-view catalog backed by a routing policy document."""

    def __init__(
        self,
        *,
        models: dict[str, dict[str, Any]],
        aliases: dict[str, str],
        required_capabilities: tuple[str, ...],
        policy_path: Path | None = None,
        effort_caps: dict[str, str] | None = None,
        provider_fallbacks: dict[str, tuple[str, ...]] | None = None,
        roles: dict[str, str] | None = None,
        tiers: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._models = models
        self._aliases = aliases
        self._required_capabilities = required_capabilities
        self.policy_path = policy_path
        self._effort_caps = effort_caps
        self._provider_fallbacks = provider_fallbacks
        self._roles = roles or {}
        self._tiers = tiers or {}

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, policy_path: Path | None = None) -> "ModelCatalog":
        if not isinstance(raw, dict):
            raise ValueError("routing policy must be a mapping")
        dispatch = raw.get("dispatch") or {}
        if not isinstance(dispatch, dict):
            raise ValueError("dispatch section must be a mapping")

        raw_caps = dispatch.get("required_capabilities") or []
        if not isinstance(raw_caps, list) or any(
            not isinstance(c, str) or not c.strip() for c in raw_caps
        ):
            raise ValueError("dispatch.required_capabilities must be a list of non-empty strings")
        req_caps = tuple(c.strip() for c in raw_caps)

        raw_aliases = dispatch.get("model_aliases") or {}
        if not isinstance(raw_aliases, dict):
            raise ValueError("dispatch.model_aliases must be a mapping")
        aliases: dict[str, str] = {}
        for k, v in raw_aliases.items():
            if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
                raise ValueError(f"invalid dispatch.model_aliases entry: {k!r}: {v!r}")
            aliases[k.strip()] = v.strip()

        raw_models = dispatch.get("models") or {}
        if not isinstance(raw_models, dict):
            raise ValueError("dispatch.models must be a mapping")
        models: dict[str, dict[str, Any]] = {}
        for mid, spec in raw_models.items():
            if not isinstance(mid, str) or not mid.strip() or not isinstance(spec, dict):
                raise ValueError(f"invalid dispatch.models entry: {mid!r}")
            status = spec.get("status")
            if status not in _VALID_STATUSES:
                raise ValueError(
                    f"dispatch.models.{mid}.status must be one of {sorted(_VALID_STATUSES)}, got {status!r}"
                )
            efforts_raw = spec.get("efforts")
            if efforts_raw is None:
                efforts: tuple[str, ...] = ()
            elif isinstance(efforts_raw, list) and all(
                isinstance(e, str) and e.strip() for e in efforts_raw
            ):
                efforts = tuple(e.strip() for e in efforts_raw)
            else:
                raise ValueError(f"dispatch.models.{mid}.efforts must be a list of non-empty strings")
            min_cli_raw = spec.get("min_cli")
            min_cli = str(min_cli_raw).strip() if min_cli_raw is not None else None
            if min_cli == "":
                min_cli = None
            models[mid.strip()] = {
                "lab": str(spec.get("lab", "")).strip(),
                "backend": str(spec.get("backend", "")).strip(),
                "efforts": list(efforts),
                "min_cli": min_cli,
                "status": status,
            }

        return cls(
            models=models,
            aliases=aliases,
            required_capabilities=req_caps,
            policy_path=policy_path,
            effort_caps=_parse_effort_caps(dispatch.get("model_effort_caps")),
            provider_fallbacks=_parse_provider_fallbacks(dispatch.get("provider_fallbacks")),
            roles=dispatch.get("roles"),
            tiers=dispatch.get("tiers"),
        )

    @classmethod
    def load(cls, policy_path: str | Path | None = None) -> "ModelCatalog":
        path = resolve_policy_path(policy_path)
        raw = _load_raw_policy(path)
        return cls.from_dict(raw, policy_path=path)

    def resolve_slot(self, name: str) -> str:
        """Transitively resolve a slot or alias name to its concrete model ID."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"model/slot name must be a non-empty string, got {name!r}")
        current = name.strip()
        seen: set[str] = set()
        while True:
            if current in seen:
                raise ValueError(f"cyclic dispatch.model_aliases reference at {current!r}")
            seen.add(current)
            nxt = self._aliases.get(current)
            if nxt is None:
                nxt = self._aliases.get(current.lower())
            if nxt is None:
                return current
            current = nxt.strip()
            if not current:
                raise ValueError(f"empty dispatch.model_aliases target for {name!r}")

    def model_info(self, model: str) -> dict[str, Any] | None:
        """Return a copy of the catalog entry for `model` (after slot/alias expansion)."""
        resolved = self.resolve_slot(model)
        spec = self._models.get(resolved)
        if spec is None:
            return None
        return {
            "model": resolved,
            "lab": spec["lab"],
            "backend": spec["backend"],
            "efforts": list(spec["efforts"]),
            "min_cli": spec["min_cli"],
            "status": spec["status"],
        }

    def model_lab(self, model: str) -> str | None:
        info = self.model_info(model)
        return info["lab"] if info and info["lab"] else None

    def min_cli(self, model: str) -> str | None:
        info = self.model_info(model)
        return info["min_cli"] if info else None

    def efforts(self, model: str) -> tuple[str, ...]:
        info = self.model_info(model)
        return tuple(info["efforts"]) if info else ()

    def forbidden_models(self) -> frozenset[str]:
        return frozenset(m for m, spec in self._models.items() if spec["status"] == "forbidden")

    def active_models(self) -> dict[str, dict[str, Any]]:
        return {
            m: self.model_info(m)  # type: ignore[misc]
            for m, spec in self._models.items()
            if spec["status"] == "active"
        }

    def all_models(self) -> dict[str, dict[str, Any]]:
        return {m: self.model_info(m) for m in self._models}  # type: ignore[misc]

    def active_models_for_lab(self, lab: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                m
                for m, spec in self._models.items()
                if spec["status"] == "active" and spec["lab"] == lab
            )
        )

    def required_reviewers(self) -> dict[str, str]:
        """The one model per lab that may fill a required independent review.

        Being active for other work does not qualify a model for this seat.
        """
        reviewers = {
            "anthropic": self.resolve_slot("anthropic_required_review"),
            "openai": self.resolve_slot("openai_frontier"),
        }
        reviewers.update((("google", m) for m in self.active_models_for_lab("google")[:1]))
        active = self.active_models()
        return {lab: m for lab, m in reviewers.items()
                if m in active and active[m]["lab"] == lab}

    def is_forbidden(self, model: str) -> bool:
        try:
            resolved = self.resolve_slot(model)
        except ValueError:
            return False
        spec = self._models.get(resolved)
        return bool(spec and spec["status"] == "forbidden")

    def required_capabilities(self) -> tuple[str, ...]:
        return self._required_capabilities

    def model_aliases(self) -> dict[str, str]:
        return dict(self._aliases)

    def effort_cap(self, model: str) -> str:
        """Highest effort `model` may run at, or "" if no cap applies.

        Only Claude models have caps. One with no stated cap is held to xhigh,
        so a new release cannot reach `max` until the catalog says it may.
        """
        norm = _normalize_model_id(model or "")
        if not norm or "[" in norm:
            return _EFFORT_CAP_DEFAULT
        try:
            resolved = _normalize_model_id(self.resolve_slot(norm))
        except ValueError:
            resolved = norm
        caps = self._effort_caps
        if caps is None:
            caps = _packaged_catalog()._effort_caps or {}
        if resolved == norm and norm in ("sonnet", "anthropic_fast"):
            # The CLI resolves a bare alias itself, to a Sonnet this policy does
            # not name: hold it to the lowest cap any Sonnet has.
            return _lowest_effort([c for m, c in caps.items() if m.startswith("claude-sonnet-")])
        spec = self._models.get(resolved)
        if not _is_claude_id(resolved) and not (spec and spec["lab"] == "anthropic"):
            return ""
        # A dated spelling is held to its model's cap and never above the default.
        cap = caps.get(resolved) or _lowest_effort([caps.get(_undated(resolved), _EFFORT_CAP_DEFAULT)])
        if any(m.startswith(p) for m in (norm, resolved) for p in _EFFORT_CAP_MAX_REFUSED_PREFIXES):
            cap = _lowest_effort([cap])
        return cap

    def is_effort_capped(self, model: str, effort: str) -> bool:
        """Return True if `model` may not run at `effort`."""
        return _above_cap(effort, self.effort_cap(model))

    def _canonical(self, model: str) -> str:
        """Concrete undated ID for any spelling, alias or slot of a model."""
        resolved = _normalize_model_id(self.resolve_slot(_normalize_model_id(model)))
        undated = _undated(resolved)
        return _normalize_model_id(self.resolve_slot(undated))

    def lab_of(self, model: str) -> str:
        """Return the lab that made `model`. Raise ValueError if it is not certain."""
        if not isinstance(model, str) or not model.strip():
            raise ValueError("no model identity")
        identity = self._canonical(model)
        by_name = next((lab for lab, rx in _LAB_OF_MODEL_ID if rx.fullmatch(identity)), "")
        spec = self._models.get(identity)
        lab = (spec["lab"] if spec else "") or by_name
        if not lab:
            raise ValueError(f"unknown model identity {model!r}")
        if by_name and lab != by_name:
            raise ValueError(f"dispatch.models lists {identity} under lab {lab!r}, not {by_name!r}")
        return lab

    def same_lab(self, left: str, right: str) -> bool:
        """Return True if one lab made both models. Raise ValueError if unknown.

        A model may not review work from its own lab. `ic` applies the same rule
        (capability `producer_lab_exclusion`).
        """
        return self.lab_of(left) == self.lab_of(right)

    def tier_role(self, tier: str) -> str:
        """The role a tier belongs to, or "" if the policy has no such tier."""
        return str((self._tiers.get(tier) or {}).get("role") or "")

    def review_seat(self, role: str, model: str, producer: str) -> str:
        """Return the concrete ID if `model` may review `producer`'s work now.

        Raise ValueError otherwise. This reads the current policy, so it also
        holds for a decision that an older policy or an older `ic` made.
        """
        if role not in REVIEW_ROLES:
            raise ValueError(f"{role!r} is not a review role")
        identity = self._canonical(model)
        if identity not in self.active_models():
            raise ValueError(f"{model!r} is not an active model")
        pending = [self._roles.get(role), *(t for t in self._tiers if self.tier_role(t) == role)]
        seen: set[str] = set()
        seats: set[str] = set()
        while pending:
            tier = pending.pop()
            if not tier or tier in seen:
                continue
            seen.add(tier)
            spec = self._tiers.get(tier) or {}
            if self.tier_role(tier) in REVIEW_ROLES and spec.get("model"):
                seats.add(self._canonical(spec["model"]))
            pending.extend(spec.get("fallbacks") or [])
        if identity not in seats:
            raise ValueError(f"{identity} has no {role} seat in the current policy")
        if self.same_lab(identity, producer):
            raise ValueError(f"{identity} and producer {producer} come from the same lab")
        return identity

    def _review_roles_reachable(self, role: str) -> set[str]:
        """Roles of the tiers that `role` may resolve to, itself included."""
        found, seen = {role}, set()
        pending = [self._roles.get(role), *(t for t in self._tiers if self.tier_role(t) == role)]
        while pending:
            tier = pending.pop()
            if not tier or tier in seen:
                continue
            seen.add(tier)
            found.add(self.tier_role(tier))
            pending.extend((self._tiers.get(tier) or {}).get("fallbacks") or [])
        return found

    def admit_launch(
        self,
        role: str,
        model: str,
        producer: str = "",
        *,
        decision: Any = None,
        profile: Any = None,
        profile_ref: str = "",
        policy_sha256: str = "",
        effort: str = "",
    ) -> str:
        """Check a launch against its resolved decision; every launcher asks here.

        Return "" if nothing about the launch names a review role. Otherwise
        return the reviewer's concrete ID, or raise ValueError. A review needs:

        * the review role given as `role`: the round limit, the strict check of
          the served model and the review prompt all depend on it, so a role
          that only the decision names must not start a review;
        * every other role in the evidence reachable from that role;
        * a decision that itself names a producer, made under the current
          policy, and no producer model or lab anywhere in the evidence, nested
          profiles included, that differs from `producer`;
        * a current seat for the model, from another lab than the producer;
        * the effort in REVIEW_EFFORT, if the reviewer's lab has one.
        """
        decision = {} if decision is None else decision
        profile = {} if profile is None else profile
        if not isinstance(decision, dict) or not isinstance(profile, dict):
            raise ValueError("the resolved decision could not be read")
        requested: list[Any] = []
        selected: list[Any] = []
        for record in (decision, profile):
            requested.append(record.get("requested_role"))
            selected.append(record.get("role"))
            nested = record.get("profile")
            if nested is not None and not isinstance(nested, dict):
                raise ValueError("the resolved decision could not be read")
            selected.append((nested or {}).get("role"))
        for ref in (profile_ref, decision.get("profile_ref"), decision.get("resolved_profile_ref"),
                    profile.get("profile_ref")):
            if ref is not None and not isinstance(ref, str):
                raise ValueError("the resolved decision could not be read")
            selected.append(self.tier_role(ref or ""))
        requested = [r for r in requested if r not in (None, "")]
        selected = [r for r in selected if r not in (None, "")]
        if any(not isinstance(r, str) for r in requested + selected):
            raise ValueError("the resolved decision could not be read")
        reviews = [r for r in [role, *requested, *selected] if r in REVIEW_ROLES]
        if not reviews:
            return ""
        if role not in REVIEW_ROLES:
            raise ValueError(f"the decision is for a review; --role {reviews[0]} is required"
                             + (f", not {role}" if role else ""))
        for named in requested:
            if named != role:
                raise ValueError(f"--role {role} does not match the decision's role {named}")
        for named in selected:
            if named not in REVIEW_ROLES or named not in self._review_roles_reachable(role):
                raise ValueError(f"--role {role} does not match the decision's role {named}")
        if not producer:
            raise ValueError("--producer-identity is required")
        producer_lab = self.lab_of(producer)
        # A profile is not proof of who the decision was made for.
        if not any(decision.get(key) for key in ("producer_identity", "producer_model")):
            raise ValueError("the resolved decision does not name a producer; resolve the role again")
        for record in (decision, profile, decision.get("profile") or {}, profile.get("profile") or {}):
            for key in ("producer_identity", "producer_model"):
                named = record.get(key)
                if named not in (None, "") and (
                        not isinstance(named, str) or self._canonical(named) != self._canonical(producer)):
                    raise ValueError(f"the decision names another producer: {named}")
            if record.get("producer_lab") not in (None, "", producer_lab):
                raise ValueError(f"the decision names another producer lab: {record['producer_lab']}")
        if policy_sha256 and decision.get("policy_hash") != policy_sha256:
            raise ValueError("the routing policy changed after this decision; resolve the role again")
        reviewer = self.review_seat(role, model, producer)
        required = REVIEW_EFFORT.get(self.lab_of(reviewer))
        if required and effort != required:
            raise ValueError(f"{reviewer} must review at effort {required}, not {effort or 'unset'}")
        return reviewer

    def provider_fallback_problems(self) -> list[str]:
        """Return each dispatch.provider_fallbacks entry that cannot be used."""
        problems = []
        for requested, served in (self._provider_fallbacks or {}).items():
            spec = self._models.get(requested)
            if spec is None or spec["status"] != "active":
                state = spec["status"] if spec else "not listed"
                problems.append(f"requested model {requested} is {state}, not active, in dispatch.models")
                continue
            for model in served:
                try:
                    if self._canonical(model) == requested:
                        problems.append(f"{requested} falls back to itself")
                    elif self.is_forbidden(self._canonical(model)):
                        problems.append(f"{requested} may not fall back to forbidden model {model}")
                    elif self.lab_of(model) != self.lab_of(requested):
                        problems.append(f"{requested} may not fall back to another lab's model {model}")
                except ValueError as exc:
                    problems.append(f"{requested}: {exc}")
        return problems

    def is_provider_fallback(self, requested: str, served: str) -> bool:
        """Return True if the provider may serve `served` for `requested`."""
        source = self if self._provider_fallbacks is not None else _packaged_catalog()
        listing = self if self._models else _packaged_catalog()
        try:
            wanted = self._canonical(requested)
            got = _undated(served)
            if listing.is_forbidden(listing._canonical(got)):
                return False
        except ValueError:
            return False
        spec = listing._models.get(wanted)
        if spec is None or spec["status"] != "active":
            return False
        return got in (source._provider_fallbacks or {}).get(wanted, ())

    def claude_launch_model(self, model: str) -> str:
        """Return the concrete ID a direct Claude launch must name.

        Raise ValueError with the reason when the launch is refused. The CLI has
        its own meaning for aliases such as `opus`, so callers pass this ID and
        not the alias. A policy without dispatch.models has no list to check
        against, so the packaged catalog decides.
        """
        catalog = self if self._models else _packaged_catalog()
        norm = _normalize_model_id(model or "")
        resolved = _normalize_model_id(self.resolve_slot(norm))
        if resolved not in catalog._models:
            resolved = _normalize_model_id(catalog.resolve_slot(resolved))
        where = catalog.policy_path or "routing catalog"
        spec = catalog._models.get(resolved)
        if spec is None:
            raise ValueError(f"model '{model}' is not listed in dispatch.models of {where}")
        if spec["status"] != "active":
            raise ValueError(f"model '{model}' is {spec['status']}, not active, in dispatch.models of {where}")
        if spec["lab"] != "anthropic":
            raise ValueError(f"model '{model}' is not a Claude model in dispatch.models of {where}")
        tag = _CONTEXT_TAG.search(model.strip().lower())
        return resolved + (tag.group() if tag else "")


@functools.lru_cache(maxsize=1)
def _packaged_catalog() -> ModelCatalog:
    """The catalog shipped with this checkout, for policies that lack a section."""
    return ModelCatalog.load(DEFAULT_POLICY_PATH)


def _lowest_effort(caps: list[str]) -> str:
    """The lowest of `caps`, and never above the default cap."""
    return min([*caps, _EFFORT_CAP_DEFAULT], key=_EFFORT_ORDER.index)


def _above_cap(effort: str, cap: str) -> bool:
    effort = (effort or "").strip().lower()
    if not cap or effort not in _EFFORT_ORDER:
        return False
    return _EFFORT_ORDER.index(effort) > _EFFORT_ORDER.index(cap)


def effort_cap(model: str, policy_path: str | Path | None = None) -> str:
    """The model's cap, even if policy loading fails or slots move."""
    for path in (policy_path, DEFAULT_POLICY_PATH):
        try:
            return load_catalog(path).effort_cap(model)
        except (OSError, ValueError):
            continue
    norm = _normalize_model_id(model or "")
    claude = not norm or "[" in norm or norm in ("sonnet", "anthropic_fast") or _is_claude_id(norm)
    return _EFFORT_CAP_DEFAULT if claude else ""


def is_effort_capped(
    model: str, effort: str, policy_path: str | Path | None = None
) -> bool:
    return _above_cap(effort, effort_cap(model, policy_path))


def load_catalog(policy_path: str | Path | None = None) -> ModelCatalog:
    return ModelCatalog.load(policy_path)


def resolve_slot(name: str, policy_path: str | Path | None = None) -> str:
    return load_catalog(policy_path).resolve_slot(name)


def model_info(model: str, policy_path: str | Path | None = None) -> dict[str, Any] | None:
    return load_catalog(policy_path).model_info(model)


def claude_launch_model(model: str, policy_path: str | Path | None = None) -> str:
    return load_catalog(policy_path).claude_launch_model(model)


def claude_launch_args(
    model: str, effort: str = "", policy_path: str | Path | None = None
) -> tuple[str, str]:
    """The concrete model and the effort that a direct Claude launch must name.

    A capped model gets its cap, or high if that is lower, when the caller names
    no effort, because the host's own default may be above the cap. The effort is empty for a model that may
    run at any effort. Raise ValueError if the model or the effort is refused.
    """
    resolved = claude_launch_model(model, policy_path)
    effort, cap = (effort or "").strip().lower(), effort_cap(resolved, policy_path)
    if effort and effort not in _EFFORT_ORDER:
        raise ValueError(f"unknown effort {effort!r}")
    if _above_cap(effort, cap):
        raise ValueError(f"{resolved} may not run above {cap} effort, asked for {effort}")
    if not effort and cap and cap != _EFFORT_ORDER[-1]:
        effort = _lowest_effort([cap, "high"])
    return resolved, effort


def forbidden_models(policy_path: str | Path | None = None) -> frozenset[str]:
    return load_catalog(policy_path).forbidden_models()


def active_models(policy_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    return load_catalog(policy_path).active_models()


def active_models_for_lab(lab: str, policy_path: str | Path | None = None) -> tuple[str, ...]:
    return load_catalog(policy_path).active_models_for_lab(lab)


def required_capabilities(policy_path: str | Path | None = None) -> tuple[str, ...]:
    return load_catalog(policy_path).required_capabilities()


def admit_launch(launch: Any, policy_path: str | Path | None = None) -> str:
    """`ModelCatalog.admit_launch` for the policy file in use, bound to its hash."""
    if not isinstance(launch, dict):
        raise ValueError("the launch could not be read")
    path = resolve_policy_path(policy_path)
    return load_catalog(path).admit_launch(
        launch.get("role") or "",
        launch.get("model") or "",
        launch.get("producer") or "",
        decision=launch.get("decision"),
        profile=launch.get("profile"),
        profile_ref=launch.get("profile_ref") or "",
        policy_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        effort=launch.get("effort") or "",
    )


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", default=None, help="Explicit routing.yaml path")
    sub = parser.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--policy", default=argparse.SUPPRESS, help="Explicit routing.yaml path")

    p_resolve = sub.add_parser("resolve-slot", parents=[common], help="Resolve a slot or alias name to its concrete model ID")
    p_resolve.add_argument("name")

    p_info = sub.add_parser("model-info", parents=[common], help="Print catalog metadata for a model or slot")
    p_info.add_argument("model")
    p_info.add_argument("--json", action="store_true")

    p_caps = sub.add_parser("required-capabilities", parents=[common], help="Print dispatch.required_capabilities")
    p_caps.add_argument("--json", action="store_true")

    p_active = sub.add_parser("active-models", parents=[common], help="List active models in dispatch.models")
    p_active.add_argument("--json", action="store_true")

    p_forbidden = sub.add_parser("forbidden-models", parents=[common], help="List forbidden models in dispatch.models")
    p_forbidden.add_argument("--json", action="store_true")

    p_cap = sub.add_parser("effort-capped", parents=[common], help="Exit 0 if the model may not run at the effort, 3 if it may")
    p_cap.add_argument("model")
    p_cap.add_argument("effort")

    p_capval = sub.add_parser("effort-cap", parents=[common], help="Print the highest effort the model may run at; nothing if it has no cap")
    p_capval.add_argument("model")

    p_launch = sub.add_parser("check-claude-launch", parents=[common], help="Print the concrete ID to launch, or exit 1 with the reason the launch is refused")
    p_launch.add_argument("model")

    p_args = sub.add_parser("claude-launch-args", parents=[common], help="Print the --model and --effort arguments for a direct Claude launch, one word per line, or exit 1 with the reason it is refused")
    p_args.add_argument("model")
    p_args.add_argument("effort", nargs="?", default="")

    p_seat = sub.add_parser("review-seat", parents=[common], help="Exit 0 if the current policy lets the model review the producer's work, else print the reason")
    p_seat.add_argument("role")
    p_seat.add_argument("model")
    p_seat.add_argument("producer")

    p_admit = sub.add_parser("admit-launch", parents=[common], help="Check a launch, given as a JSON object on stdin, against its resolved decision; print the reviewer's ID if it is a review")

    p_tier = sub.add_parser("tier-role", parents=[common], help="Print the role a dispatch tier belongs to; nothing for an unknown tier")
    p_tier.add_argument("tier")

    p_lab = sub.add_parser("different-lab", parents=[common], help="Exit 0 if two labs made the models, 3 if one lab did, 1 if a lab is unknown")
    p_lab.add_argument("left")
    p_lab.add_argument("right")

    args = parser.parse_args(argv)
    if args.cmd == "effort-capped":
        return 0 if is_effort_capped(args.model, args.effort, args.policy) else 3
    if args.cmd == "effort-cap":
        print(effort_cap(args.model, args.policy))
        return 0
    try:
        catalog = load_catalog(args.policy)
        if args.cmd == "resolve-slot":
            print(catalog.resolve_slot(args.name))
            return 0
        if args.cmd == "check-claude-launch":
            print(catalog.claude_launch_model(args.model))
            return 0
        if args.cmd == "claude-launch-args":
            model, effort = claude_launch_args(args.model, args.effort, args.policy)
            print("\n".join(["--model", model, *(["--effort", effort] if effort else [])]))
            return 0
        if args.cmd == "review-seat":
            print(catalog.review_seat(args.role, args.model, args.producer))
            return 0
        if args.cmd == "admit-launch":
            print(admit_launch(json.load(sys.stdin), args.policy))
            return 0
        if args.cmd == "tier-role":
            print(catalog.tier_role(args.tier))
            return 0
        if args.cmd == "different-lab":
            return 3 if catalog.same_lab(args.left, args.right) else 0
        if args.cmd == "model-info":
            info = catalog.model_info(args.model)
            if info is None:
                print(f"model_catalog: unknown model {args.model!r}", file=sys.stderr)
                return 1
            print(json.dumps(info, sort_keys=True))
            return 0
        if args.cmd == "required-capabilities":
            caps = list(catalog.required_capabilities())
            if args.json:
                print(json.dumps(caps))
            else:
                for cap in caps:
                    print(cap)
            return 0
        if args.cmd == "active-models":
            active = catalog.active_models()
            if args.json:
                print(json.dumps(active, sort_keys=True))
            else:
                for m in sorted(active):
                    print(m)
            return 0
        if args.cmd == "forbidden-models":
            forb = sorted(catalog.forbidden_models())
            if args.json:
                print(json.dumps(forb))
            else:
                for m in forb:
                    print(m)
            return 0
    except (OSError, ValueError) as exc:
        print(f"model_catalog: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(_main())
