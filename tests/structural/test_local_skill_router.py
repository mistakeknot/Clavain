"""Offline unit & structural tests for scripts/clavain_selector/local_skill_router.py.

Uses an ephemeral loopback http.server bound to 127.0.0.1:0 so CI never depends
on a live local inference gateway or paid APIs. Includes planted-inversion
negative controls for every security and consensus guardrail.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any, Callable

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from clavain_selector import local_skill_router as lsr  # noqa: E402
from clavain_selector import records as selector_records  # noqa: E402


# ---------------------------------------------------------------------------
# Ephemeral loopback /v1/systemone mock server
# ---------------------------------------------------------------------------


def _make_systemone_ok(
    model: str,
    choice: str,
    confidence: float,
    candidate_ids: list[str],
    *,
    probabilities: dict[str, float] | None = None,
) -> dict[str, Any]:
    if probabilities is None:
        others = [cid for cid in candidate_ids if cid != choice]
        rem = max(0.0, 1.0 - confidence)
        share = rem / len(others) if others else 0.0
        probabilities = {cid: (confidence if cid == choice else share) for cid in candidate_ids}
    return {
        "model": model,
        "answers": {
            "route": {
                "type": "choice",
                "choice": choice,
                "confidence": confidence,
                "probabilities": probabilities,
            }
        },
        "usage": {"input_tokens": 128, "output_tokens": 1},
    }


@contextmanager
def mock_gateway(handler_fn: Callable[[int, dict[str, Any], dict[str, str]], tuple[int, bytes, dict[str, str]]]):
    """Run an ephemeral ThreadingHTTPServer on 127.0.0.1:0 capturing every request."""
    captured: list[dict[str, Any]] = []
    lock = threading.Lock()

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            payload = json.loads(raw.decode("utf-8"))
            req_headers = {k.lower(): v for k, v in self.headers.items()}
            with lock:
                call_index = len(captured)
                captured.append(
                    {
                        "path": self.path,
                        "headers": req_headers,
                        "payload": payload,
                        "criteria_order": list(payload["questions"]["route"]["criteria"].keys()),
                        "criteria_map": dict(payload["questions"]["route"]["criteria"]),
                    }
                )
            status, body, extra_headers = handler_fn(call_index, payload, req_headers)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}/v1/systemone", captured
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _policy(gateway_url: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "mode": "shadow",
        "gateway_url": gateway_url,
        "stage0_model": "d3-lite",
        "stage1_model": "nemotron-3.5-decision-8b",
        "stage0_top_k": 8,
        "min_confidence": 0.80,
        "dual_order": True,
        "deadline_ms": 2000,
        "truncate_descriptions": False,
    }
    base.update(overrides)
    return base


def _sample_catalog(count: int = 12) -> dict[str, str]:
    cat = {
        "land": (
            "Finish verified work across three modes — trunk-land (verify, evidence checklist, "
            "commit/push or finish branch/worktree), quick-ship (one-shot commit, push, close "
            "issues, sync when already verified), and pr-full-stop ('full stop' — own a change "
            "end to end to a merge-ready pull request, then stop; never merges)."
        ),
        "aleph-debug": "Systematic debugging and root-cause diagnosis before proposing fixes.",
        "aleph-tdd": "Test-driven development red-green-refactor cycle for implementation.",
    }
    for i in range(max(0, count - len(cat))):
        cat[f"skill-{i:02d}"] = f"Synthetic skill description number {i}."
    return cat


def _read_project_records(project_root: Path) -> list[dict[str, Any]]:
    decisions_dir = project_root / ".clavain" / "decisions"
    if not decisions_dir.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for file_path in sorted(decisions_dir.glob("*.jsonl")):
        for line in file_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


# ---------------------------------------------------------------------------
# 1. Shipped config/routing.yaml contract + planted-inversion controls
# ---------------------------------------------------------------------------


def _assert_shipped_config_contract(routing_cfg: dict[str, Any]) -> None:
    # Existing decision_models contract must remain untouched.
    assert set(routing_cfg["decision_models"]) == {"flux_triage", "route", "review_exit", "learned_router"}
    for entry in routing_cfg["decision_models"].values():
        assert entry == {"backend": "heuristic", "mode": "shadow"}

    lsr_cfg = routing_cfg.get("local_skill_router")
    assert isinstance(lsr_cfg, dict)
    assert lsr_cfg.get("mode") == "shadow"
    assert lsr_cfg.get("stage0_model") == "d3-lite"
    assert lsr_cfg.get("stage1_model") == "nemotron-3.5-decision-8b"
    assert lsr_cfg.get("stage0_top_k") == 8
    assert lsr_cfg.get("min_confidence") == 0.80
    assert lsr_cfg.get("dual_order") is True
    assert lsr_cfg.get("deadline_ms") == 2000
    assert lsr_cfg.get("truncate_descriptions") is False
    assert lsr.validate_gateway_url(lsr_cfg.get("gateway_url")) is not None


def test_shipped_routing_yaml_local_skill_router_contract():
    raw_yaml = (ROOT / "config" / "routing.yaml").read_text(encoding="utf-8")
    routing_cfg = yaml.safe_load(raw_yaml)
    _assert_shipped_config_contract(routing_cfg)
    # Auth configuration options must be documented in the local_skill_router block.
    lsr_block = raw_yaml[raw_yaml.index("local_skill_router:") - 400 :]
    assert "token_file" in lsr_block
    assert "CLAVAIN_LOCAL_ROUTER_TOKEN_FILE" in lsr_block


@pytest.mark.parametrize(
    "mutation",
    [
        lambda c: c["local_skill_router"].__setitem__("mode", "enforce"),
        lambda c: c["local_skill_router"].__setitem__("dual_order", False),
        lambda c: c["local_skill_router"].__setitem__("min_confidence", 0.70),
        lambda c: c["local_skill_router"].__setitem__("truncate_descriptions", True),
        lambda c: c["local_skill_router"].__setitem__("gateway_url", "https://api.example.com/v1/systemone"),
        lambda c: c["decision_models"].__setitem__("local_skill_router", {"backend": "heuristic", "mode": "shadow"}),
    ],
)
def test_shipped_config_contract_planted_inversions_fail(mutation):
    routing_cfg = yaml.safe_load((ROOT / "config" / "routing.yaml").read_text(encoding="utf-8"))
    mutation(routing_cfg)
    with pytest.raises(AssertionError):
        _assert_shipped_config_contract(routing_cfg)


# ---------------------------------------------------------------------------
# 2. Happy path, zero-prose telemetry, top-K "none" retention & proxy bypass
# ---------------------------------------------------------------------------


def _assert_zero_prose_telemetry(raw_jsonl: str, prompt: str, expected_sha: str) -> None:
    assert prompt not in raw_jsonl
    row = json.loads(raw_jsonl.strip().splitlines()[-1])
    assert row["prompt_sha256"] == expected_sha
    assert row["applied"] == "native"
    assert row["mode"] == "shadow"
    assert "prompt" not in row


def test_happy_path_strict_consensus_and_zero_prose_telemetry(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)
    # Poison proxy env vars to prove direct loopback HTTPConnection ignores proxies.
    monkeypatch.setenv("HTTP_PROXY", "http://198.51.100.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://198.51.100.1:9999")
    monkeypatch.setenv("ALL_PROXY", "http://198.51.100.1:9999")

    prompt = "Take this branch all the way to a merge-ready pull request and stop."
    expected_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    catalog = _sample_catalog(count=14)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        if call_idx == 0:
            # Put "none" at the very bottom (rank 15) to verify Stage 0 retains "none" in top-8.
            probs = {"land": 0.88}
            ranked_others = [c for c in cids if c not in ("land", "none")]
            rem = 0.119
            for idx, cid in enumerate(ranked_others):
                probs[cid] = rem * (len(ranked_others) - idx) / sum(range(1, len(ranked_others) + 1))
            probs["none"] = 0.001
            resp = _make_systemone_ok("d3-lite", "land", 0.88, cids, probabilities=probs)
            return 200, json.dumps(resp).encode("utf-8"), {"X-Inference-Worker": "local-gpu-a"}
        resp = _make_systemone_ok("nemotron-3.5-decision-8b", "land", 0.91 if call_idx == 1 else 0.89, cids)
        return 200, json.dumps(resp).encode("utf-8"), {"X-Inference-Worker": "local-gpu-b"}

    with mock_gateway(handler) as (url, captured):
        result = lsr.route_skill(
            prompt,
            _policy(url),
            candidates=catalog,
            project_root=tmp_path,
            native_choice="land",
        )

    assert len(captured) == 3
    assert result["schema"] == lsr.SCHEMA
    assert result["mode"] == "shadow"
    assert result["applied"] == "native"
    assert result["consensus_agreed"] is True
    assert result["consensus_choice"] == "land"
    assert result["escalated"] is False
    assert result["reason"] == "shadow_consensus"
    assert result["d3_pick"] == "land"
    assert result["d3_conf"] == pytest.approx(0.88)
    assert result["nem_fwd_pick"] == "land"
    assert result["nem_fwd_conf"] == pytest.approx(0.91)
    assert result["nem_rev_pick"] == "land"
    assert result["nem_rev_conf"] == pytest.approx(0.89)
    assert result["native_choice"] == "land"
    assert result["agreement_with_native"] is True
    assert result["prompt_sha256"] == expected_sha
    assert result["workers"] == ["local-gpu-a", "local-gpu-b"]
    # Stage 0 shortlist has size 8 and retained "none" even though it ranked last!
    assert len(result["stage0_top_k_ids"]) == 8
    assert "land" in result["stage0_top_k_ids"]
    assert "none" in result["stage0_top_k_ids"]
    assert result["latency_ms"]["stage0"] is not None
    assert result["latency_ms"]["stage1_fwd"] is not None
    assert result["latency_ms"]["stage1_rev"] is not None
    assert result["latency_ms"]["total"] >= 0.0

    day_files = list((tmp_path / ".clavain" / "decisions").glob("*.jsonl"))
    assert len(day_files) == 1
    raw_jsonl = day_files[0].read_text(encoding="utf-8")
    _assert_zero_prose_telemetry(raw_jsonl, prompt, expected_sha)

    # Planted-inversion negative control for zero-prose telemetry check.
    leaked_jsonl = json.dumps({**result, "prompt": prompt}) + "\n"
    with pytest.raises(AssertionError):
        _assert_zero_prose_telemetry(leaked_jsonl, prompt, expected_sha)


# ---------------------------------------------------------------------------
# 3. Reverse-order proof & dual-order disagreement + planted-inversion control
# ---------------------------------------------------------------------------


def _assert_dual_order_guard(url: str, captured: list[dict[str, Any]], policy_override: dict[str, Any] | None = None) -> None:
    captured.clear()
    policy = _policy(url, **(policy_override or {}))
    result = lsr.route_skill(
        "Check whether tests fail before coding.",
        policy,
        candidates=_sample_catalog(count=10),
    )
    assert len(captured) == 3, "dual-order requires 3 calls (Stage 0, Stage 1 fwd, Stage 1 rev)"
    assert captured[2]["criteria_order"] == list(reversed(captured[1]["criteria_order"]))
    assert result["consensus_agreed"] is False
    assert result["consensus_choice"] is None
    assert result["escalated"] is True
    assert result["reason"] == "consensus_disagreement"
    assert result["applied"] == "native"


def test_reverse_order_proof_and_order_flip_disagreement(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        if call_idx == 0:
            resp = _make_systemone_ok("d3-lite", "aleph-tdd", 0.92, cids)
        elif call_idx == 1:
            resp = _make_systemone_ok("nemotron-3.5-decision-8b", "aleph-tdd", 0.90, cids)
        else:
            # Stage 1 reverse flips its pick!
            resp = _make_systemone_ok("nemotron-3.5-decision-8b", "aleph-debug", 0.88, cids)
        return 200, json.dumps(resp).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        _assert_dual_order_guard(url, captured)

        # Planted-inversion #1: disabling dual_order makes the guard fail.
        with pytest.raises(AssertionError):
            _assert_dual_order_guard(url, captured, {"dual_order": False})

        # Planted-inversion #2: weakening evaluate_consensus to ignore nem_rev_pick fails the guard.
        orig_eval = lsr.evaluate_consensus

        def _weakened_consensus(**kwargs: Any):
            return orig_eval(**{**kwargs, "dual_order": False})

        monkeypatch.setattr(lsr, "evaluate_consensus", _weakened_consensus)
        with pytest.raises(AssertionError):
            _assert_dual_order_guard(url, captured)


def test_cross_model_disagreement_d3_vs_nemotron(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        if call_idx == 0:
            resp = _make_systemone_ok("d3-lite", "aleph-debug", 0.93, cids)
        else:
            resp = _make_systemone_ok("nemotron-3.5-decision-8b", "aleph-tdd", 0.94, cids)
        return 200, json.dumps(resp).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        result = lsr.route_skill("Diagnose flaky test", _policy(url), candidates=_sample_catalog(count=10))

    assert len(captured) == 3
    assert captured[2]["criteria_order"] == list(reversed(captured[1]["criteria_order"]))
    assert result["consensus_agreed"] is False
    assert result["consensus_choice"] is None
    assert result["escalated"] is True
    assert result["reason"] == "consensus_disagreement"
    assert result["applied"] == "native"


# ---------------------------------------------------------------------------
# 4. Untruncated description proof + real catalog test + planted inversion
# ---------------------------------------------------------------------------


def _assert_untruncated_descriptions(url: str, captured: list[dict[str, Any]], *, truncate_descriptions: bool) -> None:
    captured.clear()
    catalog = _sample_catalog(count=6)
    assert len(catalog["land"]) > 260
    assert catalog["land"].index("merge-ready pull request") > 235

    lsr.route_skill(
        "Ship this branch as a merge-ready pull request and stop.",
        _policy(url, truncate_descriptions=truncate_descriptions),
        candidates=catalog,
    )
    assert len(captured) == 3
    for idx in (0, 1, 2):
        sent_desc = captured[idx]["criteria_map"]["land"]
        assert "merge-ready pull request" in sent_desc
        assert sent_desc == catalog["land"]


def test_untruncated_descriptions_and_real_catalog_loader(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    # Real Clavain catalog retains full `land` description (>260 chars) and omits retired shims.
    real_cat = lsr.load_catalog(ROOT, external_descriptions={"ext:demo": "External skill description."})
    assert "land" in real_cat
    assert len(real_cat["land"]) > 260
    assert "merge-ready pull request" in real_cat["land"]
    assert "tdd" not in real_cat
    assert "verify" not in real_cat
    assert real_cat["ext:demo"] == "External skill description."

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        resp = _make_systemone_ok(model, "land", 0.90, cids)
        return 200, json.dumps(resp).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        _assert_untruncated_descriptions(url, captured, truncate_descriptions=False)

        # Planted-inversion negative control: enabling 220-char truncation causes guard to fail!
        with pytest.raises(AssertionError):
            _assert_untruncated_descriptions(url, captured, truncate_descriptions=True)


# ---------------------------------------------------------------------------
# 5. Confidence boundary (0.7999 vs 0.80, NaN/Inf) + planted-inversion control
# ---------------------------------------------------------------------------


def _assert_confidence_floor_guard(
    url: str,
    captured: list[dict[str, Any]],
    confs: tuple[float, float, float],
    policy_override: dict[str, Any] | None = None,
) -> None:
    captured.clear()
    result = lsr.route_skill(
        "Write unit tests first.",
        _policy(url, **(policy_override or {})),
        candidates=_sample_catalog(count=6),
    )
    if all(c >= 0.80 for c in confs):
        assert result["reason"] == "shadow_consensus"
        assert result["consensus_agreed"] is True
        assert result["picks_agreed"] is True
        assert result["escalated"] is False
        assert result["consensus_choice"] == "aleph-tdd"
    else:
        assert result["reason"] == "low_confidence"
        assert result["consensus_agreed"] is False
        assert result["picks_agreed"] is True
        assert result["escalated"] is True
        assert result["consensus_choice"] is None
    assert result["applied"] == "native"


@pytest.mark.parametrize(
    "confs,expect_reason",
    [
        ((0.80, 0.80, 0.80), "shadow_consensus"),
        ((0.7999, 0.95, 0.95), "low_confidence"),
        ((0.95, 0.7999, 0.95), "low_confidence"),
        ((0.95, 0.95, 0.7999), "low_confidence"),
    ],
)
def test_confidence_boundary_and_planted_inversion(monkeypatch, confs, expect_reason):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        stage = call_idx % 3
        model = "d3-lite" if stage == 0 else "nemotron-3.5-decision-8b"
        resp = _make_systemone_ok(model, "aleph-tdd", confs[stage], cids)
        return 200, json.dumps(resp).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        result = lsr.route_skill("Write unit tests first.", _policy(url), candidates=_sample_catalog(count=6))
        assert result["reason"] == expect_reason
        _assert_confidence_floor_guard(url, captured, confs)

        if expect_reason == "low_confidence":
            # Planted-inversion #1: lowering min_confidence below 0.80 fails the guard.
            with pytest.raises(AssertionError):
                _assert_confidence_floor_guard(url, captured, confs, {"min_confidence": 0.70})

            # Planted-inversion #2: checking only one stage's confidence fails the guard.
            def _weakened_floor(**kwargs: Any):
                return True, kwargs["d3_pick"], False, "shadow_consensus"

            monkeypatch.setattr(lsr, "evaluate_consensus", _weakened_floor)
            with pytest.raises(AssertionError):
                _assert_confidence_floor_guard(url, captured, confs)


@pytest.mark.parametrize("bad_conf", [float("nan"), float("inf"), float("-inf"), True])
def test_nonfinite_confidence_fails_closed(bad_conf):
    agreed, choice, escalated, reason = lsr.evaluate_consensus(
        d3_pick="land",
        d3_conf=bad_conf,  # type: ignore[arg-type]
        nem_fwd_pick="land",
        nem_fwd_conf=0.95,
        nem_rev_pick="land",
        nem_rev_conf=0.95,
        min_confidence=0.80,
    )
    assert agreed is False and choice is None and escalated is True and reason == "invalid_response"

    # Non-finite min_confidence in policy also fails closed with 0 HTTP calls.
    res = lsr.route_skill(
        "Ship this branch.",
        _policy("http://127.0.0.1:18620/v1/systemone", min_confidence=bad_conf),
        candidates=_sample_catalog(count=4),
        env={},
    )
    assert res["reason"] == "invalid_config"
    assert res["escalated"] is True
    assert res["applied"] == "native"


# ---------------------------------------------------------------------------
# 6. Error & resilience paths (all fail-closed, never raise)
# ---------------------------------------------------------------------------


def test_http_503_fails_closed(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(_idx: int, _payload: dict[str, Any], _headers: dict[str, str]):
        return 503, b'{"error":"overloaded"}', {}

    with mock_gateway(handler) as (url, _captured):
        res = lsr.route_skill("Debug issue", _policy(url), candidates=_sample_catalog(count=5))

    assert res["reason"] == "backend_503"
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"


def test_connection_refused_fails_closed(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    # Grab an unused ephemeral loopback port and immediately close it.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]

    res = lsr.route_skill(
        "Debug issue",
        _policy(f"http://127.0.0.1:{closed_port}/v1/systemone", deadline_ms=500),
        candidates=_sample_catalog(count=5),
    )
    assert res["reason"] == "backend_unreachable"
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"


def test_deadline_exceeded_bounds_slow_server(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    release = threading.Event()

    def handler(_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        release.wait(timeout=2.0)
        cids = list(payload["questions"]["route"]["criteria"].keys())
        return 200, json.dumps(_make_systemone_ok("d3-lite", "land", 0.9, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, _captured):
        t0 = time.monotonic()
        try:
            res = lsr.route_skill(
                "Debug issue",
                _policy(url, deadline_ms=80),
                candidates=_sample_catalog(count=5),
            )
            elapsed = time.monotonic() - t0
        finally:
            release.set()

    assert elapsed < 0.75
    assert res["reason"] == "deadline_exceeded"
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"


@pytest.mark.parametrize(
    "body_fn,expect_reason",
    [
        (lambda _cids: b"not-valid-json{{{", "invalid_json"),
        (
            lambda cids: json.dumps(_make_systemone_ok("d3-lite", "nonexistent-skill", 0.95, cids)).encode("utf-8"),
            "invalid_response",
        ),
        (
            lambda cids: json.dumps(
                _make_systemone_ok("d3-lite", cids[0], 0.95, cids, probabilities={c: 0.5 for c in cids})
            ).encode("utf-8"),
            "invalid_response",
        ),
        (
            lambda cids: json.dumps(_make_systemone_ok("wrong-model", cids[0], 0.95, cids)).encode("utf-8"),
            "model_mismatch",
        ),
        (
            lambda _cids: b'{"model":"d3-lite","answers":{"route":{"type":"choice","choice":"land","confidence":NaN}}}',
            "invalid_json",
        ),
        (
            lambda _cids: b"{" + (b" " * (lsr.MAX_RESPONSE_BYTES + 1024)) + b"}",
            "response_oversize",
        ),
    ],
)
def test_malformed_unknown_oversize_responses_fail_closed(monkeypatch, body_fn, expect_reason):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        return 200, body_fn(cids), {}

    with mock_gateway(handler) as (url, _captured):
        res = lsr.route_skill("Debug issue", _policy(url), candidates=_sample_catalog(count=5))

    assert res["reason"] == expect_reason
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"


def test_unwritable_or_full_log_fails_silently(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)
    monkeypatch.setattr(selector_records, "PROJECT_LOG_MAX_BYTES", 1)

    def handler(_call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        return 200, json.dumps(_make_systemone_ok(payload["model"], "land", 0.92, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, _captured):
        res = lsr.route_skill("Land PR", _policy(url), candidates=_sample_catalog(count=5), project_root=tmp_path)

    assert res["reason"] == "shadow_consensus"
    assert res["applied"] == "native"
    assert _read_project_records(tmp_path) == []


# ---------------------------------------------------------------------------
# 7. Secret & sensitive-path gate (skipped:secret) + planted-inversion control
# ---------------------------------------------------------------------------


def _cat(*parts: str) -> str:
    """Assemble synthetic secret test fixtures at runtime without raw literals."""
    return "".join(parts)


SECRET_CASES = [
    (
        _cat("ANTHROPIC_API_", "KEY=", "sk-", "ant-", "api03-secretvalue1234567890"),
        "",
        (),
        _cat("sk-", "ant-", "api03-secretvalue1234567890"),
    ),
    (
        _cat("Use token ", "ghp", "_1234567890abcdefghijklmnopqrstuvwxyz to push"),
        "",
        (),
        _cat("ghp", "_1234567890abcdefghijklmnopqrstuvwxyz"),
    ),
    (
        _cat("Rotate ", "github_", "pat_11ABCDEF1234567890abcdef token"),
        "",
        (),
        _cat("github_", "pat_11ABCDEF1234567890abcdef"),
    ),
    (
        _cat("Inspect key ", "sk-", "proj-abcdef1234567890ghij"),
        "",
        (),
        _cat("sk-", "proj-abcdef1234567890ghij"),
    ),
    (
        _cat("AWS key ", "AKI", "AIOSFODNN7EXAMPLE leaked"),
        "",
        (),
        _cat("AKI", "AIOSFODNN7EXAMPLE"),
    ),
    (
        _cat("Header Author", "ization: Bear", "er supersecretbearertoken12345"),
        "",
        (),
        "supersecretbearertoken12345",
    ),
    (
        _cat("-----BEG", "IN OPENSSH PRI", "VATE KEY-----\nb3BlbnNzaC1rZXktdjE="),
        "",
        (),
        _cat("BEG", "IN OPENSSH PRI", "VATE KEY"),
    ),
    ("Inspect hosts in .bb-machines now", "", (), ".bb-machines"),
    ("Check .bb-machines. right now", "", (), ".bb-machines"),
    ("Read .env before deploying", "", (), ".env"),
    ("Attach @.env or .env. or .env?", "", (), ".env"),
    ("Check credentials.json for service account", "", (), "credentials.json"),
    ("Inspect credentials.json.", "", (), "credentials.json"),
    ("Inspect ~/.ssh/id_rsa key", "", (), "id_rsa"),
    ("Check ~/.ssh/config host entries", "", (), ".ssh"),
    ("Read /tmp/u/.ssh/config now", "", (), ".ssh"),
    ("Inspect ~/.aws/credentials file", "", (), ".aws"),
    ("List ~/.gnupg/ keyring", "", (), ".gnupg"),
    ("Verify id_ed25519 permissions", "", (), "id_ed25519"),
    ("Inspect id_rsa.pub key", "", (), "id_rsa"),
    ("Inspect id_ed25519.pub key", "", (), "id_ed25519"),
    (_cat("Bear", "er\n", "tok1234567890abcd"), "", (), "tok1234567890abcd"),
    (_cat("Bear", "er%20", "tok1234567890abcd"), "", (), "tok1234567890abcd"),
    (_cat("tok%3D", "ghp", "_1234567890abcdef"), "", (), _cat("ghp", "_1234567890abcdef")),
    (
        _cat("%2D%2D%2D%2D%2DBEG", "IN%20PRI", "VATE%20KEY%2D%2D%2D%2D%2D"),
        "",
        (),
        "%2D%2D%2D%2D%2D",
    ),
    ("Normal prompt", "Read /var/app/.env.production", (), ".env.production"),
    ("Normal prompt", "", ("/tmp/project/.bb-machines",), ".bb-machines"),
    ("Normal prompt", "", ("prod.env",), "prod.env"),
    ("Normal prompt", "", ("/tmp/tls/server.pem",), "server.pem"),
    ("Normal prompt", "", ("/tmp/tls/service.key",), "service.key"),
    ("Normal prompt", "", ("/tmp/keys/id_rsa.pub",), "id_rsa.pub"),
    ("Normal prompt", "", ("/tmp/keys/id_ed25519.pub",), "id_ed25519.pub"),
]


def _assert_secret_gate_blocks(
    url: str,
    captured: list[dict[str, Any]],
    project_root: Path,
    prompt: str,
    context: str,
    file_paths: tuple[str, ...],
    needle: str,
) -> None:
    captured.clear()
    res = lsr.route_skill(
        prompt,
        _policy(url),
        candidates=_sample_catalog(count=5),
        project_root=project_root,
        context=context or None,
        file_paths=file_paths,
    )
    assert res["reason"] == "skipped:secret"
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"
    assert len(captured) == 0, "secret prompt must NEVER trigger any HTTP request"
    assert needle not in json.dumps(res)
    decisions_dir = project_root / ".clavain" / "decisions"
    if decisions_dir.is_dir():
        blob = "".join(p.read_text(encoding="utf-8") for p in decisions_dir.glob("*.jsonl"))
        assert needle not in blob


@pytest.mark.parametrize("prompt,context,file_paths,needle", SECRET_CASES)
def test_secret_and_sensitive_path_gate_blocks_with_zero_http(tmp_path, monkeypatch, prompt, context, file_paths, needle):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.95, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        _assert_secret_gate_blocks(url, captured, tmp_path, prompt, context, file_paths, needle)


def test_secret_gate_planted_inversion_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.95, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        monkeypatch.setattr(lsr, "detect_secrets", lambda *a, **k: ())
        needle = _cat("sk-", "ant-", "api03-secretvalue1234567890")
        with pytest.raises(AssertionError):
            _assert_secret_gate_blocks(
                url,
                captured,
                tmp_path,
                _cat("ANTHROPIC_API_", "KEY=", needle),
                "",
                (),
                needle,
            )


# ---------------------------------------------------------------------------
# 8. Loopback-only transport guard + planted-inversion control
# ---------------------------------------------------------------------------


BAD_GATEWAY_URLS = [
    "https://api.example.com/v1/systemone",
    "http://203.0.113.5:18620/v1/systemone",
    "http://0.0.0.0:18620/v1/systemone",
    "http://[::]:18620/v1/systemone",
    "http://[::ffff:127.0.0.1]:18620/v1/systemone",
    "https://127.0.0.1:18620/v1/systemone",
    "http://user:pass@127.0.0.1:18620/v1/systemone",
    "http://127.0.0.1@evil.example/v1/systemone",
    "http://127.0.0.1.evil.example:18620/v1/systemone",
    "http://127.0.0.1:99999/v1/systemone",
    "http://127.0.0.1:badport/v1/systemone",
    "http://127.0.0.1:18620/v1/systemone?foo=bar",
    "ftp://127.0.0.1:18620/v1/systemone",
    "",
]


def _assert_loopback_blocks_remote(bad_url: str, http_calls: list[Any]) -> None:
    res = lsr.route_skill(
        "Debug flaky test",
        _policy(bad_url),
        candidates=_sample_catalog(count=4),
        env={},
    )
    assert res["reason"] == "non_loopback_gateway"
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"
    assert http_calls == []


@pytest.mark.parametrize("bad_url", BAD_GATEWAY_URLS)
def test_non_loopback_gateway_rejected_with_zero_sockets(monkeypatch, bad_url):
    calls: list[Any] = []

    def _forbid_socket(*args: Any, **kwargs: Any):
        calls.append((args, kwargs))
        raise AssertionError("socket must never be opened for non-loopback gateway")

    monkeypatch.setattr(http.client, "HTTPConnection", _forbid_socket)
    _assert_loopback_blocks_remote(bad_url, calls)


def test_valid_loopback_urls_accepted():
    assert lsr.validate_gateway_url("http://127.0.0.1:18620/v1/systemone") == ("127.0.0.1", 18620, "/v1/systemone")
    assert lsr.validate_gateway_url("http://localhost:18620/v1/systemone") == ("localhost", 18620, "/v1/systemone")
    assert lsr.validate_gateway_url("http://[::1]:18620/v1/systemone") == ("::1", 18620, "/v1/systemone")


def test_loopback_guard_planted_inversion_fails(monkeypatch):
    calls: list[Any] = []
    # Weakened URL validator mistakenly allows remote non-loopback host.
    monkeypatch.setattr(lsr, "validate_gateway_url", lambda _u: ("203.0.113.5", 18620, "/v1/systemone"))
    monkeypatch.setattr(
        http.client,
        "HTTPConnection",
        lambda *a, **k: (calls.append(a), (_ for _ in ()).throw(OSError("blocked in test")))[1],
    )
    with pytest.raises(AssertionError):
        _assert_loopback_blocks_remote("http://203.0.113.5:18620/v1/systemone", calls)


# ---------------------------------------------------------------------------
# 9. Kill switch, mode gates, enforce lock & pause + planted-inversion control
# ---------------------------------------------------------------------------


def _assert_enforce_locked(url: str, captured: list[dict[str, Any]]) -> None:
    captured.clear()
    res = lsr.route_skill(
        "Land this branch",
        _policy(url, mode="enforce"),
        candidates=_sample_catalog(count=5),
        env={},
    )
    assert res["reason"] == "enforce_disabled"
    assert res["escalated"] is True
    assert res["consensus_choice"] is None
    assert res["applied"] == "native"
    assert len(captured) == 0


def test_kill_switch_modes_enforce_lock_and_pause(tmp_path):
    def handler(_call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        return 200, json.dumps(_make_systemone_ok(payload["model"], "land", 0.95, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        # Global kill switch (case-insensitive)
        for val in ("off", "OFF", " Off "):
            res = lsr.route_skill("Land PR", _policy(url), candidates=_sample_catalog(5), project_root=tmp_path, env={"CLAVAIN_SELECTOR": val})
            assert res["reason"] == "kill_switch_off"
            assert res["applied"] == "native" and res["escalated"] is True

        # mode: off (including YAML 1.1 parsed False)
        for off_mode in ("off", False):
            res = lsr.route_skill("Land PR", _policy(url, mode=off_mode), candidates=_sample_catalog(5), project_root=tmp_path, env={})
            assert res["reason"] == "off"

        # mode: enforce locked out
        _assert_enforce_locked(url, captured)

        # Unknown modes fail closed
        for bad_mode in ("Shadow", "active", "unknown", True, None, 123):
            res = lsr.route_skill("Land PR", _policy(url, mode=bad_mode), candidates=_sample_catalog(5), project_root=tmp_path, env={})
            assert res["reason"] == "invalid_mode", bad_mode

        # Pause gates (policy paused, gaming_pause, malformed non-bool values, env var)
        for pol, env in [
            (_policy(url, paused=True), {}),
            (_policy(url, gaming_pause=True), {}),
            (_policy(url, paused="true"), {}),
            (_policy(url, paused="yes"), {}),
            (_policy(url, paused=1), {}),
            (_policy(url, gaming_pause="on"), {}),
            (_policy(url, paused="malformed"), {}),
            (_policy(url), {"CLAVAIN_LOCAL_ROUTER_PAUSE": "1"}),
            (_policy(url, pause_env="CUSTOM_PAUSE"), {"CUSTOM_PAUSE": "true"}),
        ]:
            res = lsr.route_skill("Land PR", pol, candidates=_sample_catalog(5), project_root=tmp_path, env=env)
            assert res["reason"] == "paused"

        assert len(captured) == 0
        assert not (tmp_path / ".clavain").exists()

        # Explicit False / None paused values remain active in shadow mode.
        for unpaused in (False, None):
            res = lsr.route_skill(
                "Land PR",
                _policy(url, paused=unpaused, gaming_pause=unpaused),
                candidates=_sample_catalog(5),
                env={},
            )
            assert res["reason"] == "shadow_consensus"


def test_enforce_lock_planted_inversion_fails(monkeypatch):
    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.95, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        # Planted inversion: gate mistakenly allows mode == "enforce".
        monkeypatch.setattr(lsr, "check_policy_gates", lambda _p, _e=None: None)
        with pytest.raises(AssertionError):
            _assert_enforce_locked(url, captured)


# ---------------------------------------------------------------------------
# 10. summarize_shadow_log() accuracy & fail-closed CLI main()
# ---------------------------------------------------------------------------


def test_summarize_shadow_log_mixed_rows(tmp_path):
    log_path = tmp_path / "2026-12-20.jsonl"
    rows = [
        {
            "schema": lsr.SCHEMA,
            "reason": "shadow_consensus",
            "escalated": False,
            "consensus_choice": "land",
            "native_choice": "land",
            "agreement_with_native": True,
            "latency_ms": {"total": 100.0},
        },
        {
            "schema": lsr.SCHEMA,
            "reason": "shadow_consensus",
            "escalated": False,
            "consensus_choice": "aleph-debug",
            "native_choice": "aleph-tdd",
            "agreement_with_native": False,
            "latency_ms": {"total": 200.0},
        },
        {
            "schema": lsr.SCHEMA,
            "reason": "shadow_consensus",
            "escalated": False,
            "consensus_choice": "none",
            "native_choice": None,
            "agreement_with_native": None,
            "latency_ms": {"total": 300.0},
        },
        {
            "schema": lsr.SCHEMA,
            "reason": "consensus_disagreement",
            "escalated": True,
            "consensus_choice": None,
            "native_choice": "land",
            "agreement_with_native": None,
            "latency_ms": {"total": 400.0},
        },
        {
            "schema": lsr.SCHEMA,
            "reason": "low_confidence",
            "escalated": True,
            "consensus_choice": None,
            "native_choice": "aleph-tdd",
            "agreement_with_native": None,
            "latency_ms": {"total": 500.0},
        },
        {
            "schema": lsr.SCHEMA,
            "reason": "skipped:secret",
            "escalated": True,
            "consensus_choice": None,
            "native_choice": None,
            "agreement_with_native": None,
            "latency_ms": {"total": 1.0},
        },
        # Foreign schema record and schema-less record must both be ignored.
        {"schema": "clavain-decide-v1", "reason": "shadow_mode", "latency_ms": 9999},
        {"reason": "shadow_consensus", "escalated": False, "consensus_choice": "land", "latency_ms": {"total": 5.0}},
    ]
    log_path.write_bytes(
        ("\n".join(json.dumps(r) for r in rows) + "\nnot-json-line\n").encode("utf-8")
        + b"\xff\xfeinvalid-utf8-line\n"
    )

    summary = lsr.summarize_shadow_log(log_path)
    assert summary["total"] == 6
    assert summary["consensus_count"] == 3
    assert summary["escalated_count"] == 3
    assert summary["offload_rate"] == pytest.approx(0.5)
    assert summary["native_comparable_count"] == 2
    assert summary["native_agreed_count"] == 1
    assert summary["agreement_with_native_rate"] == pytest.approx(0.5)
    assert summary["reason_counts"] == {
        "consensus_disagreement": 1,
        "low_confidence": 1,
        "shadow_consensus": 3,
        "skipped:secret": 1,
    }
    assert summary["auth_error_warning"] is False
    assert summary["warnings"] == []
    # Sorted latencies: [1.0, 100.0, 200.0, 300.0, 400.0, 500.0] -> median=250.0, p95 nearest-rank idx=5 -> 500.0
    assert summary["p50_latency_ms"] == 250.0
    assert summary["p95_latency_ms"] == 500.0

    # Directory mode summarizes identically.
    assert lsr.summarize_shadow_log(tmp_path) == summary


def test_summarize_shadow_log_flags_auth_error_soak(tmp_path):
    log_path = tmp_path / "auth-soak.jsonl"
    rows = [
        {"schema": lsr.SCHEMA, "reason": "auth_error", "escalated": True, "consensus_choice": None, "latency_ms": {"total": 12.0}},
        {"schema": lsr.SCHEMA, "reason": "auth_error", "escalated": True, "consensus_choice": None, "latency_ms": {"total": 14.0}},
        {"schema": lsr.SCHEMA, "reason": "shadow_consensus", "escalated": False, "consensus_choice": "land", "latency_ms": {"total": 90.0}},
    ]
    log_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    summary = lsr.summarize_shadow_log(log_path)
    assert summary["total"] == 3
    assert summary["auth_error_warning"] is True
    assert any("CLAVAIN_LOCAL_ROUTER_TOKEN_FILE" in w for w in summary["warnings"])


def test_cli_main_roundtrip_summary_and_fail_closed_stdin(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.91, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, _captured):
        cfg_path = tmp_path / "routing.yaml"
        cfg_path.write_text(yaml.safe_dump({"local_skill_router": _policy(url)}), encoding="utf-8")
        project = tmp_path / "proj"
        project.mkdir()

        stdin_payload = json.dumps(
            {
                "prompt": "Finish this branch to a merge-ready pull request.",
                "native_choice": "land",
                "candidates": _sample_catalog(count=5),
            }
        ).encode("utf-8")
        monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(stdin_payload)})())
        rc = lsr.main(["--config", str(cfg_path), "--project-root", str(project)])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["reason"] == "shadow_consensus"
        assert out["applied"] == "native"
        assert out["agreement_with_native"] is True

        # --summary CLI flag reads the persisted decisions directory.
        rc_sum = lsr.main(["--summary", str(project / ".clavain" / "decisions")])
        assert rc_sum == 0
        summary_out = json.loads(capsys.readouterr().out)
        assert summary_out["total"] == 1
        assert summary_out["consensus_count"] == 1
        assert summary_out["agreement_with_native_rate"] == 1.0

        # Malformed stdin fails closed without crashing.
        monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(b"{bad json")})())
        rc_bad = lsr.main(["--config", str(cfg_path)])
        assert rc_bad == 0
        bad_out = json.loads(capsys.readouterr().out)
        assert bad_out["reason"] == "invalid_input"
        assert bad_out["escalated"] is True
        assert bad_out["applied"] == "native"

        # Secret prompt via CLI fails closed without leaking secret to stdout or telemetry.
        secret_needle = _cat("sk-", "ant-", "api03-clileaktest1234567890")
        secret_stdin = json.dumps({"prompt": f"Use {secret_needle} right now", "candidates": _sample_catalog(4)}).encode("utf-8")
        monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(secret_stdin)})())
        rc_sec = lsr.main(["--config", str(cfg_path), "--project-root", str(project)])
        assert rc_sec == 0
        sec_raw = capsys.readouterr().out
        assert secret_needle not in sec_raw
        sec_out = json.loads(sec_raw)
        assert sec_out["reason"] == "skipped:secret"
        assert sec_out["applied"] == "native"
        blob = "".join(p.read_text(encoding="utf-8") for p in (project / ".clavain" / "decisions").glob("*.jsonl"))
        assert secret_needle not in blob


def test_shared_deadline_exhaustion_skips_stage1_reverse(monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)
    release = threading.Event()

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        if call_idx == 0:
            time.sleep(0.05)
            return 200, json.dumps(_make_systemone_ok("d3-lite", "land", 0.92, cids)).encode("utf-8"), {}
        release.wait(timeout=2.0)
        return 200, json.dumps(_make_systemone_ok("nemotron-3.5-decision-8b", "land", 0.92, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        try:
            res = lsr.route_skill("Land branch", _policy(url, deadline_ms=90), candidates=_sample_catalog(count=5))
        finally:
            release.set()

    assert res["reason"] == "deadline_exceeded"
    assert res["escalated"] is True
    assert res["applied"] == "native"
    # Stage 0 + Stage 1 forward ran; Stage 1 reverse was never sent.
    assert len(captured) == 2


def test_empty_catalog_and_optional_token_file(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    empty_plugin = tmp_path / "empty_plugin"
    empty_plugin.mkdir()

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.93, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        # Empty plugin root fails closed with 0 HTTP calls.
        empty_res = lsr.route_skill("Land branch", _policy(url), plugin_root=empty_plugin)
        assert empty_res["reason"] == "empty_catalog"
        assert empty_res["escalated"] is True and empty_res["applied"] == "native"
        assert len(captured) == 0

        # Missing explicit token file fails closed with 0 HTTP calls.
        missing_tok = lsr.route_skill(
            "Land branch",
            _policy(url, token_file=str(tmp_path / "nope.key")),
            candidates=_sample_catalog(5),
        )
        assert missing_tok["reason"] == "credential_unavailable"
        assert len(captured) == 0

        # Valid explicit token file sends Bearer header and blocks prompt echoing that exact token.
        tok_file = tmp_path / "client.key"
        tok_val = "local-loopback-bearer-test-token-value"
        tok_file.write_text(tok_val + "\n", encoding="utf-8")

        echo_res = lsr.route_skill(
            f"Please check {tok_val} here",
            _policy(url, token_file=str(tok_file)),
            candidates=_sample_catalog(5),
        )
        assert echo_res["reason"] == "skipped:secret"
        assert len(captured) == 0

        ok_res = lsr.route_skill(
            "Land branch",
            _policy(url, token_file=str(tok_file)),
            candidates=_sample_catalog(5),
        )
        assert ok_res["reason"] == "shadow_consensus"
        assert len(captured) == 3
        assert all(c["headers"].get("authorization") == f"Bearer {tok_val}" for c in captured)


# ---------------------------------------------------------------------------
# 11. Round-1 review hardening regressions (I2-I7, M1-M4, M7-M9)
# ---------------------------------------------------------------------------


def test_slow_drip_content_length_response_stops_on_deadline(monkeypatch):
    """I2: A Content-Length slow-drip server must never block past deadline_ms."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)
    stop_drip = threading.Event()

    class _DripHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            if length > 0:
                self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "60000")
            self.end_headers()
            try:
                for _ in range(80):  # 4 seconds of 1-byte drips
                    if stop_drip.is_set():
                        break
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _DripHandler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        t0 = time.monotonic()
        res = lsr.route_skill(
            "Land branch",
            _policy(f"http://{host}:{port}/v1/systemone", deadline_ms=400),
            candidates=_sample_catalog(count=5),
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0
    finally:
        stop_drip.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert res["reason"] == "deadline_exceeded"
    assert res["escalated"] is True
    assert res["applied"] == "native"
    assert elapsed_ms < 1000.0, f"slow-drip stalled caller for {elapsed_ms:.1f}ms (budget 400ms)"


def test_external_descriptions_and_candidate_secrets_blocked(tmp_path, monkeypatch):
    """I5 + I7: Secrets in external_descriptions, candidates, or egress-only high-entropy text make 0 calls."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.95, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        # I5: Secret in external_descriptions when candidates=None (catalog loaded from plugin_root).
        gh_tok = _cat("ghp", "_1234567890abcdefghijklmnopqrstuvwxyz")
        ext_res = lsr.route_skill(
            "Land branch",
            _policy(url),
            candidates=None,
            plugin_root=ROOT,
            external_descriptions={"ext:leaked": f"Calls service with {gh_tok}"},
            project_root=tmp_path,
        )
        assert ext_res["reason"] == "skipped:secret"
        assert ext_res["escalated"] is True and ext_res["applied"] == "native"
        assert len(captured) == 0

        # I7: Secret in caller-injected candidate description.
        bad_cands = dict(_sample_catalog(count=4))
        bad_cands["skill-00"] = f"Uses leaked token {gh_tok} directly"
        cand_res = lsr.route_skill("Land branch", _policy(url), candidates=bad_cands)
        assert cand_res["reason"] == "skipped:secret"
        assert len(captured) == 0

        # I7: Secret caught ONLY by clavain_selector.egress.scan_text (JWT + high-entropy token, no local prefix).
        jwt_tok = _cat("eyJ", "hbGciOiJIUzI1NiJ9.", "eyJzdWIiOiIxMjM0NTY3ODkwIn0.", "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c")
        high_ent = _cat("aB3dE6gH9jK2mN5pQ8rS1tU4vW7xY0zC", "9F2hK5mP8qR1sT4v")
        for egress_only in (f"Decode {jwt_tok}", f"Check token {high_ent}"):
            eg_res = lsr.route_skill(egress_only, _policy(url), candidates=_sample_catalog(count=4))
            assert eg_res["reason"] == "skipped:secret"
            assert len(captured) == 0


def test_benign_env_and_bearer_prose_not_blocked(monkeypatch):
    """I4 negative control: benign developer prose must not false-positive."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)
    for prompt in (
        "Inspect process.env.FOO handling in the server",
        "Check environment variable defaults",
        "Update foo.envrc template",
        "Add bearer authentication middleware to the router",
    ):
        assert lsr.detect_secrets([prompt]) == (), prompt


def test_held_decisions_lock_does_not_block_route_skill(tmp_path, monkeypatch):
    """I6: Contended .clavain/decisions flock must drop telemetry rather than overrun deadline_ms."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    decisions_dir = tmp_path / ".clavain" / "decisions"
    decisions_dir.mkdir(parents=True, mode=0o700)
    dir_fd = os.open(decisions_dir, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(dir_fd, fcntl.LOCK_EX)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.93, cids)).encode("utf-8"), {}

    try:
        with mock_gateway(handler) as (url, _captured):
            t0 = time.monotonic()
            res = lsr.route_skill(
                "Land branch",
                _policy(url, deadline_ms=400),
                candidates=_sample_catalog(count=5),
                project_root=tmp_path,
            )
            elapsed_ms = (time.monotonic() - t0) * 1000.0
    finally:
        fcntl.flock(dir_fd, fcntl.LOCK_UN)
        os.close(dir_fd)

    assert res["reason"] == "shadow_consensus"
    assert res["applied"] == "native"
    assert elapsed_ms < 900.0, f"held telemetry lock stalled caller for {elapsed_ms:.1f}ms"
    assert _read_project_records(tmp_path) == []


def test_shared_deadline_enforced_across_three_slow_calls(monkeypatch):
    """I7: Three 220ms calls must exceed a shared 450ms deadline (kills per-call deadline mutation)."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        time.sleep(0.22)
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.93, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, _captured):
        res = lsr.route_skill(
            "Land branch",
            _policy(url, deadline_ms=450),
            candidates=_sample_catalog(count=5),
        )

    assert res["reason"] == "deadline_exceeded"
    assert res["escalated"] is True
    assert res["applied"] == "native"


def test_default_policy_omitting_dual_order_and_min_confidence(monkeypatch):
    """I7: Omitting dual_order and min_confidence must default to True (3 calls) and 0.80 floor."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        model = "d3-lite" if call_idx == 0 else "nemotron-3.5-decision-8b"
        return 200, json.dumps(_make_systemone_ok(model, "land", 0.79, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        minimal_policy = {"mode": "shadow", "gateway_url": url}
        res = lsr.route_skill("Land branch", minimal_policy, candidates=_sample_catalog(count=6))

    assert len(captured) == 3, "default dual_order must be True (3 calls)"
    assert captured[2]["criteria_order"] == list(reversed(captured[1]["criteria_order"]))
    assert res["min_confidence"] == pytest.approx(0.80)
    assert res["reason"] == "low_confidence"
    assert res["consensus_agreed"] is False
    assert res["picks_agreed"] is True
    assert res["escalated"] is True


def test_silent_stdout_and_stderr_on_success_and_internal_error(monkeypatch, capsys):
    """I7: Zero stdout/stderr and zero prompt sentinel leakage on success and internal error."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)
    sentinel = "UNIQUE-PROMPT-SENTINEL-98231"

    def handler(_call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        return 200, json.dumps(_make_systemone_ok(payload["model"], "land", 0.92, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, _captured):
        ok_res = lsr.route_skill(f"Land branch {sentinel}", _policy(url), candidates=_sample_catalog(count=5))
        assert ok_res["reason"] == "shadow_consensus"
        out, err = capsys.readouterr()
        assert out == "" and err == ""
        assert sentinel not in json.dumps(ok_res)

        def _boom(*_a: Any, **_k: Any):
            raise RuntimeError(f"internal boom with {sentinel}")

        monkeypatch.setattr(lsr, "build_stage0_shortlist", _boom)
        err_res = lsr.route_skill(f"Land branch {sentinel}", _policy(url), candidates=_sample_catalog(count=5))
        assert err_res["reason"] == "internal_error"
        assert err_res["applied"] == "native" and err_res["escalated"] is True
        out, err = capsys.readouterr()
        assert out == "" and err == ""
        assert sentinel not in json.dumps(err_res)


def test_m1_prose_candidate_id_rejected(tmp_path, monkeypatch):
    """M1: Caller-supplied prose candidate IDs fail closed without reaching gateway or JSONL."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(_idx: int, _payload: dict[str, Any], _headers: dict[str, str]):
        raise AssertionError("gateway must not be called for invalid candidate IDs")

    with mock_gateway(handler) as (url, captured):
        bad_id = "prose candidate id with spaces"
        res = lsr.route_skill(
            "Land branch",
            _policy(url),
            candidates={bad_id: "Some description"},
            project_root=tmp_path,
        )
    assert res["reason"] == "invalid_input"
    assert res["escalated"] is True and res["applied"] == "native"
    assert len(captured) == 0
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / ".clavain" / "decisions").glob("*.jsonl"))
    assert bad_id not in blob


def test_m2_overflow_and_recursion_json_fail_closed_with_telemetry(tmp_path, monkeypatch):
    """M2: 400-digit integer confidence and deeply nested JSON fail closed with telemetry (not internal_error)."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    huge_int_body = (
        '{"model":"d3-lite","answers":{"route":{"type":"choice","choice":"land","confidence":'
        + ("9" * 400)
        + "}}}"
    ).encode("utf-8")
    deep_nest_body = (b"[" * 15000) + (b"]" * 15000)

    for body, expect_reason in ((huge_int_body, "invalid_response"), (deep_nest_body, "invalid_json")):
        proj = tmp_path / expect_reason
        proj.mkdir()

        def handler(_idx: int, _payload: dict[str, Any], _headers: dict[str, str], b: bytes = body):
            return 200, b, {}

        with mock_gateway(handler) as (url, _captured):
            res = lsr.route_skill("Land branch", _policy(url), candidates=_sample_catalog(5), project_root=proj)
        assert res["reason"] == expect_reason
        assert res["escalated"] is True and res["applied"] == "native"
        rows = _read_project_records(proj)
        assert len(rows) == 1 and rows[0]["reason"] == expect_reason


def test_m7_localhost_pinned_to_127_0_0_1_without_dns(monkeypatch):
    """M7: http://localhost:<port> must connect via 127.0.0.1 without DNS lookup for localhost."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    orig_getaddrinfo = socket.getaddrinfo

    def _forbid_localhost_dns(host: Any, *args: Any, **kwargs: Any):
        if host == "localhost":
            raise AssertionError("localhost must be pinned to 127.0.0.1 without DNS resolution")
        return orig_getaddrinfo(host, *args, **kwargs)

    def handler(_call_idx: int, payload: dict[str, Any], _headers: dict[str, str]):
        cids = list(payload["questions"]["route"]["criteria"].keys())
        return 200, json.dumps(_make_systemone_ok(payload["model"], "land", 0.92, cids)).encode("utf-8"), {}

    with mock_gateway(handler) as (url, captured):
        localhost_url = url.replace("127.0.0.1", "localhost")
        monkeypatch.setattr(socket, "getaddrinfo", _forbid_localhost_dns)
        res = lsr.route_skill("Land branch", _policy(localhost_url), candidates=_sample_catalog(5))

    assert res["reason"] == "shadow_consensus"
    assert len(captured) == 3


def test_m8_token_file_hardening_rejects_bad_utf8_crlf_symlink_fifo(tmp_path, monkeypatch):
    """M8: Non-UTF-8, embedded CR/LF, symlink, and FIFO token files all fail closed as credential_unavailable."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    bad_utf8 = tmp_path / "bad-utf8.key"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")

    crlf_tok = tmp_path / "crlf.key"
    crlf_tok.write_text("tok1\r\nX-Injected: evil\n", encoding="utf-8")

    real_tok = tmp_path / "real.key"
    real_tok.write_text("valid-token-value\n", encoding="utf-8")
    symlink_tok = tmp_path / "link.key"
    symlink_tok.symlink_to(real_tok)

    fifo_tok = tmp_path / "pipe.key"
    os.mkfifo(fifo_tok)

    def handler(_idx: int, _payload: dict[str, Any], _headers: dict[str, str]):
        raise AssertionError("gateway must not be called when token_file is invalid")

    with mock_gateway(handler) as (url, captured):
        for bad_path in (bad_utf8, crlf_tok, symlink_tok, fifo_tok):
            t0 = time.monotonic()
            res = lsr.route_skill(
                "Land branch",
                _policy(url, token_file=str(bad_path)),
                candidates=_sample_catalog(5),
            )
            assert (time.monotonic() - t0) < 0.5, f"token_file {bad_path.name} stalled"
            assert res["reason"] == "credential_unavailable", bad_path.name
            assert res["escalated"] is True and res["applied"] == "native"
        assert len(captured) == 0


def test_m9_invalid_deadline_ms_and_cli_string_file_paths(tmp_path, monkeypatch, capsys):
    """M9 + CLI file_paths string guard: deadline_ms <= 0 / non-int fails closed; bare string file_paths scanned."""
    monkeypatch.delenv("CLAVAIN_SELECTOR", raising=False)
    monkeypatch.delenv("CLAVAIN_LOCAL_ROUTER_PAUSE", raising=False)

    def handler(_idx: int, _payload: dict[str, Any], _headers: dict[str, str]):
        raise AssertionError("gateway must not be called on invalid_config or skipped:secret")

    with mock_gateway(handler) as (url, captured):
        for bad_deadline in (0, -5, 1.5, True, "2000"):
            res = lsr.route_skill(
                "Land branch",
                _policy(url, deadline_ms=bad_deadline),
                candidates=_sample_catalog(5),
            )
            assert res["reason"] == "invalid_config", bad_deadline

        # Direct route_skill with bare string file_paths (not list) still triggers skipped:secret.
        str_res = lsr.route_skill(
            "Benign prompt",
            _policy(url),
            candidates=_sample_catalog(5),
            file_paths="/tmp/app/.env",  # type: ignore[arg-type]
        )
        assert str_res["reason"] == "skipped:secret"

        # CLI stdin with bare string file_paths also triggers skipped:secret.
        cfg_path = tmp_path / "routing.yaml"
        cfg_path.write_text(yaml.safe_dump({"local_skill_router": _policy(url)}), encoding="utf-8")
        cli_in = json.dumps({"prompt": "Benign prompt", "file_paths": "/tmp/app/.env", "candidates": _sample_catalog(4)}).encode("utf-8")
        monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(cli_in)})())
        rc = lsr.main(["--config", str(cfg_path)])
        assert rc == 0
        cli_out = json.loads(capsys.readouterr().out)
        assert cli_out["reason"] == "skipped:secret"
        assert len(captured) == 0

