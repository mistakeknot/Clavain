"""Which Claude model answered each turn, read from the retained event stream."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


def observe(tmp_path, requested, answers):
    """answers: (message id, model) per streamed assistant event."""
    stream = tmp_path / "events.jsonl"
    stream.write_text("".join(
        json.dumps({"type": "assistant", "message": {"id": i, "model": m, "content": []}}) + "\n"
        for i, m in answers))
    proc = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts/claude-observed-model.py"), str(stream),
         "--requested-model", requested, "--policy", str(ROOT / "config/routing.yaml")],
        capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def test_a_session_that_stays_on_the_fallback_shows_it_on_every_turn(tmp_path):
    result = observe(tmp_path, "claude-opus-5-6", [
        ("a", "claude-opus-5-6"), ("a", "claude-opus-5-6"), ("b", "claude-opus-5-6"),
        ("c", "claude-opus-4-8"), ("d", "claude-opus-4-8"), ("e", "claude-opus-4-8")])
    assert result["observed_model_turns"] == [
        {"model": "claude-opus-5-6", "turns": 2}, {"model": "claude-opus-4-8", "turns": 3}]
    assert result["provider_fallback"] == {"requested": "claude-opus-5-6", "served": "claude-opus-4-8"}
    assert result["observed_model_matches_requested"] is False
    assert result["model_mismatch"] is False


def test_a_middle_fallback_is_not_hidden_by_a_return_to_the_routed_model(tmp_path):
    result = observe(tmp_path, "claude-opus-5-6", [
        ("a", "claude-opus-5-6"), ("b", "claude-opus-4-8"), ("c", "claude-opus-5-6")])
    assert [t["model"] for t in result["observed_model_turns"]] == [
        "claude-opus-5-6", "claude-opus-4-8", "claude-opus-5-6"]
    assert result["observed_model"] == "claude-opus-5-6"
    assert result["observed_models"] == ["claude-opus-4-8", "claude-opus-5-6"]
    assert result["provider_fallback"]["served"] == "claude-opus-4-8"
    assert result["observed_model_matches_requested"] is False


@pytest.mark.parametrize("requested,served", [
    ("claude-opus-5-6", "claude-opus-5-5"), ("claude-opus-5-6", "claude-opus-5"),
    ("claude-opus-5-5", "claude-opus-4-8"), ("claude-sonnet-5-6", "claude-sonnet-5"),
    ("claude-sonnet-5-5", "claude-sonnet-5"), ("claude-fable-5-2", "claude-fable-5-1")])
def test_published_fallbacks_are_not_mismatches(tmp_path, requested, served):
    result = observe(tmp_path, requested, [("a", served)])
    assert result["provider_fallback"] == {"requested": requested, "served": served}
    assert result["model_mismatch"] is False


def test_an_upgrade_or_another_line_is_still_a_mismatch(tmp_path):
    for requested, served in [("claude-opus-5-5", "claude-opus-5-6"), ("claude-opus-5-6", "claude-sonnet-5-6")]:
        result = observe(tmp_path, requested, [("a", served)])
        assert result["model_mismatch"] is True and result["provider_fallback"] is None


def test_many_switches_stay_under_the_size_dispatch_keeps(tmp_path):
    models = ["claude-opus-5-6-20261220", "claude-sonnet-5-6-20261220"]
    result = observe(tmp_path, "claude-opus-5-6", [(str(n), models[n % 2]) for n in range(1000)])
    assert result["model_mismatch"] is True
    assert result["observed_model_stretches"] == 1000
    assert len(json.dumps(result)) < 8192
