#!/usr/bin/env python3
"""Offer a confined authoring slice after canonical role resolution."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


DECLINED = 10
BUSY = 75
MODEL = "gemini-4-neon"
BRANCH = "neon-code-slice"
GIT_ENV = {
    "PATH": os.defpath,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "file",
    "GIT_COMMITTER_NAME": "Neon dispatch",
    "GIT_COMMITTER_EMAIL": "dispatch@neon-executor.invalid",
}


def offered(coordinator, bead):
    args = ["executor-headroom", "pick", "--json", "--coordinator", coordinator]
    if bead:
        args.extend(("--bead", bead))
    try:
        result = subprocess.run(args, capture_output=True, check=True, timeout=30)
        decision = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return (isinstance(decision, dict) and decision.get("provider") == "neon"
            and decision.get("spawn") is True and decision.get("coordinator") == coordinator)


def git(*args, cwd):
    return subprocess.run(
        ["git", "-c", "advice.detachedHead=false", *map(str, args)], cwd=cwd, env=GIT_ENV,
        check=True, stdout=subprocess.PIPE, text=True, timeout=120,
    ).stdout.strip()


def run_slice(receipt, source, prompt, output, storage, coordinator, bead):
    if not prompt.is_file() or not prompt.stat().st_size:
        raise ValueError("prompt must be a nonempty regular file")
    if not output.parent.is_dir() or output.exists() or output.is_symlink():
        raise ValueError("Neon requires a new output file in an existing directory")
    run = Path(tempfile.mkdtemp(prefix="neon-authoring-", dir=storage))
    checkout = run / "checkout"
    git("clone", "--quiet", "--no-local", "--depth=1", "--no-tags", "--template=",
        "--", source, checkout, cwd=run)
    git("remote", "remove", "origin", cwd=checkout)
    base = git("rev-parse", "HEAD", cwd=checkout)
    evidence = run / "evidence"
    # An applied policy can expire or change while the source is being copied.
    if not offered(coordinator, bead):
        shutil.rmtree(run)
        return DECLINED
    result = subprocess.run(["neon-executor", "run", str(checkout), str(prompt),
                             str(evidence), "--effort", receipt["reasoning_effort"]], check=False)
    if result.returncode:
        return BUSY if result.returncode == BUSY else 1
    patch = evidence / "patch.diff"
    git("switch", "--quiet", "-c", BRANCH, cwd=checkout)
    git("am", "--quiet", "--no-gpg-sign", patch, cwd=checkout)
    receipt.update(
        source_head=base, head=git("rev-parse", "HEAD", cwd=checkout),
        branch=BRANCH, checkout=str(checkout), patch=str(patch),
    )
    with output.open("x", encoding="utf-8") as stream:
        print(json.dumps(receipt), file=stream)
    return 0


def main():
    role, source, prompt, output, bead, dry_run = sys.argv[1:]
    route = json.load(sys.stdin)
    profile = route["profile"]
    policy_hash = route.get("policy_hash")
    if route.get("requested_role") != role or not policy_hash:
        raise ValueError("canonical role resolution is missing its role or policy hash")
    # The canonical resolver determines the frontier floor before the picker can offer Neon.
    if route.get("frontier_required") is not False:
        return DECLINED
    effort = profile.get("reasoning_effort")
    if effort not in ("medium", "high", "xhigh"):
        return DECLINED
    coordinator = os.environ.get("BB_THREAD_ID")
    storage = Path(os.environ.get("CLAVAIN_NEON_SCRATCH_DIR", ""))
    if (not coordinator or not storage.is_absolute() or not storage.is_dir()
            or not shutil.which("neon-executor") or not offered(coordinator, bead)):
        return DECLINED
    receipt = dict(role=role, backend="neon-executor", producer_identity=MODEL, reasoning_effort=effort,
                   policy_hash=policy_hash, reviewer_labs=["anthropic", "openai"])
    if dry_run == "true":
        print(json.dumps(dict(receipt, dry_run=True)))
        return 0
    return run_slice(receipt, Path(source).resolve(strict=True), Path(prompt).resolve(strict=True),
                     Path(output).absolute(), storage, coordinator, bead)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"neon authoring: {exc}")
