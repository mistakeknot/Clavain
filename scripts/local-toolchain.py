#!/usr/bin/env python3
"""Install and check the locally installed clavain-cli and ic against their sources.

Why: ~/.local/bin pins shadow the Clavain plugin's release-verified binary, and a
hand-built ic says nothing about which source it came from. Running from a stale
binary hides real behavior (for example a goal-mint fix that never reached PATH).

  status [--json] [--clavain DIR] [--intercore DIR]
      Read each binary's embedded build revision (go version -m), compare it with
      the installed plugin's release manifest and the given source checkouts, and
      flag drift and shadowing. Exit 0 in sync, 1 drift, 3 cannot check.
  install-cli --from plugin [--dry-run]
      Point the clavain-cli entry at the installed plugin's wrapper after checking
      the darwin binary's sha256 against the plugin's release manifest.
  install-cli --from source --sylveste-root DIR [--allow-dirty] [--dry-run]
      Build os/Clavain/cmd/clavain-cli and install it with its config/ and
      scripts/ into a versioned prefix, with a manifest naming both revisions.
  install-ic --intercore DIR [--allow-dirty] [--dry-run]
      Build cmd/ic with its commit stamped and install it into a versioned prefix.
  rollback cli|ic
      Restore the entry that the last install replaced.

Each install writes the new entry beside the old and renames it into place, so a
reader sees the old or the new entry, never a partial one. It runs no installer
and changes nothing outside the entry, its prefix and the state file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
BIN_DIR = Path(os.environ.get("LOCAL_TOOLCHAIN_BIN_DIR", HOME / ".local/bin"))
SHARE = Path(os.environ.get("LOCAL_TOOLCHAIN_SHARE_DIR", HOME / ".local/share"))
CLI_PREFIX_ROOT = SHARE / "clavain/mac-consumers"
IC_PREFIX_ROOT = SHARE / "intercore/builds"
STATE = SHARE / "clavain/local-toolchain/state.json"
PLUGINS = Path(os.environ.get("CLAUDE_PLUGINS_DIR", HOME / ".claude/plugins"))
PLUGIN_KEY = "clavain@interagency-marketplace"
GO = os.environ.get("LOCAL_TOOLCHAIN_GO", "go")

EXIT_OK, EXIT_DRIFT, EXIT_UNAVAILABLE = 0, 1, 3


class Unavailable(Exception):
    """The check could not look; says nothing about drift (exit 3)."""


def run(cmd: list[str], cwd: Path | None = None) -> str:
    return subprocess.run(cmd, cwd=cwd, check=True, text=True, capture_output=True).stdout


def git(repo: Path, *args: str) -> str:
    return run(["git", "-C", str(repo), *args]).strip()


def follow_wrapper(path: Path) -> Path:
    """Resolve symlinks and small `exec "<target>"` shell wrappers to the real binary."""
    seen = set()
    path = path.resolve()
    while path not in seen:
        seen.add(path)
        try:
            head = path.read_bytes()[:4096]
        except OSError:
            return path
        if not head.startswith(b"#!"):
            return path
        m = re.search(rb'^exec "([^"$]+)" "\$@"', head, re.M)
        if not m:
            return path  # a script that chooses its binary at run time
        path = Path(m.group(1).decode()).resolve()
    return path


def is_script(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(2) == b"#!"
    except OSError:
        return False


def build_revision(binary: Path) -> dict:
    """Source revision from the binary's Go build info: ldflags stamp first, then vcs.*."""
    try:
        out = run([GO, "version", "-m", str(binary)])
    except (OSError, subprocess.CalledProcessError) as e:
        raise Unavailable(f"cannot read build info of {binary}: {e}") from e
    info = {"binary": str(binary), "revision": None, "modified": None, "source": None}
    m = re.search(r"-X main\.buildCommit=([0-9a-f]{7,40})", out)
    if m:
        info.update(revision=m.group(1), source="ldflags")
    m = re.search(r"vcs\.revision=([0-9a-f]{40})", out)
    if m and not info["revision"]:
        info.update(revision=m.group(1), source="vcs")
    m = re.search(r"vcs\.modified=(true|false)", out)
    if m:
        info["modified"] = m.group(1) == "true"
    return info


def installed_plugin() -> dict | None:
    path = PLUGINS / "installed_plugins.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    entries = (data.get("plugins") or data).get(PLUGIN_KEY) or []
    return entries[0] if entries else None


def plugin_release(plugin: dict) -> dict:
    root = Path(plugin["installPath"])
    manifest = json.loads((root / "bin/release-manifest.json").read_text())
    return {"root": root, "manifest": manifest}


def platform_key() -> str:
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    return f"{sys.platform.replace('linux2', 'linux')}-{arch}"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def relation(repo: Path | None, rev: str | None, ref: str = "origin/main") -> dict:
    """How rev relates to ref in repo: behind count, or unknown."""
    if not repo or not rev:
        return {"ref": ref, "behind": None}
    try:
        git(repo, "cat-file", "-e", f"{rev}^{{commit}}")
        behind = int(git(repo, "rev-list", "--count", f"{rev}..{ref}"))
        ahead = int(git(repo, "rev-list", "--count", f"{ref}..{rev}"))
        return {"ref": ref, "ref_revision": git(repo, "rev-parse", ref), "behind": behind, "ahead": ahead}
    except (subprocess.CalledProcessError, ValueError):
        return {"ref": ref, "behind": None, "note": f"{rev[:12]} not found in {repo}"}


def path_entries(name: str) -> list[Path]:
    seen, found = set(), []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = Path(d or ".") / name
        if p.is_file() and os.access(p, os.X_OK) and p.resolve() not in seen:
            seen.add(p.resolve())
            found.append(p)
    return found


def status(args) -> int:
    report: dict = {"problems": [], "unavailable": []}
    clavain = Path(args.clavain) if args.clavain else None
    intercore = Path(args.intercore) if args.intercore else None

    plugin = installed_plugin()
    release = None
    if plugin is None:
        report["unavailable"].append(f"no {PLUGIN_KEY} in {PLUGINS}/installed_plugins.json")
    else:
        try:
            release = plugin_release(plugin)
        except (OSError, ValueError, KeyError) as e:
            report["unavailable"].append(f"plugin release manifest unreadable: {e}")
    report["plugin"] = {
        "version": plugin and plugin.get("version"),
        "install_path": plugin and plugin.get("installPath"),
        "release_revision": release and release["manifest"].get("source_revision"),
    }
    if plugin and clavain and (clavain / ".claude-plugin/plugin.json").exists():
        src_version = json.loads((clavain / ".claude-plugin/plugin.json").read_text()).get("version")
        report["plugin"]["source_version"] = src_version
        if src_version != plugin.get("version"):
            report["problems"].append(f"plugin {plugin.get('version')} installed, source declares {src_version}")

    for name, repo in (("clavain-cli", clavain), ("ic", intercore)):
        entries = []
        for p in path_entries(name):
            target = follow_wrapper(p)
            platform_bin = target.parent / f"{name}-go-{platform_key()}"
            if is_script(target) and platform_bin.exists():
                target = platform_bin  # the plugin wrapper picks its platform binary at run time
            try:
                info = build_revision(target) if not is_script(target) else {
                    "binary": str(target), "revision": None, "source": "script"}
            except Unavailable as e:
                info = {"binary": str(target), "revision": None, "error": str(e)}
            entries.append({"entry": str(p), **info, "vs_source": relation(repo, info.get("revision"))})
        report[name] = entries
        if not entries:
            report["unavailable"].append(f"{name} not on PATH")
            continue
        first = entries[0]
        if first.get("modified"):
            report["problems"].append(f"{name}: {first['entry']} was built from a modified tree")
        behind = first["vs_source"].get("behind")
        if behind:
            report["problems"].append(f"{name}: {first['entry']} is {behind} commits behind {first['vs_source']['ref']}")
        if name == "clavain-cli" and release and first.get("revision"):
            rel_rev = release["manifest"].get("source_revision")
            if first["revision"] != rel_rev and str(release["root"]) not in first["entry"]:
                older = relation(repo, first["revision"], rel_rev) if repo else {"behind": None}
                note = f" ({older['behind']} commits older)" if older.get("behind") else ""
                report["problems"].append(
                    f"clavain-cli: {first['entry']} ({first['revision'][:12]}) shadows the plugin's "
                    f"release binary ({rel_rev[:12]}){note}")

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        p = report["plugin"]
        print(f"plugin  {p['version']}  release {str(p['release_revision'])[:12]}  {p['install_path']}")
        for name in ("clavain-cli", "ic"):
            for i, e in enumerate(report.get(name, [])):
                rel = e["vs_source"]
                pos = "behind=?" if rel.get("behind") is None else f"behind {rel['ref']}={rel['behind']}"
                mark = "*" if i == 0 else " "
                print(f"{mark}{name:11} {str(e.get('revision'))[:12]:12} {pos:24} {e['entry']}")
        for msg in report["problems"]:
            print(f"DRIFT  {msg}")
        for msg in report["unavailable"]:
            print(f"UNAVAILABLE  {msg}")
    if report["problems"]:
        return EXIT_DRIFT
    return EXIT_UNAVAILABLE if report["unavailable"] else EXIT_OK


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"history": []}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.replace(tmp, STATE)


def snapshot_entry(entry: Path) -> dict:
    """Record what an entry is now, so rollback can restore it byte for byte."""
    if entry.is_symlink():
        return {"kind": "symlink", "target": os.readlink(entry)}
    if entry.exists():
        keep = entry.parent / f".{entry.name}.replaced-{dt.datetime.now().strftime('%Y%m%dT%H%M%S')}"
        shutil.copy2(entry, keep)
        return {"kind": "file", "copy": str(keep)}
    return {"kind": "absent"}


def swap_entry(entry: Path, *, wrapper: str | None = None, link: Path | None = None) -> None:
    tmp = entry.parent / f".{entry.name}.new"
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    if wrapper is not None:
        tmp.write_text(wrapper)
        tmp.chmod(0o755)
    else:
        assert link is not None, "swap_entry needs wrapper or link"
        tmp.symlink_to(link)
    os.replace(tmp, entry)


def record(kind: str, entry: Path, before: dict, after: dict) -> None:
    state = load_state()
    state["history"].append({"kind": kind, "entry": str(entry), "before": before, "after": after,
                             "at": dt.datetime.now(dt.timezone.utc).isoformat()})
    save_state(state)


def require_clean(repo: Path, allow_dirty: bool) -> None:
    if git(repo, "status", "--porcelain") and not allow_dirty:
        sys.exit(f"{repo} has uncommitted changes; commit them or pass --allow-dirty")


def wrapper_text(target: Path, note: str) -> str:
    return f'#!/bin/sh\n# {note}\nexec "{target}" "$@"\n'


def install_cli(args) -> int:
    entry = BIN_DIR / "clavain-cli"
    if args.from_ == "plugin":
        plugin = installed_plugin()
        if not plugin:
            sys.exit(f"no {PLUGIN_KEY} installed")
        rel = plugin_release(plugin)
        art = rel["manifest"]["artifacts"].get(platform_key())
        if not art:
            sys.exit(f"plugin ships no {platform_key()} binary")
        got = sha256(rel["root"] / art["path"])
        if got != art["sha256"]:
            sys.exit(f"plugin binary sha256 {got} does not match its release manifest {art['sha256']}")
        target = rel["root"] / "bin/clavain-cli"
        note = f"Follows Clavain plugin {plugin['version']} (release {rel['manifest']['source_revision'][:12]})."
        print(f"verified {art['path']} sha256; entry -> {target}")
        if args.dry_run:
            return 0
        before = snapshot_entry(entry)
        swap_entry(entry, wrapper=wrapper_text(target, note))
        record("cli", entry, before, {"kind": "plugin", "target": str(target)})
        return 0

    root = Path(args.sylveste_root).resolve()
    clavain, intercore = root / "os/Clavain", root / "core/intercore"
    for repo in (clavain, intercore):
        if not (repo / ".git").exists():
            sys.exit(f"{repo} is not a checkout (need the monorepo layout for go.mod's replace)")
        require_clean(repo, args.allow_dirty)
    crev, irev = git(clavain, "rev-parse", "HEAD"), git(intercore, "rev-parse", "HEAD")
    prefix = CLI_PREFIX_ROOT / f"{crev[:12]}-i{irev[:12]}"
    print(f"build clavain-cli {crev[:12]} with intercore {irev[:12]} -> {prefix}")
    if args.dry_run:
        return 0
    staging = prefix.with_name(prefix.name + ".staging")
    shutil.rmtree(staging, ignore_errors=True)
    (staging / "bin").mkdir(parents=True)
    run([GO, "build", "-trimpath", "-o", str(staging / "bin/clavain-cli-go"), "."], cwd=clavain / "cmd/clavain-cli")
    for sub in ("config", "scripts"):
        shutil.copytree(clavain / sub, staging / sub, symlinks=True)
    binary = prefix / "bin/clavain-cli-go"
    manifest = {"entry": str(entry), "prefix": str(prefix), "sha256": sha256(staging / "bin/clavain-cli-go"),
                "source_revision": crev, "intercore_revision": irev,
                "source_modified": bool(git(clavain, "status", "--porcelain")),
                "built_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2))
    shutil.rmtree(prefix, ignore_errors=True)
    os.replace(staging, prefix)
    before = snapshot_entry(entry)
    swap_entry(entry, wrapper=wrapper_text(binary, f"Clavain {crev[:12]} + intercore {irev[:12]}, built from source."))
    record("cli", entry, before, {"kind": "source", "prefix": str(prefix)})
    print(f"installed {entry} -> {binary}")
    return 0


def install_ic(args) -> int:
    repo = Path(args.intercore).resolve()
    require_clean(repo, args.allow_dirty)
    rev = git(repo, "rev-parse", "HEAD")
    when = git(repo, "show", "-s", "--format=%cI", "HEAD")
    prefix = IC_PREFIX_ROOT / rev[:12]
    entry = BIN_DIR / "ic"
    print(f"build ic {rev[:12]} -> {prefix}")
    if args.dry_run:
        return 0
    prefix.mkdir(parents=True, exist_ok=True)
    tmp = prefix / "ic.new"
    run([GO, "build", "-trimpath", "-ldflags", f"-X main.buildCommit={rev} -X main.buildTime={when}",
         "-o", str(tmp), "./cmd/ic"], cwd=repo)
    os.replace(tmp, prefix / "ic")
    before = snapshot_entry(entry)
    swap_entry(entry, link=prefix / "ic")
    record("ic", entry, before, {"kind": "source", "prefix": str(prefix)})
    print(f"installed {entry} -> {prefix / 'ic'}")
    return 0


def rollback(args) -> int:
    state = load_state()
    for i in range(len(state["history"]) - 1, -1, -1):
        h = state["history"][i]
        if h["kind"] != args.what:
            continue
        entry, before = Path(h["entry"]), h["before"]
        if before["kind"] == "symlink":
            swap_entry(entry, link=Path(before["target"]))
        elif before["kind"] == "file":
            tmp = entry.parent / f".{entry.name}.new"
            shutil.copy2(before["copy"], tmp)
            os.replace(tmp, entry)
        else:
            entry.unlink(missing_ok=True)
        del state["history"][i]
        save_state(state)
        print(f"restored {entry} ({before['kind']})")
        return 0
    sys.exit(f"no {args.what} install recorded in {STATE}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--json", action="store_true")
    s.add_argument("--clavain", help="Clavain checkout to compare against (origin/main)")
    s.add_argument("--intercore", help="intercore checkout to compare against (origin/main)")
    c = sub.add_parser("install-cli")
    c.add_argument("--from", dest="from_", choices=["plugin", "source"], required=True)
    c.add_argument("--sylveste-root")
    c.add_argument("--allow-dirty", action="store_true")
    c.add_argument("--dry-run", action="store_true")
    i = sub.add_parser("install-ic")
    i.add_argument("--intercore", required=True)
    i.add_argument("--allow-dirty", action="store_true")
    i.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("rollback")
    r.add_argument("what", choices=["cli", "ic"])
    args = ap.parse_args(argv)
    if args.cmd == "install-cli" and args.from_ == "source" and not args.sylveste_root:
        ap.error("--from source needs --sylveste-root")
    try:
        return {"status": status, "install-cli": install_cli, "install-ic": install_ic,
                "rollback": rollback}[args.cmd](args)
    except Unavailable as e:
        print(f"UNAVAILABLE  {e}", file=sys.stderr)
        return EXIT_UNAVAILABLE


if __name__ == "__main__":
    sys.exit(main())
