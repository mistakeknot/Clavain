#!/usr/bin/env -S python3 -IB
"""Executable entry point for Elench dynamic routing preview, shadow calibration, and posteriors.

Zero network calls, zero provider spend in --preview mode, and zero live policy mutations.
Wraps scripts/elench/cli.py so Clavain skills and hooks can invoke:

    python3 "$CLAVAIN_ROOT/scripts/elench-route.py" route --preview --request <json> --markdown
"""

from __future__ import annotations

from pathlib import Path
import sys

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
sys.path.insert(0, _SCRIPTS_DIR)
try:
    from elench.cli import main
finally:
    if sys.path and sys.path[0] == _SCRIPTS_DIR:
        sys.path.pop(0)


if __name__ == "__main__":
    raise SystemExit(main())
