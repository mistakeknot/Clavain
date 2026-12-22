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


@pytest.mark.parametrize("alias,model", [("opus", "claude-opus-5-6"), ("sonnet", "claude-sonnet-5-6")])
def test_an_alias_is_compared_as_the_model_it_names(tmp_path, alias, model):
    assert observe(tmp_path, alias, [("a", model)])["observed_model_matches_requested"] is True
    result = observe(tmp_path, alias, [("a", "claude-haiku-5-5")])
    assert result["observed_model_matches_requested"] is False
    assert result["model_mismatch"] is True


def test_mixed_models_says_whether_more_than_one_model_answered(tmp_path):
    one = observe(tmp_path, "claude-opus-5-6", [("a", "claude-opus-5-6"), ("b", "claude-opus-5-6")])
    two = observe(tmp_path, "claude-opus-5-6", [("a", "claude-opus-5-6"), ("b", "claude-opus-5-5")])
    none = observe(tmp_path, "claude-opus-5-6", [])
    assert [r["mixed_models"] for r in (one, two, none)] == [False, True, None]


@pytest.mark.parametrize("body", ["", "{", "[]", '{"observed_model": 7}', '{"a": 1}{"b": 2}', "exit"])
def test_unreadable_evidence_is_unknown_and_never_a_match(tmp_path, body):
    """The dispatcher accepts one complete decision object and nothing else."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "claude-observed-model.py").write_text(
        "import sys\n" + ("sys.exit(4)\n" if body == "exit" else f"print({body!r})\n"))
    stream = tmp_path / "events.jsonl"
    stream.write_text("{}\n")
    run = subprocess.run(
        ["bash", "-c", f'DISPATCH_SCRIPT_DIR="{scripts}"; source "{ROOT}/scripts/lib-dispatch-audit.sh"; '
         f'_dispatch_claude_observed_model "{stream}" claude-opus-5-6'],
        capture_output=True, text=True)
    result = json.loads(run.stdout)
    assert result["observed_model"] == "unknown"
    assert result["observed_model_matches_requested"] is not True
    assert result["observed_reason"] == "served-model evidence could not be read"


def observe_text(tmp_path, body, requested="claude-opus-5-6"):
    stream = tmp_path / "events.jsonl"
    stream.write_text(body)
    run = subprocess.run(
        ["bash", "-c", f'DISPATCH_SCRIPT_DIR="{ROOT}/scripts"; source "{ROOT}/scripts/lib-dispatch-audit.sh"; '
         f'PROVIDER_EVENTS="{stream}" MODEL="{requested}" _dispatch_claude_observed_model'],
        capture_output=True, text=True, check=True)
    return json.loads(run.stdout)


def answer_line(model, text=""):
    return json.dumps({"type": "assistant", "message": {"id": "m" + model, "model": model, "content": text}}) + "\n"


def test_a_very_long_event_still_shows_its_fallback(tmp_path):
    result = observe_text(tmp_path, answer_line("claude-opus-5-6")
                          + answer_line("claude-opus-4-8", "x" * (9 << 20)) + answer_line("claude-opus-5-6"))
    assert result["provider_fallback"]["served"] == "claude-opus-4-8"
    assert result["observed_model_matches_requested"] is False
    assert result["evidence_incomplete"] is False


@pytest.mark.parametrize("damage", [
    '{"type":"assistant","message":{"model":"claude-opus-4-8"\n', "not json\n", "[]\n",
    '{"type":"assistant","message":{"id":"x"}}\n', '{"type":"assistant","message":"x"}\n'])
def test_a_damaged_event_is_never_a_match(tmp_path, damage):
    result = observe_text(tmp_path, answer_line("claude-opus-5-6") + damage)
    assert result["observed_model"] == "claude-opus-5-6"
    assert result["evidence_incomplete"] is True
    assert result["observed_model_matches_requested"] is None
    assert "1 event" in result["observed_reason"]


def test_damage_does_not_hide_a_mismatch(tmp_path):
    result = observe_text(tmp_path, "not json\n" + answer_line("claude-haiku-5-5"))
    assert result["model_mismatch"] is True
    assert result["observed_model_matches_requested"] is False


def test_oversized_names_do_not_hide_a_mismatch(tmp_path):
    for names in (["z" * 20000], [f"\u20ac\"{n}" * 90 for n in range(300)]):
        result = observe_text(tmp_path, "".join(map(answer_line, names)))
        assert result["model_mismatch"] is True
        assert result["observed_model"] != "unknown"


SESSION = "11111111-2222-4333-8444-555555555555"


def observe_effort(tmp_path, streamed, recorded, sessions=(SESSION,)):
    """streamed: answer IDs in the output; recorded: (answer ID, effort) in the transcript."""
    model = "claude-opus-5-5"
    stream = tmp_path / "events.jsonl"
    stream.write_text("".join(json.dumps({
        "type": "assistant", "session_id": sessions[n % len(sessions)],
        "message": {"id": i, "model": model, "content": []}}) + "\n" for n, i in enumerate(streamed)))
    folder = tmp_path / "claude/projects/p"
    folder.mkdir(parents=True)
    if recorded is not None:
        (folder / f"{SESSION}.jsonl").write_text("".join(json.dumps({
            "type": "assistant", "sessionId": SESSION, "message": {"id": i, "model": model},
            **({"effort": e, "perTurnEffort": e} if e else {})}) + "\n" for i, e in recorded))
    run = subprocess.run(
        [sys.executable, "-B", str(ROOT / "scripts/claude-observed-model.py"), str(stream),
         "--requested-model", model, "--policy", str(ROOT / "config/routing.yaml")],
        capture_output=True, text=True, check=True, env={"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")})
    result = json.loads(run.stdout)
    assert result["observed_model_matches_requested"] is True
    return result["observed_effort"], result.get("observed_effort_reason", "")


@pytest.mark.parametrize("effort", ["low", "medium", "high", "max"])
def test_effort_is_read_from_the_session_transcript(tmp_path, effort):
    assert observe_effort(tmp_path, ["a", "a", "b"], [("a", effort), ("a", effort), ("b", effort)]) == (effort, "")


@pytest.mark.parametrize("streamed,recorded,effort,reason", [
    ("ab", [("a", "high"), ("b", "medium")], "mixed", "more than one effort: high, medium"),
    ("a", [("a", "high"), ("a", "medium")], "unknown", "conflicting efforts"),
    ("ab", [("a", "high"), ("b", None)], "unknown", "an answer without an effort"),
    ("ab", [("a", "high")], "unknown", "differ"),
    ("a", [("a", "high"), ("b", "high")], "unknown", "differ"),
    ("a", [], "unknown", "no answer"),
    ("a", None, "unknown", "no single session transcript"),
])
def test_effort_that_is_not_proved_for_every_answer_is_never_one_effort(tmp_path, streamed, recorded, effort, reason):
    observed, why = observe_effort(tmp_path, list(streamed), recorded)
    assert observed == effort and reason in why


def test_output_of_two_sessions_has_no_single_effort(tmp_path):
    observed, why = observe_effort(tmp_path, ["a", "b"], [("a", "high"), ("b", "high")],
                                   sessions=(SESSION, SESSION.replace("5", "6")))
    assert observed == "unknown" and "one readable session" in why


def test_the_listed_stretches_are_the_first_and_the_listed_models_the_last(tmp_path):
    names = [f"claude-opus-5-6-{20261200 + n}" for n in range(21)]
    result = observe(tmp_path, "claude-opus-5-6", [(str(n), m) for n, m in enumerate(names)])
    assert [t["model"] for t in result["observed_model_turns"]] == names[:20]
    assert result["observed_models"] == names[1:]
    assert result["observed_model_stretches"] == 21
