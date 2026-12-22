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
QUOTA = '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}\n'
AWK_MODES = [False, pytest.param(True, marks=pytest.mark.skipif(
    "GNU Awk" not in subprocess.getoutput("awk --version"), reason="GNU awk unavailable"))]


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

    shim("ic", """
case "$*" in *"route capabilities"*) echo '{"capabilities":["dispatch_models", "producer_lab_exclusion"]}'; exit 0 ;; esac
case "$*" in *"route dispatch"*) cat "$HOME/route"; exit ;; esac
if [ "$1 $2 $3" = "--json route independence" ]; then
    for arg do
        case "$arg" in
            --producer=*) producer="${arg#--producer=}" ;;
            --model=*) model="${arg#--model=}" ;;
            --policy-hash=*) hash="${arg#--policy-hash=}" ;;
        esac
    done
    [ -n "$hash" ] && [ "$hash" = "$FIXTURE_POLICY_HASH" ] || exit 2
    [ "$producer" = claude-opus-5-5 ] || exit 3
    case "$model" in gpt-6.3-astra|gpt-6.1-sol) ;; *) exit 3 ;; esac
    exec jq -cn --arg p "$producer" --arg m "$model" --arg h "$hash" \\
        '{producer_identity:$p, model_identity:$m, launch_model:$m, policy_hash:$h, independent:true}'
fi
for arg do
    case "$arg" in --context=*) printf '%s\\n' "${arg#--context=}" >>"$HOME/lifecycle" ;; esac
done
""")
    shim("codex", """
case "$1" in
    --version) echo 'codex-cli 0.177.1'; exit 0 ;;
    sandbox) exit 0 ;;  # Synthetic review preflight, never a model launch.
    exec) ;;
    *) exit 2 ;;
esac
echo exec >>"$HOME/launched"
while [ "$#" -gt 0 ]; do
    case "$1" in -o|--output-last-message) cp "$HOME/payload" "$2"; break ;; esac
    shift
done
cat "$HOME/events"
if [ -n "$PROVIDER_STDERR" ]; then echo "$PROVIDER_STDERR" >&2; fi
exit "$PROVIDER_EXIT"
""")

    def run(events=EVENTS, payload=PAYLOAD, *, budget=False, ledger=None, native=False, code=0,
            receipt=None, fault=None, stderr=""):
        env["PROVIDER_STDERR"] = stderr
        env["CLAVAIN_DISPATCH_FAILURE_FILE"] = str(tmp_path / "failure")
        env["CODEX_CAPTURE_FAILURE"] = "ignored inherited value"
        if fault in ("events", "ledger", "both"):
            env.update(FAULT=fault, REAL_TEE=shutil.which("tee"))
            shim("tee", """
case "$1:$FAULT" in
    *.provider-events.*.jsonl:events|*.provider-events.*.jsonl:both)
        head -n 1 "$HOME/events" >"$1"; cat; exit 6 ;;
    -a:ledger|-a:both) cat; exit 8 ;;
esac
exec "$REAL_TEE" "$@"
""")
        elif fault == "directory":
            (tmp_path / "ledger").mkdir()
        elif fault == "parser":
            env["REAL_AWK"] = shutil.which("awk")
            shim("awk", """
if [ "$1" = --version ]; then echo 'GNU Awk'; exit 0; fi
case "$1:$2" in -v:sf=*) cat >/dev/null; touch "$HOME/parsed"; exit 3 ;; esac
exec "$REAL_AWK" "$@"
""")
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
        if receipt not in (None, "fallback"):  # a required review must prove its served model
            events = subprocess.check_output(
                ["bash", str(ROOT / "tests/fixtures/served-evidence.sh"), "codex", "gpt-6.1-sol"],
                env={**env, "CODEX_HOME": str(tmp_path / ".codex")}, text=True) + events
        (tmp_path / "events").write_text(events)
        args = ["--to", "codex"]
        if receipt is not None:
            policy = hashlib.sha256((ROOT / "config/routing.yaml").read_bytes()).hexdigest()
            env["FIXTURE_POLICY_HASH"] = policy
            role = "cross-lab-review" if receipt == "review" else "validation"
            args += ["--role", role, "--role-resolved", "--resolved-profile-ref", "fixture",
                    "--resolved-route-json", json.dumps({"policy_hash": policy, "producer_model": "claude-opus-5-5"}),
                    "--resolved-profile-json", '{"profile_ref":"fixture"}',
                    "--producer-identity", "claude-opus-5-5", "--model", "gpt-6.1-sol"]
            env["CLAVAIN_DISPATCH_RECEIPT_FILE"] = str(tmp_path / "receipt.jsonl")
            if receipt == "review":
                git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
                for step in ("base", "change"):
                    (repo / "source").write_text(step)
                    subprocess.run(git + ["add", "source"], cwd=repo, env=env, check=True)
                    subprocess.run(git + ["commit", "-qm", step], cwd=repo, env=env, check=True)
                base, head = subprocess.check_output(git + ["rev-parse", "HEAD^", "HEAD"],
                                                     cwd=repo, env=env, text=True).split()
                env["CLAVAIN_REVIEW_RECEIPT_DIR"] = str(tmp_path / "reviews")
                args += ["--repo", "example/project", "--repo-id", "42", "--pr", "7",
                         "--head", head, "--base", base]
            if receipt == "fallback":
                route = dict(policy_hash=policy, profile_ref="primary", producer_model="claude-opus-5-5",
                             profile=dict(backend="codex", model="gpt-6.3-astra"),
                             fallback_chain=[dict(profile_ref="second",
                                                  profile=dict(backend="codex", model="gpt-6.1-sol"))])
                (tmp_path / "route").write_text(json.dumps(route))
                args = ["--role", "cross-lab-review", "--producer-identity", route["producer_model"]]
            if receipt == "parser-error":
                env["REAL_PYTHON"] = shutil.which("python3")
                shim("python3", """
case "$*" in *provider_usage.py*) exit 1 ;; esac
exec "$REAL_PYTHON" "$@"
""")
        ledger_path = tmp_path / "ledger"
        before_ledger = ledger_path.read_bytes() if ledger_path.is_file() else None
        proc = subprocess.run(["bash", str(DISPATCH), *args, "--sandbox", "read-only",
                               "-C", str(repo), "-o", str(output), "Verify the fixture"],
                              env=env, cwd=repo, capture_output=True, text=True, timeout=45)
        if budget and not ledger:
            assert proc.returncode != 0 and "requires an event destination" in proc.stderr
            assert not (tmp_path / "launched").exists()
            return
        assert proc.stdout == ""
        if receipt == "fallback":
            return proc
        ledger_active = budget and ledger
        ledger_failed = ledger_active and fault in ("ledger", "both", "directory")
        failed = fault in ("events", "both") or ledger_failed
        assert proc.returncode == (code or (1 if failed else 0)), proc.stderr
        assert output.read_bytes() == payload.encode()
        capture, = tmp_path.glob(output.name + ".provider-events.*.jsonl")
        assert capture.read_bytes() == (events.splitlines(True)[0] if fault in ("events", "both") else events).encode()
        if ledger_active and not ledger_failed:
            assert ledger_path.read_bytes() == (before_ledger or b"") + events.encode()
        elif ledger and not budget:
            # #309 usage=0 ledger isolation: unscanned raw events must never append
            # to CLAVAIN_REVIEW_EVENTS when CLAVAIN_REQUIRE_USAGE=0.
            if before_ledger is not None:
                assert ledger_path.read_bytes() == before_ledger
            elif fault != "directory":
                assert not ledger_path.exists()
        return output.with_suffix(".verdict").read_text(), proc.stderr, output.with_suffix(".summary")

    return run


@pytest.mark.skipif(not shutil.which("flock"), reason="receipt writer requires flock")
@pytest.mark.parametrize("native", AWK_MODES)
@pytest.mark.parametrize("fault,budget,ledger,code,denial", [
    (None, False, True, 0, False),
    (None, True, True, 0, False),
    ("events", False, False, 0, False),
    ("events", False, False, 0, True),
    ("events", False, True, 17, True),
    ("events", True, True, 17, True),
    ("ledger", True, True, 17, False),
    ("ledger", True, True, 0, False),
    ("both", True, True, 0, False),
    ("directory", True, True, 0, False),
])
def test_capture_evidence(tmp_path, launch, native, fault, budget, ledger, code, denial):
    verdict, stderr, summary = launch(
        payload="Findings: none\n\nVERDICT: PASS\n", receipt="review",
        native=native, fault=fault, budget=budget, ledger=ledger, code=code,
        stderr="HTTP/1.1 403 policy denied" if denial else "")
    assert (tmp_path / "launched").read_text().splitlines() == ["exec"]
    assert "item.completed" not in stderr and "turn.completed" not in stderr
    run = json.loads((tmp_path / "receipt.jsonl").read_text())
    records = [json.loads(line) for line in (tmp_path / "lifecycle").read_text().splitlines()]
    terminal, = [r for r in records if r["terminal"]]
    approvals = list((tmp_path / "reviews").rglob("*.json"))
    if not fault:
        approval, = approvals
        assert json.loads(approval.read_text())["verdict"] == "PASS"
        assert "event_capture" not in run and "event_capture" not in terminal
        assert run["usage_status"] == "complete" and run["verdict_class"]
        assert terminal["state"] == "completed"
        return
    assert not approvals
    assert not list(tmp_path.glob("*.verdict.pre-error"))
    failure = "terminal_accounting" if budget else "terminal_policy" if denial else "terminal_recording"
    assert (tmp_path / "failure").read_text().strip() == failure
    assert "STATUS: error" in verdict and failure in verdict and "STATUS: pass" not in verdict
    assert "Tokens: unknown" in summary.read_text()
    result = terminal["result"]
    assert result["failure_class"] == failure and failure in result["verdict"]
    assert result["findings"] is None and "verdict_class" not in run
    assert terminal["state"] == run["outcome"] == "failed"
    assert result["exit_code"] == run["exit_code"] == (code or 1)
    assert run["usage_status"] == "unavailable"
    assert (run["tokens_in"], run["tokens_out"]) == (None, None)
    assert run["event_capture"] == terminal["event_capture"] == {
        "provider_exit_code": code,
        "provider_events_exit_code": 6 if fault in ("events", "both") else 0,
        "review_events_exit_code": (
            {"ledger": 8, "both": 8, "directory": 1}.get(fault, 0) if (budget and ledger) else None
        ),
    }


@pytest.mark.parametrize("native", AWK_MODES)
@pytest.mark.parametrize("budget,fault,expected", [
    (False, None, ["quota_exhausted", "quota_exhausted"]),
    (False, "events", ["terminal_recording"]),
    (True, "ledger", ["terminal_accounting"]),
])
def test_capture_fault_stops_capacity_fallback(tmp_path, launch, native, budget, fault, expected):
    proc = launch(QUOTA + EVENTS, payload="VERDICT: PASS", receipt="fallback",
                  native=native, budget=budget, ledger=True, fault=fault)
    assert proc.returncode == 1, proc.stderr
    assert (tmp_path / "launched").read_text().splitlines() == ["exec"] * len(expected)
    records = [json.loads(line) for line in (tmp_path / "lifecycle").read_text().splitlines()]
    failures = [r["result"]["failure_class"] for r in records if r["terminal"]]
    assert failures == expected


@pytest.mark.parametrize("budget,ledger", [(False, False), (False, True), (True, True)])
def test_capture_ignores_display_exit(tmp_path, launch, budget, ledger):
    verdict, _, _ = launch(payload="VERDICT: PASS", native=True, budget=budget, ledger=ledger, fault="parser")
    assert (tmp_path / "parsed").exists()
    assert "STATUS: pass" in verdict


def test_capture_fault_does_not_archive_an_unrelated_pass(tmp_path, launch):
    (tmp_path / "result.verdict").write_text("STATUS: pass\n")
    verdict, _, _ = launch(payload="VERDICT: PASS", fault="events")
    assert "STATUS: error" in verdict and "terminal_recording" in verdict
    assert not (tmp_path / "result.verdict.pre-error").exists()


@pytest.mark.parametrize("native", AWK_MODES)
@pytest.mark.parametrize("code", [0, 17])
@pytest.mark.parametrize("budget,ledger", [(False, False), (False, True), (True, True)])
def test_review_ledger_respects_usage_isolation(tmp_path, launch, native, code, budget, ledger):
    """Preserve #309 usage=0 ledger isolation across both GNU and non-GNU awk paths."""
    path = tmp_path / "ledger"
    prefix = b'{"type":"earlier"}\n' if ledger else b""
    if prefix:
        path.write_bytes(prefix)
    launch(code=code, native=native, budget=budget, ledger=ledger)
    if budget and ledger:
        assert path.read_bytes() == prefix + EVENTS.encode()
    elif ledger:
        assert path.read_bytes() == prefix
    else:
        assert not path.exists()


@pytest.mark.parametrize("native", AWK_MODES)
def test_usage_zero_ignores_ledger_faults(tmp_path, launch, native):
    """When CLAVAIN_REQUIRE_USAGE=0, an unwritable ledger path is never opened."""
    verdict, _, _ = launch(payload="VERDICT: PASS", native=native, budget=False, ledger=True, fault="directory")
    assert "STATUS: pass" in verdict
    assert (tmp_path / "ledger").is_dir() and not list((tmp_path / "ledger").iterdir())


@pytest.mark.parametrize("native", AWK_MODES)
def test_missing_required_destination_stops_before_launch(launch, native):
    launch(native=native, budget=True, ledger=False)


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
