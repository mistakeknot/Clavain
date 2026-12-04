"""Offline journeys through the Stage 2 generator and its generated shell."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

GENERATOR = Path(__file__).resolve().parents[2] / "scripts/stage2-wrapper.py"
SOURCE_URL = "https://github.com/mistakeknot/Clavain.git"
MARKET_URL = "https://github.com/mistakeknot/interagency-marketplace.git"
MARKET = "interagency-marketplace"
PRIOR, TARGET = "1.2.3", "1.2.4"
PLUGIN = ".claude-plugin/plugin.json"
CATALOG = ".claude-plugin/marketplace.json"
PLATFORMS = ("darwin-arm64", "linux-amd64", "windows-amd64")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


class ReleaseFixture:
    def __init__(self, tmp):
        self.tmp = tmp
        self.source = tmp / "source"
        self.plugins = tmp / "plugins"
        self.market = self.plugins / "marketplaces" / MARKET
        self.cache = self.plugins / "cache" / MARKET / "clavain"
        self.output = tmp / "handoff.sh"
        self.payload = tmp / "prepared.sh"
        self.report = tmp / "report-tell"
        self.calls = tmp / "payload.calls"
        self.report_calls = tmp / "report.calls"
        self.env = dict(os.environ, HOME=str(tmp), XDG_CONFIG_HOME=str(tmp / "config"),
                        GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1")
        self.git(tmp, "config", "--global", "protocol.allow", "never")
        self.git(tmp, "config", "--global", "protocol.file.allow", "always")
        self.git(tmp, "config", "--global", "user.name", "Release fixture")
        self.git(tmp, "config", "--global", "user.email", "fixture@example.invalid")
        self.init(self.source, SOURCE_URL)
        self.init(self.market, MARKET_URL)

        write_json(self.source / PLUGIN, {"version": PRIOR})
        self.prior_commit = self.commit(self.source)
        write_json(self.source / PLUGIN, {"version": TARGET})
        write_json(self.cache / PRIOR / PLUGIN, {"version": PRIOR})
        self.artifacts = {PLUGIN: (self.source / PLUGIN).read_bytes(), "bin/clavain-cli": b"launcher"}
        manifest = {"schema_version": 1, "source_revision": self.prior_commit,
                    "intercore_revision": "a" * 40, "go_version": "go1.26.4", "artifacts": {}}
        for platform in PLATFORMS:
            path = f"bin/clavain-cli-go-{platform}"
            self.artifacts[path] = platform.encode()
            goos, goarch = platform.split("-")
            manifest["artifacts"][platform] = {
                "path": path, "goos": goos, "goarch": goarch,
                "sha256": hashlib.sha256(self.artifacts[path]).hexdigest(),
            }
        self.artifacts["bin/release-manifest.json"] = json.dumps(manifest).encode()
        for name, contents in self.artifacts.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
            if name.startswith("bin/"):
                path.chmod(0o755)
        self.target_commit = self.commit(self.source)
        self.set_market(PRIOR, self.prior_commit)
        self.set_install(PRIOR, self.prior_commit)

        self.report.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >> "{self.report_calls}"\n')
        self.report.chmod(0o755)
        # A check exits after recording the visit. Apply only copies fixture data.
        publish = tmp / "publish"
        publish.mkdir()
        write_json(publish / CATALOG, self.catalog(TARGET, self.target_commit))
        write_json(publish / "installed.json", self.installed(TARGET, self.target_commit))
        self.payload.write_text(f"""#!/bin/bash
set -eu
printf '%s\n' "${{1:-apply}}" >> "{self.calls}"
[[ ${{1:-}} != --check ]] || exit 0
cp "{publish / CATALOG}" "{self.market / CATALOG}"
git -C "{self.market}" add .
git -C "{self.market}" commit -qm fixture
cp "{publish / 'installed.json'}" "{self.plugins / 'installed_plugins.json'}"
git -C "{self.source}" tag "v{TARGET}" "{self.target_commit}"
mkdir -p "{self.cache / TARGET}"
cp -r "{self.source / '.claude-plugin'}" "{self.source / 'bin'}" "{self.cache / TARGET}"
""")

    def git(self, at, *args):
        return subprocess.check_output(["git", "-C", str(at), *args], env=self.env, text=True).strip()

    def init(self, repo, url):
        self.git(self.tmp, "init", "-q", "-b", "main", str(repo))
        self.git(self.tmp, "config", "--global", f"url.file://{repo}.insteadOf", url)

    def commit(self, repo):
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-qm", "fixture")
        return self.git(repo, "rev-parse", "HEAD")

    @staticmethod
    def catalog(version, commit):
        return {"name": MARKET, "plugins": [{
            "name": "clavain", "version": version,
            "source": {"source": "url", "url": SOURCE_URL, "ref": f"v{version}", "sha": commit},
        }]}

    def installed(self, version, commit):
        return {"version": 2, "plugins": {f"clavain@{MARKET}": [{
            "version": version, "gitCommitSha": commit,
            "installPath": str(self.cache / version), "scope": "user",
        }]}}

    def set_market(self, version, commit):
        write_json(self.market / CATALOG, self.catalog(version, commit))
        self.commit(self.market)

    def set_install(self, version, commit):
        write_json(self.plugins / "installed_plugins.json", self.installed(version, commit))

    def generate(self):
        return self.run(sys.executable, GENERATOR, "--version", TARGET, "--commit", self.target_commit,
                        "--prior-version", PRIOR, "--prior-commit", self.prior_commit,
                        "--source", self.source, "--plugins-dir", self.plugins,
                        "--report-command", self.report, "--report-title", "Release fixture",
                        "--payload", self.payload, "--payload-sha256",
                        hashlib.sha256(self.payload.read_bytes()).hexdigest(), "--output", self.output)

    def run(self, *args):
        return subprocess.run(args, env=self.env, capture_output=True, text=True, timeout=15)

    def wrapper(self, *args):
        return self.run("bash", self.output, *args)


@pytest.fixture
def release(tmp_path):
    return ReleaseFixture(tmp_path)


def test_first_run_and_completed_rerun(release):
    generated = release.generate()
    assert generated.returncode == 0, generated.stderr
    digest = hashlib.sha256(release.output.read_bytes()).hexdigest()
    assert digest in generated.stdout
    checked = release.wrapper("--check")
    assert checked.returncode == 0, checked
    assert release.calls.read_text().splitlines() == ["--check"]
    assert not release.report_calls.exists()

    applied = release.wrapper()
    assert applied.returncode == 0, applied
    assert release.calls.read_text().splitlines() == ["--check", "apply"]
    rerun = release.wrapper()
    assert rerun.returncode == 0, rerun
    assert "already published" in rerun.stdout
    assert release.calls.read_text().splitlines() == ["--check", "apply"]
    assert release.report_calls.read_text().splitlines().count("ok") == 2

    completed = release.generate()
    assert completed.returncode == 0, completed
    assert "already published" in completed.stdout
    assert hashlib.sha256(release.output.read_bytes()).hexdigest() == digest
    release.output = release.tmp / "second.sh"
    assert "already published" in release.generate().stdout
    assert not release.output.exists()


@pytest.mark.parametrize("surface", [
    "marketplace", "install", "staged-cache", "artifacts", "installed-commit", "tag",
])
def test_partial_or_inconsistent_state_blocks_generation_and_runtime(release, surface):
    assert release.generate().returncode == 0
    if surface == "marketplace":
        release.set_market(TARGET, release.target_commit)
    elif surface == "install":
        release.set_install(TARGET, release.target_commit)
    elif surface == "staged-cache":
        (release.cache / TARGET).mkdir()
    else:
        assert release.wrapper().returncode == 0
        release.calls.unlink()
        if surface == "artifacts":
            (release.cache / TARGET / "bin/clavain-cli").write_bytes(b"bad")
        elif surface == "installed-commit":
            release.set_install(TARGET, release.prior_commit)
        else:
            release.git(release.source, "tag", "-d", f"v{TARGET}")
            release.git(release.source, "tag", f"v{TARGET}", release.prior_commit)

    result = release.wrapper()
    assert result.returncode != 0
    assert any(word in result.stderr for word in ("partial", "inconsistent"))
    assert not release.calls.exists()
    release.output = release.tmp / "second.sh"
    assert release.generate().returncode != 0
    assert not release.output.exists()


def test_payload_success_without_verified_publish_is_a_failure(release):
    release.payload.write_text("#!/bin/bash\nexit 0\n")
    assert release.generate().returncode == 0
    result = release.wrapper()
    assert result.returncode != 0
    assert "publication did not verify" in result.stderr
    assert "failed" in release.report_calls.read_text().splitlines()


def test_payload_hash_drift_blocks_execution(release):
    assert release.generate().returncode == 0
    with release.payload.open("a") as payload:
        payload.write("# changed\n")
    result = release.wrapper()
    assert result.returncode != 0
    assert "payload sha256" in result.stderr
    assert not release.calls.exists()


def test_ready_regeneration_preserves_original_file(release):
    release.output.write_bytes(b"previously issued wrapper")
    result = release.generate()
    assert result.returncode != 0
    assert release.output.read_bytes() == b"previously issued wrapper"


def test_public_main_moved_before_apply(release):
    assert release.generate().returncode == 0
    (release.source / "unrelated").touch()
    release.commit(release.source)
    result = release.wrapper()
    assert result.returncode != 0
    assert "source main differs from the pinned release commit" in result.stderr
    assert not release.calls.exists()


def test_completed_rerun_after_unrelated_public_changes(release):
    assert release.generate().returncode == 0
    assert release.wrapper().returncode == 0
    (release.source / "unrelated").touch()
    release.commit(release.source)
    remote = release.tmp / "new-market"
    release.git(release.tmp, "clone", "-q", str(release.market), str(remote))
    newer = release.catalog(TARGET, release.target_commit)
    newer["plugins"].append({"name": "other"})
    write_json(remote / CATALOG, newer)
    release.commit(remote)
    release.git(release.tmp, "config", "--global", "--unset-all",
                f"url.file://{release.market}.insteadOf")
    release.git(release.tmp, "config", "--global", f"url.file://{remote}.insteadOf", MARKET_URL)

    result = release.wrapper("--check")
    assert result.returncode == 0, result
    assert "already published" in result.stdout
    assert release.calls.read_text().splitlines() == ["apply"]


def test_rehearsal_cannot_apply_and_conflicting_run_cannot_publish(release):
    assert release.generate().returncode == 0
    release.env["HANDOFF_REHEARSAL"] = "1"
    result = release.wrapper()
    assert result.returncode == 2
    assert "disabled during rehearsal" in result.stderr
    del release.env["HANDOFF_REHEARSAL"]
    lock = os.open(release.plugins, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = release.wrapper()
        assert result.returncode != 0
        assert "another Stage 2 run" in result.stderr
        assert not release.calls.exists()
    finally:
        os.close(lock)
