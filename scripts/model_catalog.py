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
_EFFORT_CAP_VALUES = frozenset({"xhigh", "max"})
# mk-hpwq: permanent per-model safety cap (Sonnet 5.5 is capped at xhigh; max refused
# regardless of which model anthropic_fast currently targets, whether a policy has slots,
# or what dispatch.model_effort_caps says). Every other cap is catalog data.
_EFFORT_CAP_MAX_REFUSED_PREFIXES = ("claude-sonnet-5-5",)  # mk-hpwq


def _normalize_model_id(name: str) -> str:
    """Normalize a model/alias spelling (strip provider prefix and bracket suffix)."""
    norm = name.strip().lower()
    for prefix in ("anthropic/", "openai/", "claude:", "codex:"):
        if norm.startswith(prefix):
            norm = norm[len(prefix):]
            break
    if "[" in norm:
        norm = norm.split("[", 1)[0]
    return norm.strip()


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


def same_claude_line(left: str, right: str) -> bool:
    """Return True if both models are Claude versions of one line, such as Opus.

    Two versions of one line are not independent of each other. `ic` applies the
    same rule when it excludes a producer from its own review.
    """
    line = _claude_line(left)
    return bool(line) and line == _claude_line(right)


def _claude_line(model: str) -> str:
    """Return "opus" for any dated or numbered Claude Opus ID; "" for other labs."""
    head, *segments = _normalize_model_id(model).lower().split("-")
    if head != "claude":
        return ""
    return next((s for s in segments if s and not s[0].isdigit()), "")


def _undated(model: str) -> str:
    """Drop the release date that a provider may add to the ID it reports."""
    return re.sub(r"-20\d{6}$", "", _normalize_model_id(model))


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
        if not isinstance(model, str) or cap not in _EFFORT_CAP_VALUES:
            raise ValueError(
                f"dispatch.model_effort_caps.{model} must be one of {sorted(_EFFORT_CAP_VALUES)}, got {cap!r}"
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
    ) -> None:
        self._models = models
        self._aliases = aliases
        self._required_capabilities = required_capabilities
        self.policy_path = policy_path
        self._effort_caps = effort_caps
        self._provider_fallbacks = provider_fallbacks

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

    def is_effort_capped(self, model: str, effort: str) -> bool:
        """Return True if `model` may not run at `effort`.

        Only `max` is ever capped, and only for Claude models. A Claude model
        with no stated cap is capped, so a new release cannot reach `max` until
        the catalog says it may.
        """
        if (effort or "").strip().lower() != "max":
            return False
        norm = _normalize_model_id(model or "")
        if not norm:
            return True
        try:
            resolved = _normalize_model_id(self.resolve_slot(norm))
        except ValueError:
            resolved = norm
        if any(m.startswith(p) for m in (norm, resolved) for p in _EFFORT_CAP_MAX_REFUSED_PREFIXES):
            return True
        if resolved == norm and norm in ("sonnet", "anthropic_fast"):
            return True
        spec = self._models.get(resolved)
        if not _is_claude_id(resolved) and not (spec and spec["lab"] == "anthropic"):
            return False
        caps = self._effort_caps
        if caps is None:
            caps = _packaged_catalog()._effort_caps or {}
        return caps.get(resolved) != "max"

    def is_provider_fallback(self, requested: str, served: str) -> bool:
        """Return True if the provider may serve `served` for `requested`."""
        pairs = self._provider_fallbacks
        if pairs is None:
            pairs = _packaged_catalog()._provider_fallbacks or {}
        try:
            wanted = _normalize_model_id(self.resolve_slot(_normalize_model_id(requested)))
        except ValueError:
            return False
        return _undated(served) in pairs.get(wanted, ())

    def claude_launch_refusal(self, model: str) -> str | None:
        """Return why a direct Claude launch of `model` is refused, or None.

        A policy without dispatch.models has no list to check against, so the
        packaged catalog decides.
        """
        catalog = self if self._models else _packaged_catalog()
        norm = _normalize_model_id(model or "")
        try:
            resolved = _normalize_model_id(self.resolve_slot(norm))
            if resolved not in catalog._models:
                resolved = _normalize_model_id(catalog.resolve_slot(resolved))
        except ValueError as exc:
            return str(exc)
        where = catalog.policy_path or "routing catalog"
        spec = catalog._models.get(resolved)
        if spec is None:
            return f"model '{model}' is not listed in dispatch.models of {where}"
        if spec["status"] != "active":
            return f"model '{model}' is {spec['status']}, not active, in dispatch.models of {where}"
        if spec["lab"] != "anthropic":
            return f"model '{model}' is not a Claude model in dispatch.models of {where}"
        return None


@functools.lru_cache(maxsize=1)
def _packaged_catalog() -> ModelCatalog:
    """The catalog shipped with this checkout, for policies that lack a section."""
    return ModelCatalog.load(DEFAULT_POLICY_PATH)


def is_effort_capped(
    model: str, effort: str, policy_path: str | Path | None = None
) -> bool:
    """Enforce the effort cap even if policy loading fails or slots move."""
    if (effort or "").strip().lower() != "max":
        return False
    norm = _normalize_model_id(model or "")
    if not norm:
        return True
    for path in (policy_path, DEFAULT_POLICY_PATH):
        try:
            return load_catalog(path).is_effort_capped(model, effort)
        except (OSError, ValueError):
            continue
    return norm in ("sonnet", "anthropic_fast") or _is_claude_id(norm)


def load_catalog(policy_path: str | Path | None = None) -> ModelCatalog:
    return ModelCatalog.load(policy_path)


def resolve_slot(name: str, policy_path: str | Path | None = None) -> str:
    return load_catalog(policy_path).resolve_slot(name)


def model_info(model: str, policy_path: str | Path | None = None) -> dict[str, Any] | None:
    return load_catalog(policy_path).model_info(model)


def forbidden_models(policy_path: str | Path | None = None) -> frozenset[str]:
    return load_catalog(policy_path).forbidden_models()


def active_models(policy_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    return load_catalog(policy_path).active_models()


def active_models_for_lab(lab: str, policy_path: str | Path | None = None) -> tuple[str, ...]:
    return load_catalog(policy_path).active_models_for_lab(lab)


def required_capabilities(policy_path: str | Path | None = None) -> tuple[str, ...]:
    return load_catalog(policy_path).required_capabilities()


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

    p_launch = sub.add_parser("check-claude-launch", parents=[common], help="Exit 1 with the reason if a direct Claude launch of the model is refused")
    p_launch.add_argument("model")

    p_line = sub.add_parser("same-line", parents=[common], help="Exit 0 if both models are versions of one Claude line, 3 if not")
    p_line.add_argument("left")
    p_line.add_argument("right")

    args = parser.parse_args(argv)
    if args.cmd == "same-line":
        return 0 if same_claude_line(args.left, args.right) else 3
    if args.cmd == "effort-capped":
        return 0 if is_effort_capped(args.model, args.effort, args.policy) else 3
    try:
        catalog = load_catalog(args.policy)
        if args.cmd == "resolve-slot":
            print(catalog.resolve_slot(args.name))
            return 0
        if args.cmd == "check-claude-launch":
            refusal = catalog.claude_launch_refusal(args.model)
            if refusal:
                print(refusal, file=sys.stderr)
                return 1
            return 0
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
