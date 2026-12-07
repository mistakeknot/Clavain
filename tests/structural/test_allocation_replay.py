"""Exercise the packaged allocator with isolated, file-only inputs."""
import copy
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/fleet-allocation-replay.py"
FIXTURE = ROOT / "tests/fixtures/allocation/replay-v1.json"


@pytest.fixture
def capture():
    return json.loads(FIXTURE.read_text())


def run_capture(tmp_path, capture, *, isolated=False):
    env = {"PATH": "", "TZ": "Pacific/Honolulu", "PYTHONHASHSEED": "42"} if isolated else None
    return subprocess.run(
        [sys.executable, str(COMMAND), "-"], input=json.dumps(capture), text=True,
        capture_output=True, cwd=tmp_path, env=env,
    )


def decisions(result):
    assert result.returncode == 0, result.stderr
    return {
        (snapshot["id"], job["id"]): job
        for snapshot in json.loads(result.stdout)["snapshots"]
        for job in snapshot["jobs"]
    }


def test_replay_is_deterministic_and_compares_decisions(tmp_path, capture):
    result = run_capture(tmp_path, capture)
    for snapshot in capture["snapshots"]:
        for key in ("jobs", "hosts", "quotas"):
            snapshot[key].reverse()
    capture["snapshots"].reverse()
    assert run_capture(tmp_path, capture, isolated=True).stdout == result.stdout

    jobs = decisions(result)
    reviewer = jobs["competition", "reviewer"]
    assert reviewer["comparison"] == "match"
    assert reviewer["proposed"]["model"] == "claude-opus-5-5"
    assert jobs["competition", "high"]["proposed"]["machine"] == "compute-a"
    assert jobs["competition", "low"]["proposed"]["status"] == "wait"
    assert jobs["forecast", "routine"]["comparison"] == "changed"
    assert jobs["forecast", "routine"]["proposed"]["machine"] == "compute-b"
    assert jobs["incomplete", "no-compute"]["comparison"] == "unrecorded"
    assert jobs["incomplete", "no-compute"]["proposed"]["status"] == "wait"
    assert "stale_quota" in jobs["stale", "stale-quota"]["reasons"]


def test_quota_is_shared_across_hosts_and_burn_cannot_supply_quota(tmp_path, capture):
    snapshot = capture["snapshots"][1]
    snapshot["hosts"] = [snapshot["hosts"][0], dict(snapshot["hosts"][0], id="compute-c")]
    snapshot["quotas"][0].update(used_bps=9500, forecast_burn_bps=0)
    snapshot["jobs"].append(dict(snapshot["jobs"][0], id="second", priority=4))
    capture["snapshots"] = [snapshot]
    jobs = decisions(run_capture(tmp_path, capture))
    assert jobs["forecast", "routine"]["proposed"]["machine"] == "compute-a"
    assert "quota_exhausted" in jobs["forecast", "second"]["reasons"]


def test_review_ignores_forecast_and_preserves_resolved_primary(tmp_path, capture):
    snapshot = capture["snapshots"][0]
    review = snapshot["jobs"][1]
    snapshot["jobs"] = [review]
    capture["snapshots"] = [snapshot]
    snapshot["quotas"][1]["forecast_burn_bps"] = None
    assert decisions(run_capture(tmp_path, capture))["competition", "reviewer"]["comparison"] == "match"
    snapshot["hosts"][1]["profiles"] = {"validation-sonnet": ["claude"]}
    assert decisions(run_capture(tmp_path, capture))["competition", "reviewer"]["proposed"]["status"] == "wait"


def test_same_model_and_explicitly_excluded_routes_cannot_allocate(tmp_path, capture):
    route = capture["routes"]["review"]
    route["profile_ref"] = route["excluded"][0]["profile_ref"]
    route["profile"] = route["excluded"][0]["profile"]
    assert decisions(run_capture(tmp_path, capture))["competition", "reviewer"]["proposed"]["status"] == "wait"
    route["excluded"] = []
    assert "producer_model_conflict" in decisions(run_capture(tmp_path, capture))["competition", "reviewer"]["reasons"]


@pytest.mark.parametrize("field", ["hosts", "quotas", "cost_bps", "route", "forecast_burn_bps"])
def test_unknown_evidence_can_only_remove_candidates(tmp_path, capture, field):
    snapshot = capture["snapshots"][1]
    capture["snapshots"] = [snapshot]
    if field in ("hosts", "quotas"):
        del snapshot[field]
    elif field == "forecast_burn_bps":
        for quota in snapshot["quotas"]:
            del quota[field]
    else:
        del snapshot["jobs"][0][field]
    proposed = decisions(run_capture(tmp_path, capture))["forecast", "routine"]["proposed"]
    assert proposed["status"] == "wait"


@pytest.mark.parametrize("bad_value", [-1, True, 1.5, "2"])
def test_malformed_capacity_is_rejected_before_writing_results(tmp_path, capture, bad_value):
    capture["snapshots"][-1]["hosts"][0]["free_slots"] = bad_value
    result = run_capture(tmp_path, capture)
    assert result.returncode == 2
    assert not result.stdout
    assert "free_slots" in result.stderr


def test_repeated_host_id_cannot_supply_ambiguous_capacity(tmp_path, capture):
    hosts = capture["snapshots"][0]["hosts"]
    hosts.append(copy.deepcopy(hosts[0]))
    result = run_capture(tmp_path, capture)
    assert result.returncode == 2
    assert not result.stdout
    assert "duplicate" in result.stderr


def test_route_cannot_be_reused_for_another_role_or_producer(tmp_path, capture):
    snapshot = capture["snapshots"][0]
    snapshot["jobs"][0]["role"] = "planning"
    snapshot["jobs"][1]["producer_model"] = "claude-opus-5-5"
    jobs = decisions(run_capture(tmp_path, capture))
    assert "route_role_mismatch" in jobs["competition", "low"]["reasons"]
    assert "route_producer_mismatch" in jobs["competition", "reviewer"]["reasons"]


def test_quota_requires_every_bound_window(tmp_path, capture):
    snapshot = capture["snapshots"][1]
    snapshot["hosts"][1]["profiles"]["routine-exec-sonnet"].append("missing-family-window")
    assert decisions(run_capture(tmp_path, capture))["forecast", "routine"]["proposed"]["machine"] == "compute-a"


@pytest.mark.parametrize("field,value,reason", [
    ("observed_at", "2026-01-01T12:01:00Z", "stale_quota"),
    ("resets_at", "2026-01-01T12:00:00Z", "stale_quota"),
    ("backend", "wrong", "quota_backend_mismatch"),
])
def test_quota_is_scoped_to_the_observation_and_window(tmp_path, capture, field, value, reason):
    snapshot = capture["snapshots"][1]
    snapshot["hosts"] = snapshot["hosts"][:1]
    snapshot["quotas"][0][field] = value
    job = decisions(run_capture(tmp_path, capture))["forecast", "routine"]
    assert job["proposed"]["status"] == "wait"
    assert reason in job["reasons"]


def test_fallback_with_different_role_cannot_enter_forecast_order(tmp_path, capture):
    capture["routes"]["routine"]["fallback_chain"][0]["profile"]["role"] = "validation"
    capture["snapshots"][1]["quotas"][0]["forecast_burn_bps"] = 9000
    job = decisions(run_capture(tmp_path, capture))["forecast", "routine"]
    assert job["proposed"]["machine"] == "compute-a"


def test_replay_does_not_mutate_capture(capture):
    replay = runpy.run_path(str(COMMAND))["replay"]
    original = copy.deepcopy(capture)
    assert replay(capture) == replay(capture)
    assert capture == original
