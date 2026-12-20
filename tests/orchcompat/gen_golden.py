#!/usr/bin/env python3
"""Regenerate the roster or contract goldens.

    python3 tests/orchcompat/gen_golden.py --roster       # roster_config.json
    python3 tests/orchcompat/gen_golden.py --contract     # contract_render.json

Role resolution and dry-run dispatch are verified semantically against
config/routing.yaml and scripts/model_catalog.py (tests/orchcompat/test_role_resolution.py,
tests/orchcompat/test_dispatch_args.py, and tests/structural/test_routing_contracts.py)
rather than raw SHA-256 byte-pinned golden tables.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orchlib as o  # noqa: E402

ROSTER_FILE = o.GOLDEN / "roster_config.json"
CONTRACT_FILE = o.GOLDEN / "contract_render.json"


def main(argv):
    if argv[:1] == ["--roster"]:
        ROSTER_FILE.write_text(json.dumps(o.roster_facts(), indent=1, sort_keys=True) + "\n")
        print("wrote", ROSTER_FILE)
        return
    if argv[:1] == ["--contract"]:
        with tempfile.TemporaryDirectory() as tmp:
            CONTRACT_FILE.write_text(json.dumps(o.contract_cases(tmp), indent=1, sort_keys=True) + "\n")
        print("wrote", CONTRACT_FILE)
        return
    sys.exit("gen_golden: pass --roster or --contract (role/dispatch tests are semantic)")


if __name__ == "__main__":
    main(sys.argv[1:])
