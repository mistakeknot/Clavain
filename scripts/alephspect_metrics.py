#!/usr/bin/env -S python3 -IB
"""Backwards-compatible shim for elench_metrics (Elench, formerly Alephspect)."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import elench_metrics as _elench
finally:
    sys.path.pop(0)

from elench_metrics import *  # noqa: F401,F403

if __name__ == "__main__":
    raise SystemExit(_elench.main())
