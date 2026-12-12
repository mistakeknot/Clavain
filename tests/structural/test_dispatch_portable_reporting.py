"""Exercise dispatch with recorded event shapes, without a model or user config."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
DISPATCH = ROOT / "scripts/dispatch.sh"
PAYLOAD = '{"check":"verdict_clean","result":"private-fixture"}\n\n--- VERDICT ---\nSTATUS: pass\n---'
START = '{"type":"turn.started"}\n'
ITEMS = (
    '{"type":"item.completed","item":{"type":"agent_message","text":"turn.started"}}\n'
    '{"type":"item.started","item":{"type":"command_execution"}}\n'
    '{"type":"item.completed","item":{"type":"command_execution","exit_code":0}}\n'
    '{"type":"item.completed","item":{"type":"agent_message","text":"done"}}\n'
)
DONE = '{"type":"turn.completed","usage":{"input_tokens":23,"output_tokens":7}}\n'
EVENTS = START + ITEMS + DONE


@pytest.fixture
def launch(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    bins = tmp_path / "bin"
    bins.mkdir()
    env = dict(HOME=str(tmp_path), PATH=f"{bins}:{os.environ['PATH']}",
               CLAVAIN_CONTEXT_GATEWAY_MODE="off", CLAVAIN_BB_DIRECT_POOL="0",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env)

    def shim(name, source):
        script = bins / name
        script.write_text("#!/bin/sh\n" + source)
        script.chmod(0o700)

    shim("ic", "exit 0\n")
    shim("codex", """
if [ "$1" != exec ]; then echo 'codex-cli 0.177.1'; exit 0; fi
touch "$HOME/launched"
while [ "$#" -gt 0 ]; do
    case "$1" in -o|--output-last-message) cp "$HOME/payload" "$2"; break ;; esac
    shift
done
cat "$HOME/events"
exit "$PROVIDER_EXIT"
""")

    def run(events=EVENTS, payload=PAYLOAD, *, budget=False, ledger=None, native=False, code=0, receipt=None):
        if not native:
            shim("awk", """
if [ "$1" = --version ]; then echo 'portable awk'; exit 0; fi
exec "$REAL_AWK" "$@"
""")
            env["REAL_AWK"] = shutil.which("awk")
        output = tmp_path / ("native" if native else "result")
        env["PROVIDER_EXIT"] = str(code)
        if ledger is None:
            ledger = budget
        env["CLAVAIN_REQUIRE_USAGE"] = "1" if budget else "0"
        env.pop("CLAVAIN_REVIEW_EVENTS", None)
        if ledger:
            env["CLAVAIN_REVIEW_EVENTS"] = str(tmp_path / "ledger")
        (tmp_path / "payload").write_text(payload)
        (tmp_path / "events").write_text(events)
        args = []
        if receipt is not None:
            policy = hashlib.sha256((ROOT / "config/routing.yaml").read_bytes()).hexdigest()
            args = ["--role", "validation", "--role-resolved", "--resolved-profile-ref", "fixture",
                    "--resolved-route-json", json.dumps({"policy_hash": policy}),
                    "--resolved-profile-json", '{"profile_ref":"fixture"}',
                    "--producer-identity", "other-model", "--model", "gpt-6.2-sol"]
            env["CLAVAIN_DISPATCH_RECEIPT_FILE"] = str(tmp_path / "receipt.jsonl")
            if receipt == "parser-error":
                env["REAL_PYTHON"] = shutil.which("python3")
                shim("python3", """
case "$*" in *provider_usage.py*) exit 1 ;; esac
exec "$REAL_PYTHON" "$@"
""")
        proc = subprocess.run(["bash", str(DISPATCH), *args, "--to", "codex", "--sandbox", "read-only",
                               "-C", str(repo), "-o", str(output), "Verify the fixture"],
                              env=env, cwd=repo, capture_output=True, text=True, timeout=45)
        if budget and not ledger:
            assert proc.returncode != 0 and "requires an event destination" in proc.stderr
            assert not (tmp_path / "launched").exists()
            return
        assert proc.returncode == code, proc.stderr
        assert proc.stdout == ""
        assert output.read_bytes() == payload.encode()
        capture, = tmp_path.glob(output.name + ".provider-events.*.jsonl")
        assert capture.read_bytes() == events.encode()
        if budget:
            assert (tmp_path / "ledger").read_bytes() == events.encode()
        return output.with_suffix(".verdict").read_text(), proc.stderr, output.with_suffix(".summary")

    return run


@pytest.mark.parametrize("code", [0, 17])
@pytest.mark.parametrize("budget,ledger", [(False, False), (False, True), (True, True)])
def test_event_destination_is_independent_of_budget(tmp_path, launch, code, budget, ledger):
    path = tmp_path / "ledger"
    prefix = b'{"type":"earlier"}\n' if ledger and not budget else b""
    if prefix:
        path.write_bytes(prefix)
    launch(code=code, budget=budget, ledger=ledger)
    if ledger:
        assert path.read_bytes() == prefix + EVENTS.encode()
    else:
        assert not path.exists()


def test_missing_required_destination_stops_before_launch(launch):
    launch(budget=True, ledger=False)


@pytest.mark.skipif(not shutil.which("flock"), reason="receipt writer requires flock")
@pytest.mark.parametrize("receipt", ["normal", "parser-error"])
def test_display_tokens_cannot_replace_provider_usage(tmp_path, launch, receipt):
    _, _, summary = launch(payload="VERDICT: PASS", receipt=receipt)
    assert "Tokens: 23 in / 7 out" in summary.read_text()
    record = json.loads((tmp_path / "receipt.jsonl").read_text())
    if receipt == "normal":
        assert record["usage_status"] == "complete"
        assert (record["tokens_in"], record["tokens_out"]) == (23, 7)
    else:
        assert (record["tokens_in"], record["tokens_out"]) == (None, None)
        assert record.get("usage_status") != "complete"


@pytest.mark.parametrize("budget", [False, True])
def test_handoff_preserves_warning_without_echoing_json(launch, budget):
    notices = '[2026-01-01T00:00:00Z] WARN startup\n{"type":"item.completed","item":{"type":"error"}}\n'
    verdict, stderr, summary = launch(notices + EVENTS, budget=budget)
    assert "STATUS: warn\n" in verdict and "STATUS: pass" not in verdict
    assert "private-fixture" not in verdict and "verdict_clean" not in verdict
    assert "content withheld" in verdict
    assert "zero turns" not in stderr and "parser suspect" not in stderr
    assert summary.read_text().splitlines()[-2:] == [
        "Turns: 1 | Commands: 1 | Messages: 2", "Tokens: 23 in / 7 out"]


def test_json_array_is_withheld(launch):
    verdict, _, _ = launch(payload='  [{"verdict":"pass","data":"private-fixture"}]')
    assert "STATUS: warn" in verdict and "private-fixture" not in verdict


def test_prose_warning_preserves_diagnostic(launch):
    verdict, _, _ = launch(payload="verdict unclear")
    assert "STATUS: warn" in verdict
    assert "SUMMARY: Verdict mentioned but not in a recognized 'Verdict: TOKEN' shape: verdict unclear" in verdict


@pytest.mark.parametrize("events", [
    "", "WARNING: retrying\n", EVENTS + '{"type":"turn.sta', EVENTS + START,
    EVENTS + '[{"type":"turn.started"}]\n',
    START + '{"type":"turn.failed"}\n', DONE, START + START + DONE + DONE,
    EVENTS + '{"type":"item.completed","item":{"type":"command_execution"}}\n',
    START + '{"type":"item.started","item":{}}\n' + DONE,
    START + '{"type":"item.completed","item":{}}\n' + DONE,
    START + '{"type":"item.completed","item":true}\n' + DONE,
])
def test_damaged_capture_never_promotes_a_partial_count(launch, events):
    verdict, _, summary = launch(events)
    assert "STATUS: warn" in verdict
    text = summary.read_text()
    assert "Turns: unknown | Commands: unknown | Messages: unknown" in text
    assert "Tokens: unknown" in text


def test_damaged_capture_does_not_override_prose_pass(launch):
    verdict, _, summary = launch(EVENTS + '{"type":', payload="VERDICT: PASS")
    assert "STATUS: pass" in verdict
    assert "Turns: unknown" in summary.read_text()


@pytest.mark.parametrize("events", [DONE, DONE + '{"type":"turn.failed"}\n', START + DONE + START])
def test_isolated_completion_is_separate_from_run_totals(launch, events):
    _, _, summary = launch(events)
    lines = summary.read_text().splitlines()
    assert "Turns: unknown | Commands: unknown | Messages: unknown" in lines
    assert [line for line in lines if line.startswith("Tokens:")] == ["Tokens: unknown"]
    assert "Observed turn.completed usage (one event) | Tokens: 23 in / 7 out" in lines


@pytest.mark.parametrize("events", [
    DONE + '{"type":', DONE + '[]\n', DONE + '{}\n', DONE + DONE,
    DONE + '{"type":"item.started","item":true}\n',
    '{"type":"turn.completed","usage":{"input_tokens":true,"output_tokens":7}}\n',
    '{"type":"turn.completed","usage":{"input_tokens":-1,"output_tokens":7}}\n',
    '{"type":"turn.completed","usage":null}\n', EVENTS, "",
])
def test_isolated_completion_requires_one_unambiguous_record(launch, events):
    _, _, summary = launch(events)
    assert "Observed turn.completed usage" not in summary.read_text()


@pytest.mark.skipif(not shutil.which("flock"), reason="receipt writer requires flock")
def test_isolated_completion_cannot_supply_missing_accounting(tmp_path, launch):
    _, _, summary = launch(DONE, receipt="parser-error")
    assert "Observed turn.completed usage" in summary.read_text()
    record = json.loads((tmp_path / "receipt.jsonl").read_text())
    assert (record["tokens_in"], record["tokens_out"]) == (None, None)
    assert record.get("usage_status") != "complete"


@pytest.mark.parametrize("usage", [
    None, {}, {"input_tokens": 2}, {"input_tokens": -2, "output_tokens": 7},
    {"input_tokens": 1, "output_tokens": True},
])
def test_incomplete_usage_preserves_observed_counts(launch, usage):
    end = json.dumps({"type": "turn.completed", "usage": usage})
    _, _, summary = launch(EVENTS + START + end)
    assert summary.read_text().splitlines()[-2:] == [
        "Turns: 2 | Commands: 1 | Messages: 2", "Tokens: unknown"]


def test_zero_tokens_and_multiple_turns_are_measured(launch):
    zero = '{"type":"turn.completed","usage":{"input_tokens":0,"output_tokens":0}}\n'
    _, _, summary = launch(START + zero + START + zero)
    assert summary.read_text().splitlines()[-2:] == [
        "Turns: 2 | Commands: 0 | Messages: 0", "Tokens: 0 in / 0 out"]


def test_missing_output_still_warns_with_nonzero_activity(launch):
    verdict, _, _ = launch(payload="")
    assert "STATUS: warn" in verdict and "No model output" in verdict


def test_provider_failure_overrides_prose_pass(launch):
    verdict, _, _ = launch(code=17, payload="VERDICT: PASS")
    assert "STATUS: error" in verdict


@pytest.mark.parametrize("kind", ["symlink", "directory"])
def test_unwritable_summary_preserves_output_and_verdict(tmp_path, launch, kind):
    target = tmp_path / "sentinel"
    target.write_bytes(b"unchanged")
    dest = tmp_path / "result.summary"
    if kind == "symlink":
        dest.symlink_to(target)
    else:
        dest.mkdir()
    verdict, _, _ = launch(payload="VERDICT: PASS")
    assert "STATUS: pass" in verdict
    assert target.read_bytes() == b"unchanged"
    if kind == "symlink":
        assert dest.is_symlink()
    else:
        assert not list(dest.iterdir())


def test_native_gnu_awk_zero_turn_warning(launch):
    if "GNU Awk" not in subprocess.getoutput("awk --version"):
        pytest.skip("GNU awk unavailable")
    verdict, stderr, _ = launch("", payload="VERDICT: PASS", native=True)
    assert "STATUS: pass" in verdict
    assert "zero turns" in stderr and "parser suspect" in stderr


def test_native_gnu_awk_counter_parity(launch):
    if "GNU Awk" not in subprocess.getoutput("awk --version"):
        pytest.skip("GNU awk unavailable")
    _, _, native = launch(EVENTS + EVENTS, native=True)
    _, _, portable = launch(EVENTS + EVENTS)
    assert native.read_text().splitlines()[-2:] == portable.read_text().splitlines()[-2:] == [
        "Turns: 2 | Commands: 2 | Messages: 4", "Tokens: 46 in / 14 out"]
