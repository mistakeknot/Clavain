"""The secret scan runs only pinned outside code: both actions by commit, and gitleaks by checksum."""
import hashlib
import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
JOB = yaml.safe_load((ROOT / ".github/workflows/secret-scan.yml").read_text())["jobs"]["gitleaks"]
STEPS = {step["name"]: step for step in JOB["steps"]}
INSTALL = STEPS["Install gitleaks"]


def install(tmp_path, *, sha256=None, curl_exit=0):
    """Run the workflow's own install step the way Actions does, with a stand-in for the download."""
    (tmp_path / "gitleaks").write_text("#!/bin/sh\necho stand-in\n")
    served = tmp_path / "served.tar.gz"
    with tarfile.open(served, "w:gz") as archive:
        archive.add(tmp_path / "gitleaks", "gitleaks")
    bin_dir, runner_temp, work = (tmp_path / name for name in ("bin", "runner", "work"))
    for directory in (bin_dir, runner_temp, work):
        directory.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/bash\n"
        'while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
        f'cp "{served}" "${{out:?the download must go to a file}}"\nexit {curl_exit}\n'
    )
    curl.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(INSTALL["run"])
    env = {
        **INSTALL["env"],
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_PATH": str(tmp_path / "github_path"),
    }
    if sha256 is not None:
        env["GITLEAKS_SHA256"] = sha256(served)
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=work, env=env, capture_output=True, text=True, timeout=30,
    )
    return result, runner_temp / "gitleaks", tmp_path / "github_path"


def test_outside_actions_are_pinned_to_a_commit():
    uses = [step["uses"] for step in JOB["steps"] if "uses" in step]
    assert len(uses) == 2
    for action in uses:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", action), action


def test_a_download_with_the_right_checksum_is_installed(tmp_path):
    result, binary, path = install(
        tmp_path, sha256=lambda served: hashlib.sha256(served.read_bytes()).hexdigest()
    )
    assert result.returncode == 0, result.stderr
    assert subprocess.check_output([binary], text=True) == "stand-in\n"
    assert path.read_text() == f"{binary.parent}\n"


@pytest.mark.parametrize("sha256", [None, lambda served: "", lambda served: "0" * 64])
def test_a_download_with_a_wrong_checksum_stops_the_job(tmp_path, sha256):
    # None keeps the checksum in the workflow, which the stand-in archive does not match.
    result, binary, path = install(tmp_path, sha256=sha256)
    assert result.returncode != 0
    assert not binary.exists() and not path.exists()


def test_a_failed_download_stops_the_job(tmp_path):
    result, binary, path = install(
        tmp_path, sha256=lambda served: hashlib.sha256(served.read_bytes()).hexdigest(), curl_exit=22
    )
    assert result.returncode == 22
    assert not binary.exists() and not path.exists()


def test_nothing_lets_the_scan_go_on_after_a_failed_install():
    assert "continue-on-error" not in JOB
    assert not any("continue-on-error" in step for step in JOB["steps"])
    assert [name for name, step in STEPS.items() if "if" in step] == ["Upload SARIF"]
