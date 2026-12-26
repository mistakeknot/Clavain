"""Installer surfaces that make interactive gateway adoption observable."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


PACKET_HINT = (
    "Check that tldrs supports --machine packet. "
    "Set CLAVAIN_TLDRS_BIN to select a compatible executable for this process."
)


@pytest.mark.parametrize("host", ["gateway", "codex", "kimi"])
@pytest.mark.parametrize("as_json", [True, False])
def test_packet_exit_two_recommends_process_override(
    project_root: Path, tmp_path: Path, host: str, as_json: bool
) -> None:
    scripts = project_root / "scripts"
    tool = tmp_path / "selected tool"
    tool.write_text("#!/bin/sh\necho private-diagnostic >&2\nexit 2\n")
    tool.chmod(0o755)
    if host == "gateway":
        cmd = [sys.executable, str(scripts / "context-gateway.py"), "doctor"]
    else:
        installer = scripts / f"install-{host}.sh"
        cmd = ["bash", str(installer), "doctor", "--source", str(project_root)]
    result = subprocess.run(
        cmd + (["--json"] if as_json else []),
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "CLAVAIN_TLDRS_BIN": str(tool),
        },
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "private-diagnostic" not in result.stdout + result.stderr
    if not as_json:
        assert "tldrs_exit_2" in result.stdout + result.stderr
        assert PACKET_HINT in result.stdout + result.stderr
    elif host == "gateway":
        report = json.loads(result.stdout)
        assert report["ok"] is False
        packet = report["checks"]["packet_schema"]
        assert packet["ok"] is False and packet["detail"] == "tldrs_exit_2"
        assert packet["hint"] == PACKET_HINT
    else:
        report = json.loads(result.stdout)
        assert report["checks"]["context_gateway_tldrs_executable"] is True
        assert report["checks"]["context_gateway_packet_schema"] is False
        assert any(
            "tldrs_exit_2" in issue and PACKET_HINT in issue for issue in report["issues"]
        )


@pytest.mark.parametrize("host", ["codex", "kimi"])
@pytest.mark.parametrize("detail", ["tldrs_exit_2", "tldrs_exit_20", "malformed"])
def test_installer_only_hints_for_known_packet_failure(
    project_root: Path, tmp_path: Path, host: str, detail: str
) -> None:
    source = tmp_path / "source"
    for folder in ("skills", "commands", "scripts"):
        (source / folder).mkdir(parents=True)
    (source / "README.md").touch()
    # Older gateway reports lack a hint. Never forward arbitrary report text.
    gateway = source / "scripts" / "context-gateway.py"
    gateway.write_text('#!/bin/sh\necho "$REPORT"\nexit 1\n')
    gateway.chmod(0o755)
    payload = json.dumps(
        {
            "checks": {"packet_schema": {"ok": False, "detail": detail}},
            "extra": "private-diagnostic",
        }
    )
    installer = project_root / f"scripts/install-{host}.sh"
    result = subprocess.run(
        ["bash", str(installer), "doctor", "--source", str(source), "--json"],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "REPORT": "{" if detail == "malformed" else payload,
        },
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["checks"]["context_gateway_packet_schema"] is False
    assert "private-diagnostic" not in result.stdout + result.stderr
    assert "context gateway tldrs packet schema check failed" in result.stdout
    assert (PACKET_HINT in result.stdout) == (detail == "tldrs_exit_2")


def test_kimi_manifest_tracks_claude_release_version(project_root: Path) -> None:
    claude = json.loads(
        (project_root / ".claude-plugin" / "plugin.json").read_text()
    )
    kimi = json.loads((project_root / "kimi.plugin.json").read_text())

    assert kimi["version"] == claude["version"]


def test_post_bump_keeps_kimi_release_metadata_in_sync(project_root: Path) -> None:
    post_bump = (project_root / "scripts" / "post-bump.sh").read_text()

    assert "kimi.plugin.json" in post_bump
    assert "TARGET_VERSION" in post_bump


def test_kimi_installer_wires_and_diagnoses_context_gateway(project_root: Path) -> None:
    installer = (project_root / "scripts" / "install-kimi.sh").read_text()
    assert "--plugin clavain" in installer
    assert 'git -C "$SOURCE_DIR" archive HEAD' in installer
    assert "managed_plugin_current" in installer
    assert 'event = "UserPromptSubmit"' in installer
    assert "CLAVAIN_CONTEXT_GATEWAY_HARNESS=kimi" in installer
    assert "context-gateway.sh" in installer
    assert "context_gateway_hook_present" in installer
    assert "context_gateway_packet_schema" in installer


@pytest.mark.parametrize("fault", [None, "prompt-hook", "no-hooks", "empty-hooks"])
def test_kimi_doctor_accepts_a_plugin_without_a_prompt_hook(
    project_root: Path, tmp_path: Path, fault: str | None
) -> None:
    """The plugin route: the installed manifest owns the hooks, and none may run before a prompt.

    A manifest without any hooks is broken, not free of the old one.
    """
    home = tmp_path / "home" / ".kimi-code"
    plugin = home / "plugins" / "managed" / "clavain"
    plugin.mkdir(parents=True)
    for name in ("hooks", "scripts"):
        (plugin / name).symlink_to(project_root / name)
    manifest = json.loads((project_root / "kimi.plugin.json").read_text())
    if fault == "prompt-hook":
        command = "${KIMI_PLUGIN_ROOT}/hooks/context-gateway.sh"
        manifest["hooks"].insert(0, {"event": "UserPromptSubmit", "command": command})
    elif fault == "no-hooks":
        del manifest["hooks"]
    elif fault == "empty-hooks":
        manifest["hooks"] = []
    (plugin / "kimi.plugin.json").write_text(json.dumps(manifest))
    entry = {"id": "clavain", "enabled": True, "root": str(plugin)}
    (home / "plugins" / "installed.json").write_text(json.dumps({"plugins": [entry]}))
    installer = project_root / "scripts" / "install-kimi.sh"
    result = subprocess.run(
        ["bash", str(installer), "doctor", "--source", str(project_root), "--json"],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")},
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=60,
    )
    report = json.loads(result.stdout)
    assert report["checks"]["managed_plugin_current"] is (fault is None)
    assert report["checks"]["context_gateway_hook_present"] is False
    assert any("context gateway before prompts" in i for i in report["issues"]) is (fault is not None)


def test_codex_installer_wires_and_diagnoses_context_gateway(project_root: Path) -> None:
    installer = (project_root / "scripts" / "install-codex.sh").read_text()
    assert "UserPromptSubmit" in installer
    assert "context-gateway.sh" in installer
    assert "context_gateway_user_prompt_hook_present" in installer
    assert "context_gateway_packet_schema" in installer
