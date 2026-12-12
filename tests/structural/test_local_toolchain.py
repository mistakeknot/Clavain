"""scripts/local-toolchain.py: drift detection, verified install and rollback.

Every case runs the script as a subprocess with a private HOME-like tree, a fake
`go` (build info from a JSON map, builds write a stub) and a fake plugin, so it
never reads or changes the real ~/.local/bin.
"""

import hashlib
import json
import os
import platform
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "local-toolchain.py"
OLD = "a" * 40
REL = "b" * 40
IC_REV = "c" * 40

FAKE_GO = """import json, os, sys
revs = json.load(open(os.environ["FAKE_GO_REVS"]))
if sys.argv[1] == "version":
    path = sys.argv[3]
    rev = revs.get(path)
    if rev is None:
        sys.exit("not a Go binary")
    print(path + ": go1.26.4\\n\\tbuild\\tvcs.revision=" + rev + "\\n\\tbuild\\tvcs.modified=false")
elif sys.argv[1] == "build":
    out = sys.argv[sys.argv.index("-o") + 1]
    open(out, "w").write("built")
"""


def platform_key():
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    return f"{sys.platform}-{arch}"


def write_exec(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def env(tmp_path):
    bin_dir, share, plugins = tmp_path / "bin", tmp_path / "share", tmp_path / "plugins"
    plugin_root = plugins / "cache/m/clavain/1.0.0"
    artifact = write_exec(plugin_root / f"bin/clavain-cli-go-{platform_key()}", "release-binary")
    write_exec(plugin_root / "bin/clavain-cli", "#!/bin/bash\n# picks a platform binary at run time\n")
    manifest = {"source_revision": REL, "artifacts": {platform_key(): {
        "path": f"bin/clavain-cli-go-{platform_key()}",
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}}}
    (plugin_root / "bin/release-manifest.json").write_text(json.dumps(manifest))
    (plugins / "installed_plugins.json").write_text(json.dumps({"plugins": {
        "clavain@interagency-marketplace": [{"installPath": str(plugin_root), "version": "1.0.0"}]}}))
    pinned = write_exec(share / "pin/clavain-cli-go", "old-binary")
    original_entry = f'#!/bin/sh\nexec "{pinned}" "$@"\n'
    write_exec(bin_dir / "clavain-cli", original_entry)
    revs = tmp_path / "revs.json"
    revs.write_text(json.dumps({str(pinned.resolve()): OLD, str(artifact.resolve()): REL, str((bin_dir / "ic").resolve()): IC_REV}))
    fake_go = write_exec(tmp_path / "tools/go", f"#!{sys.executable}\n" + FAKE_GO)
    write_exec(bin_dir / "ic", "ic-binary")
    run_env = {**os.environ, "LOCAL_TOOLCHAIN_BIN_DIR": str(bin_dir), "LOCAL_TOOLCHAIN_SHARE_DIR": str(share),
               "CLAUDE_PLUGINS_DIR": str(plugins), "LOCAL_TOOLCHAIN_GO": str(fake_go),
               "FAKE_GO_REVS": str(revs), "PATH": f"{bin_dir}{os.pathsep}{plugin_root / 'bin'}"}

    def run(*args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=run_env, text=True, capture_output=True)

    return {"run": run, "bin": bin_dir, "plugin_root": plugin_root, "artifact": artifact,
            "original_entry": original_entry}


def test_status_flags_a_pin_that_shadows_the_plugin_release(env):
    r = env["run"]("status")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "shadows the plugin's release binary" in r.stdout
    assert OLD[:12] in r.stdout and REL[:12] in r.stdout


def test_install_from_plugin_then_status_is_clean(env):
    r = env["run"]("install-cli", "--from", "plugin")
    assert r.returncode == 0, r.stderr
    entry = (env["bin"] / "clavain-cli").read_text()
    assert f'exec "{env["plugin_root"] / "bin/clavain-cli"}" "$@"' in entry
    s = env["run"]("status", "--json")
    assert s.returncode == 0, s.stdout
    assert json.loads(s.stdout)["problems"] == []


def test_install_from_plugin_refuses_a_binary_that_fails_its_manifest(env):
    env["artifact"].write_text("tampered")
    r = env["run"]("install-cli", "--from", "plugin")
    assert r.returncode != 0
    assert "does not match its release manifest" in r.stderr
    assert (env["bin"] / "clavain-cli").read_text() == env["original_entry"]


def test_dry_run_changes_nothing(env):
    r = env["run"]("install-cli", "--from", "plugin", "--dry-run")
    assert r.returncode == 0
    assert (env["bin"] / "clavain-cli").read_text() == env["original_entry"]


def test_rollback_restores_the_replaced_entry_exactly(env):
    assert env["run"]("install-cli", "--from", "plugin").returncode == 0
    r = env["run"]("rollback", "cli")
    assert r.returncode == 0, r.stderr
    assert (env["bin"] / "clavain-cli").read_text() == env["original_entry"]
    assert env["run"]("rollback", "cli").returncode != 0  # history consumed


def test_status_without_the_plugin_reports_unavailable_not_in_sync(env, tmp_path):
    (tmp_path / "plugins/installed_plugins.json").unlink()
    (env["bin"] / "clavain-cli").unlink()
    r = env["run"]("status")
    assert r.returncode == 3, r.stdout
    assert "UNAVAILABLE" in r.stdout
