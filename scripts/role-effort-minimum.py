#!/usr/bin/env python3
"""Print the strictest dispatch.role_effort_minimums entry for the given roles.

Usage: role-effort-minimum.py POLICY ROLE [ROLE ...]

Prints the strictest minimum effort declared for any named role (empty output
when none of them declares one) and exits 0. Exits 2 when the policy cannot be
read or the key has a shape this reader does not understand, so the caller
fails closed instead of treating a minimum it could not read as absent.

Intercore enforces the same key when it supports it; dispatch.sh calls this
reader so that an older ic, which ignores the key, cannot lower a role's
effort on the governed path (bead mk-cm1up.2.1). pyyaml is used when present;
otherwise a block-style reader handles the documented layout.
"""

import re
import sys

RANKS = {"low": 1, "medium": 2, "high": 3, "xhigh": 4}


class PolicyShapeError(Exception):
    pass


def _validate(minimums):
    if minimums is None:
        return {}
    if not isinstance(minimums, dict):
        raise PolicyShapeError("dispatch.role_effort_minimums must be a mapping")
    out = {}
    for role, effort in minimums.items():
        if not isinstance(role, str) or not isinstance(effort, str) or effort not in RANKS:
            raise PolicyShapeError(f"invalid role_effort_minimums entry {role!r}: {effort!r}")
        out[role] = effort
    return out


def _load_yaml(text):
    import yaml  # noqa: PLC0415 - optional dependency

    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise PolicyShapeError("policy root is not a mapping")
    dispatch = data.get("dispatch") or {}
    if not isinstance(dispatch, dict):
        raise PolicyShapeError("dispatch section is not a mapping")
    return _validate(dispatch.get("role_effort_minimums"))


_TOP = re.compile(r"^([A-Za-z_][\w-]*):\s*(#.*)?$")
_KEY = re.compile(r"^  role_effort_minimums:(.*)$")
_ENTRY = re.compile(r"^    ([A-Za-z0-9_-]+):\s*([A-Za-z]+)\s*(#.*)?$")
# A quoted key is valid YAML that the patterns above do not match; it would
# read as an absent declaration, so it is refused instead. Other spellings
# still read as absent, and dispatch.sh refuses an exact-seat role whose
# minimum it cannot positively establish.
_QUOTED_KEY = re.compile(r"""^\s*(["'])(dispatch|role_effort_minimums)\1\s*:""")


def _load_block(text):
    in_dispatch = in_block = False
    found = False
    minimums = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if _QUOTED_KEY.match(line):
            raise PolicyShapeError(f"quoted key is not read: {stripped!r}")
        if indent == 0:
            in_block = False
            top = _TOP.match(line)
            in_dispatch = bool(top and top.group(1) == "dispatch")
            continue
        if not in_dispatch:
            continue
        key = _KEY.match(line)
        if key:
            rest = key.group(1).strip()
            if rest and not rest.startswith("#"):
                raise PolicyShapeError("role_effort_minimums must use block style")
            if found:
                raise PolicyShapeError("role_effort_minimums is declared twice")
            in_block = found = True
            continue
        if in_block:
            if indent <= 2:
                in_block = False
                continue
            entry = _ENTRY.match(line)
            if not entry:
                raise PolicyShapeError(f"unreadable role_effort_minimums line: {stripped!r}")
            minimums[entry.group(1)] = entry.group(2)
    return _validate(minimums)


def main(argv):
    if len(argv) < 3:
        print("usage: role-effort-minimum.py POLICY ROLE [ROLE ...]", file=sys.stderr)
        return 2
    policy, roles = argv[1], argv[2:]
    try:
        with open(policy, encoding="utf-8") as fh:
            text = fh.read()
        try:
            minimums = _load_yaml(text)
        except ImportError:
            minimums = _load_block(text)
    except (OSError, PolicyShapeError, ValueError) as exc:
        print(f"role-effort-minimum: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - any parse failure fails closed
        print(f"role-effort-minimum: cannot read {policy}: {exc}", file=sys.stderr)
        return 2
    declared = [minimums[r] for r in roles if r in minimums]
    if declared:
        print(max(declared, key=RANKS.__getitem__))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
