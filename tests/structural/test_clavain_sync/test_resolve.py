"""Tests for resolve.py — AI conflict resolution via claude -p."""
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock
from clavain_sync.resolve import analyze_conflict, ConflictDecision


def _mock_claude_result(decision="accept_upstream", risk="low", rationale="test"):
    return json.dumps({
        "decision": decision,
        "risk": risk,
        "rationale": rationale,
        "blocklist_found": [],
    })


@patch("clavain_sync.resolve.shutil.which", return_value="/usr/bin/claude")
@patch("clavain_sync.resolve.subprocess.run")
def test_analyze_returns_parsed_decision(mock_run, mock_which):
    mock_run.return_value = MagicMock(
        returncode=0,
        stdout=_mock_claude_result("accept_upstream", "low", "Changes are orthogonal"),
    )
    result = analyze_conflict(
        local_path="skills/foo.md",
        local_content="local version",
        upstream_content="upstream version",
        ancestor_content="ancestor version",
        blocklist=["rails_model"],
    )
    assert result.decision == "accept_upstream"
    assert result.risk == "low"


@patch("clavain_sync.resolve.shutil.which", return_value="/usr/bin/claude")
@patch("clavain_sync.resolve.subprocess.run")
def test_analyze_falls_back_on_failure(mock_run, mock_which):
    mock_run.side_effect = subprocess.SubprocessError("claude not found")
    result = analyze_conflict(
        local_path="skills/foo.md",
        local_content="local",
        upstream_content="upstream",
        ancestor_content="ancestor",
        blocklist=[],
    )
    assert result.decision == "needs_human"
    assert result.risk == "high"


@patch("clavain_sync.resolve.shutil.which", return_value="/usr/bin/claude")
@patch("clavain_sync.resolve.subprocess.run")
def test_analyze_falls_back_on_bad_json(mock_run, mock_which):
    mock_run.return_value = MagicMock(returncode=0, stdout="not json")
    result = analyze_conflict(
        local_path="skills/foo.md",
        local_content="local",
        upstream_content="upstream",
        ancestor_content="ancestor",
        blocklist=[],
    )
    assert result.decision == "needs_human"


@patch("clavain_sync.resolve.shutil.which", return_value="/usr/bin/claude")
@patch("clavain_sync.resolve.subprocess.run")
def test_analyze_passes_blocklist_to_prompt(mock_run, mock_which):
    mock_run.return_value = MagicMock(
        returncode=0,
        stdout=_mock_claude_result(),
    )
    analyze_conflict(
        local_path="skills/foo.md",
        local_content="local",
        upstream_content="upstream",
        ancestor_content="ancestor",
        blocklist=["rails_model", "Every.to"],
    )
    # Verify the prompt sent to claude includes blocklist
    call_args = mock_run.call_args
    stdin_text = call_args.kwargs.get("input", "") or call_args[1].get("input", "")
    assert "rails_model" in stdin_text
    assert "Every.to" in stdin_text


def test_analyze_falls_back_when_claude_missing():
    """When claude binary is not in PATH, return fallback without shelling out."""
    with patch("clavain_sync.resolve.shutil.which", return_value=None):
        result = analyze_conflict(
            local_path="skills/foo.md",
            local_content="local",
            upstream_content="upstream",
            ancestor_content="ancestor",
            blocklist=[],
        )
    assert result.decision == "needs_human"
    assert result.risk == "high"


@patch("clavain_sync.resolve.shutil.which", return_value="/usr/bin/claude")
@patch("clavain_sync.resolve.subprocess.run")
def test_analyze_names_an_admitted_model_and_effort(mock_run, mock_which, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "max")  # the CLI puts it above --effort
    mock_run.return_value = MagicMock(returncode=0, stdout=_mock_claude_result())
    sides = dict(local_path="skills/foo.md", local_content="local", upstream_content="upstream",
                 ancestor_content="ancestor", blocklist=[])
    assert analyze_conflict(**sides).decision == "accept_upstream"
    command = mock_run.call_args.args[0]
    assert command[command.index("--model") + 1] == "claude-sonnet-5-6"
    assert command[command.index("--effort") + 1] == "medium"
    env = mock_run.call_args.kwargs["env"]
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in env and "PATH" in env

    mock_run.reset_mock()
    with patch("clavain_sync.resolve._model_args", side_effect=ValueError("not admitted")):
        assert analyze_conflict(**sides).decision == "needs_human"
    mock_run.assert_not_called()


def test_the_shell_analysis_names_an_admitted_model_and_effort(tmp_path):
    root = Path(__file__).resolve().parents[3]
    script = (root / "scripts/sync-upstreams.sh").read_text()
    body = re.search(r"^analyze_conflict\(\) \{.*?^\}\n", script, re.M | re.S).group()
    (tmp_path / "local.md").write_text("local")
    (tmp_path / "upstream.md").write_text("upstream")
    harness = f"""set -euo pipefail
PROJECT_ROOT={tmp_path}; SCRIPT_DIR="$1"; BLOCKLIST_TERMS=(x)
get_ancestor_content() {{ echo ancestor; }}
apply_namespace_replacements() {{ echo "$1"; }}
apply_namespace_replacements_to_file() {{ :; }}
export CLAUDE_CODE_EFFORT_LEVEL=max
claude() {{ printf '%s\\n' "$@" "inherited=${{CLAUDE_CODE_EFFORT_LEVEL-none}}" > {tmp_path}/argv; echo '{{"decision":"keep_local"}}'; }}
{body}
analyze_conflict local.md {tmp_path}/upstream.md c l b f
"""
    def run(scripts):
        done = subprocess.run(["bash", "-c", harness, "bash", str(scripts)], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)["decision"]

    assert run(root / "scripts") == "keep_local"
    argv = (tmp_path / "argv").read_text().splitlines()
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-6"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[-1] == "inherited=none"
    (tmp_path / "argv").unlink()
    assert run(tmp_path / "no-catalog") == "needs_human"
    assert not (tmp_path / "argv").exists()
