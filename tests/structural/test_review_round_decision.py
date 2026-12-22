"""One-use round decisions with dummy keys and receipts only."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import shlex
import shutil
from urllib.parse import unquote

import pytest
from test_review_round_limit import ROOT, receipt, invoke

HEAD = "a" * 40

# Exercise the real key lookup against a temporary password-database home.
DUMMY_RUNNER = """
import pwd, runpy, sys
from pathlib import Path
from types import SimpleNamespace
key, script = Path(sys.argv[1]), sys.argv[2]
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=str(key.parents[3]))
sys.argv = [script, *sys.argv[3:]]
sys.path.insert(0, str(Path(script).parent))
runpy.run_path(script, run_name='__main__')
"""


def dummy_run(args, key):
    return subprocess.run([sys.executable, "-c", DUMMY_RUNNER, str(key), *args],
                          capture_output=True, text=True)


def dummy_python(tmp_path, key):
    directory = tmp_path / "bin"
    directory.mkdir(exist_ok=True)
    shim = directory / "python3"
    shim.write_text("#!/bin/sh\ncase \"$1\" in\n *review-round-limit.py) exec " +
        shlex.quote(sys.executable) + " -c " + shlex.quote(DUMMY_RUNNER) + " " +
        shlex.quote(str(key)) + " \"$@\";;\n *) exec " + shlex.quote(sys.executable) + " \"$@\";;\nesac\n")
    shim.chmod(0o755)


def private_fixture_dir(path):
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


@pytest.fixture
def decision(tmp_path):
    local = private_fixture_dir(tmp_path / ".local")
    state = private_fixture_dir(local / "state")
    authority = private_fixture_dir(state / "clavain-authority")
    key = authority / "review-round-decision.key"
    key.write_bytes(b"dummy-test-key-only")
    key.chmod(0o600)
    directory = private_fixture_dir(authority / "decisions")
    path = directory / "test-1.json"
    data = dict(schema_version=1, decision_id="dummy-decision", bead="test-1", head=HEAD,
                accepted_failures=3, authority="vizier", ruling="dummy stated limit",
                decided_at="2026-01-01T00:00:00+00:00")
    data["mac"] = hmac.new(key.read_bytes(), json.dumps(data, sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode(), hashlib.sha256).hexdigest()
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path, key


def gate(tmp_path, decision, head=HEAD, count=3, role=None, check_only=False):
    ledger = tmp_path / "runs.jsonl"
    if not ledger.exists():
        ledger.write_text("".join(json.dumps(receipt(attempt=str(i))) + "\n" for i in range(count)))
    args = [str(ROOT / "scripts/review-round-limit.py"), "test-1",
            str(ledger), str(tmp_path / "reviews")]
    if head is not None:
        args += ["--head", head]
    if role is not None:
        args += ["--role", role]
    if check_only:
        args += ["--check-only"]
    return dummy_run(args, decision[1])


def test_one_extra_round_then_consumed(tmp_path, decision):
    first = gate(tmp_path, decision)
    assert first.returncode == 0, first.stderr
    assert all(value in first.stderr for value in ("test-1", HEAD, "dummy-decision"))
    assert gate(tmp_path, decision).returncode == 25


def test_next_failure_expires_decision(tmp_path, decision):
    assert gate(tmp_path, decision).returncode == 0
    with (tmp_path / "runs.jsonl").open("a") as stream:
        stream.write(json.dumps(receipt(attempt="fourth")) + "\n")
    assert gate(tmp_path, decision).returncode == 25


@pytest.mark.parametrize("head", ["b" * 40, None, "short"])
def test_wrong_or_missing_head(tmp_path, decision, head):
    assert gate(tmp_path, decision, head=head).returncode == 25
    assert gate(tmp_path, decision).returncode == 0


def test_no_file(tmp_path, decision):
    decision[0].unlink()
    assert gate(tmp_path, decision).returncode == 25


@pytest.mark.parametrize("field,value", [("head", "b" * 40), ("accepted_failures", 4),
    ("mac", "0" * 64), ("bead", "other"), ("authority", "other"),
    ("ruling", "edited"), ("decided_at", "2026-02-01T00:00:00+00:00"),
    ("decision_id", "edited"), ("schema_version", 2)])
def test_tampered(tmp_path, decision, field, value):
    data = json.loads(decision[0].read_text())
    data[field] = value
    decision[0].write_text(json.dumps(data))
    assert gate(tmp_path, decision).returncode == 25


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666])
def test_bad_mode(tmp_path, decision, mode):
    decision[0].chmod(mode)
    assert gate(tmp_path, decision).returncode == 25


def test_symlink(tmp_path, decision):
    target = decision[0].with_suffix(".target")
    decision[0].rename(target)
    decision[0].symlink_to(target)
    assert gate(tmp_path, decision).returncode == 25


def test_malformed(tmp_path, decision):
    decision[0].write_text("dummy-invalid-json")
    result = gate(tmp_path, decision)
    assert result.returncode == 26
    assert "dummy-invalid-json" not in result.stderr


def test_count_mismatch(tmp_path, decision):
    assert gate(tmp_path, decision, count=4).returncode == 25


def test_concurrent_claim(tmp_path, decision):
    # Prepare history before starting competing readers.
    ledger = tmp_path / "runs.jsonl"
    ledger.write_text("".join(json.dumps(receipt(attempt=str(i))) + "\n" for i in range(3)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: gate(tmp_path, decision), range(2)))
    assert sorted(r.returncode for r in results) == [0, 25]


@pytest.mark.parametrize("ruling", ["dummy stated limit", "長/" * 200])
def test_writer(tmp_path, decision, ruling):
    decision[0].unlink()
    args = [str(ROOT / "scripts/review-round-decision.py"),
            "--reviews-dir", str(tmp_path / "reviews"), "--bead", "test-1", "--head", HEAD,
            "--accepted-failures", "3", "--ruling", ruling]
    result = dummy_run(args, decision[1])
    assert result.returncode == 0, result.stderr
    path, key = decision
    original = path.read_bytes()
    assert dummy_run(args, key).returncode == 26
    assert path.read_bytes() == original
    assert not (path.parent / "archive").exists()

    assert gate(tmp_path, decision).returncode == 0
    args[-1] = "next ruling"
    assert dummy_run(args, key).returncode == 0
    archived, = (path.parent / "archive").glob("test-1.*Z.json")
    assert archived.read_bytes() == original
    assert json.loads(path.read_bytes())["ruling"] == "next ruling"
    assert gate(tmp_path, decision).returncode == 0
    assert gate(tmp_path, decision).returncode == 25


@pytest.mark.parametrize("damage", ["decision", "marker", "archive"])
def test_writer_preserves_consumed_decision_on_invalid_input(tmp_path, decision, damage):
    path, key = decision
    assert gate(tmp_path, decision).returncode == 0
    if damage == "decision":
        data = json.loads(path.read_text())
        data["ruling"] = "altered"
        path.write_text(json.dumps(data))
    elif damage == "marker":
        marker, = path.parent.glob("*.consumed")
        marker.write_bytes(b"invalid")
    else:
        (path.parent / "archive").symlink_to(tmp_path, target_is_directory=True)
    before = path.read_bytes()
    args = [str(ROOT / "scripts/review-round-decision.py"), "--reviews-dir", str(tmp_path / "reviews"),
            "--bead", "test-1", "--head", HEAD, "--accepted-failures", "3", "--ruling", "next"]
    assert dummy_run(args, key).returncode == 26
    assert path.read_bytes() == before


def test_outer_preflight_does_not_spend_child_claim(tmp_path, decision):
    rows = [receipt(attempt=str(i)) for i in range(3)]
    ledger = tmp_path / "runs.jsonl"
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows))
    args = [str(ROOT / "scripts/review-round-limit.py"), "test-1", str(ledger),
            str(tmp_path / "reviews"), "--head", HEAD, "--check-only"]
    assert dummy_run(args, decision[1]).returncode == 0
    assert gate(tmp_path, decision).returncode == 0
    assert dummy_run(args, decision[1]).returncode == 25


def test_wrong_owner(tmp_path, decision, monkeypatch):
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import review_round_decision as module
    monkeypatch.setattr(module.os, "getuid", lambda: decision[0].stat().st_uid + 1)
    with pytest.raises(module.DecisionRefused, match="unsafe decision file"):
        module.secure_read(decision[0])


def test_dispatch_passes_head_to_preflight_and_child(tmp_path, decision, monkeypatch):
    dummy_python(tmp_path, decision[1])
    # Fake ic fails before launching a provider, so the outer preflight must
    # allow resolution while leaving the child claim available.
    rows = [receipt(attempt=str(i)) for i in range(3)]
    result = invoke(tmp_path, rows, round_head=HEAD)
    assert result.returncode != 25, result.stderr
    child = invoke(tmp_path, rows, round_head=HEAD, child=True)
    assert child.returncode == 1
    assert "accepting one extra review round" in child.stderr
    assert gate(tmp_path, decision).returncode == 25
    assert invoke(tmp_path, rows, round_head=HEAD).returncode == 25


def test_key_bad_mode(tmp_path, decision):
    decision[1].chmod(0o644)
    assert gate(tmp_path, decision).returncode == 25


def test_key_path_ignores_environment(tmp_path, decision, monkeypatch):
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    import review_round_decision as module
    from types import SimpleNamespace
    monkeypatch.setattr(module.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    monkeypatch.setenv("HOME", str(tmp_path / "dummy-home"))
    monkeypatch.setenv("CLAVAIN_REVIEW_ROUND_TEST_KEY_FILE", str(tmp_path / "dummy-forged"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "dummy-state"))
    seen = []
    monkeypatch.setattr(module, "secure_read", lambda path, **kwargs: seen.append(path) or b"dummy")
    assert module.key_bytes() == b"dummy"
    assert seen[0] != tmp_path / "dummy-forged"
    assert seen[0] != tmp_path / "dummy-state/clavain/review-round-decision.key"
    assert seen == [decision[1]]


def test_uppercase_decision_and_head_refused(tmp_path, decision):
    data = json.loads(decision[0].read_text())
    data["head"] = HEAD.upper()
    data["mac"] = hmac.new(b"dummy-test-key-only", json.dumps(
        {k: v for k, v in data.items() if k != "mac"}, sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode(), hashlib.sha256).hexdigest()
    decision[0].write_text(json.dumps(data))
    assert gate(tmp_path, decision, head=HEAD.upper()).returncode == 25


def test_writer_publishes_only_complete_json(tmp_path, decision, monkeypatch):
    import importlib.util
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("decision_writer", ROOT / "scripts/review-round-decision.py")
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    import pwd
    from types import SimpleNamespace
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    destination = decision[0]
    destination.unlink()
    destination.parent.rmdir()
    monkeypatch.setattr(sys, "argv", ["writer", "--reviews-dir", str(tmp_path / "fresh-reviews"),
        "--bead", "test-1", "--head", HEAD, "--accepted-failures", "3", "--ruling", "dummy"])
    def crash(*args, **kwargs):
        assert not destination.exists()
        raise OSError("dummy interrupted serialization")
    monkeypatch.setattr(writer.json, "dump", crash)
    with pytest.raises(OSError):
        writer.main()
    assert not destination.exists()
    assert destination.parent.stat().st_mode & 0o777 == 0o700


def test_consumed_notice_requires_new_decision(tmp_path, decision):
    assert gate(tmp_path, decision).returncode == 0
    result = gate(tmp_path, decision)
    assert result.returncode == 25
    assert "new decision" in result.stderr


@pytest.mark.parametrize("role", ["cross-lab-review", "plan-review", "validation"])
@pytest.mark.parametrize("round_head", [False, True])
def test_outer_dispatch_forwards_head_to_actual_child(tmp_path, decision, role, round_head):
    import shutil
    # Copy scripts only; the receipt derivation stub avoids any repository or
    # remote lookup. Fake routing cannot reach a provider: the child fails its
    # immutable-policy contract after the real gate consumes the decision.
    scripts = tmp_path / "scripts"
    shutil.copytree(ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "config", tmp_path / "config")
    with (scripts / "lib-review-receipt.sh").open("a") as stream:
        # A round-only head must never activate PR receipt preparation.
        stream.write("\n_review_receipt_prepare() { return " +
                     ("88" if round_head else "0") + "; }\n")
    dummy_python(tmp_path, decision[1])
    # A real reviewer from another lab, in a decision that names the producer but
    # no policy, so only the launch check's policy test stops it. The fake CLI
    # keeps a regression from starting a real reviewer.
    route = dict(profile_ref="dummy", producer_model="gpt-6.2-sol",
                 profile=dict(backend="claude", model="claude-opus-5-5"))
    (tmp_path / "bin/claude").write_text("#!/bin/sh\nexit 98\n")
    (tmp_path / "bin/claude").chmod(0o755)
    ic = tmp_path / "bin/ic"
    ic.write_text(
        '#!/bin/sh\n'
        'case " $* " in\n'
        '  *" route capabilities "*) printf \'%s\\n\' \'{"capabilities":["dispatch_models", "producer_lab_exclusion","model_aliases","forbidden_model_enforcement","role_effort_minimums"],"schema_version":1}\'; exit 0 ;;\n'
        'esac\n'
        "printf '%s\\n' " + shlex.quote(json.dumps(route)) + "\n"
    )
    ic.chmod(0o755)
    ledger = tmp_path / "runs.jsonl"
    ledger.write_text("".join(json.dumps(receipt(attempt=str(i))) + "\n" for i in range(3)))
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAVAIN_")}
    env.update(PATH=str(tmp_path / "bin") + os.pathsep + env["PATH"],
        CLAVAIN_DISPATCH_RECEIPT_FILE=str(ledger),
        CLAVAIN_REVIEW_RECEIPT_DIR=str(tmp_path / "reviews"), CLAVAIN_ROUTING_PRECHECK="0")
    result = subprocess.run(["bash", str(scripts / "dispatch.sh"), "--role", role,
        "--bead", "test-1", "--producer-identity", "gpt-6.2-sol",
        "--round-head" if round_head else "--head" if role == "cross-lab-review" else "--review-head", HEAD,
        "-o", str(tmp_path / "review.md"),
        "--prompt", "dummy"], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1, result.stderr
    assert f"head {HEAD} decision dummy-decision" in result.stderr
    assert "the routing policy changed after this decision" in result.stderr
    assert gate(tmp_path, decision).returncode == 25


def test_writer_rejects_uppercase_head(tmp_path, decision):
    decision[0].unlink()
    args = [str(ROOT / "scripts/review-round-decision.py"), "--reviews-dir", str(tmp_path / "reviews"),
            "--bead", "test-1", "--head", HEAD.upper(), "--accepted-failures", "3", "--ruling", "dummy"]
    assert dummy_run(args, decision[1]).returncode == 26
    assert not decision[0].exists()


def test_concurrent_writers_publish_one_complete_decision(tmp_path, decision):
    decision[0].unlink()
    args = [str(ROOT / "scripts/review-round-decision.py"), "--reviews-dir", str(tmp_path / "reviews"),
            "--bead", "test-1", "--head", HEAD, "--accepted-failures", "3", "--ruling", "dummy"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: dummy_run(args, decision[1]), range(2)))
    assert sorted(r.returncode for r in results) == [0, 26]
    assert decision[0].stat().st_mode & 0o777 == 0o600
    assert gate(tmp_path, decision).returncode == 0


@pytest.mark.parametrize("role", ["plan-review", "validation"])
def test_head_only_decision_consumed_once(tmp_path, decision, role):
    dummy_python(tmp_path, decision[1])
    rows = [receipt(attempt=str(i)) for i in range(3)]
    outer = invoke(tmp_path, rows, role=role, review_head=HEAD)
    assert outer.returncode == 1, outer.stderr
    assert "could not resolve dispatch role" in outer.stderr
    child = invoke(tmp_path, rows, role=role, review_head=HEAD, child=True)
    assert child.returncode == 1, child.stderr
    assert "accepting one extra review round" in child.stderr
    assert "the routing policy changed after this decision" in child.stderr
    second = invoke(tmp_path, rows, role=role, review_head=HEAD, child=True)
    assert second.returncode == 25, second.stderr
    assert "consumed" in second.stderr


@pytest.mark.parametrize("role", ["plan-review", "validation"])
def test_head_only_without_decision_refuses(tmp_path, role):
    dummy_python(tmp_path, tmp_path / ".local/state/clavain-authority/review-round-decision.key")
    rows = [receipt(attempt=str(i)) for i in range(3)]
    result = invoke(tmp_path, rows, role=role, review_head=HEAD)
    assert result.returncode == 25, result.stderr


@pytest.mark.parametrize("head", ["", "short", "a" * 39, "a" * 41, "A" * 40, "g" * 40])
@pytest.mark.parametrize("role", ["plan-review", "validation"])
def test_head_only_bad_hex_refuses(tmp_path, role, head):
    result = invoke(tmp_path, [], role=role, review_head=head)
    assert result.returncode == 1, result.stderr
    assert "--review-head" in result.stderr


@pytest.mark.parametrize("role", ["cross-lab-review", "planning"])
def test_head_only_wrong_role_refuses(tmp_path, role):
    result = invoke(tmp_path, [], role=role, review_head=HEAD)
    assert result.returncode == 1, result.stderr
    assert "--review-head applies to --role plan-review or validation only" in result.stderr


@pytest.mark.parametrize("role", ["plan-review", "validation"])
def test_head_only_cannot_mix_receipt_head(tmp_path, decision, role):
    dummy_python(tmp_path, decision[1])
    result = invoke(tmp_path, [receipt(attempt=str(i)) for i in range(3)],
                    role=role, head=HEAD, review_head=HEAD, child=True)
    assert result.returncode == 1, result.stderr
    assert "--review-head cannot be combined" in result.stderr
    assert gate(tmp_path, decision).returncode == 0


@pytest.mark.parametrize("role", ["plan-review", "validation"])
@pytest.mark.parametrize("child", [False, True])
def test_receipt_head_wrong_role_keeps_decision(tmp_path, decision, role, child):
    # Only child=True cases fail on the old code; outer calls never consume.
    dummy_python(tmp_path, decision[1])
    result = invoke(tmp_path, [receipt(attempt=str(i)) for i in range(3)],
                    role=role, head=HEAD, child=child)
    assert result.returncode == 1, result.stderr
    assert "apply to --role cross-lab-review only" in result.stderr
    assert "accepting one extra review round" not in result.stderr
    assert gate(tmp_path, decision).returncode == 0



@pytest.mark.parametrize("role", ["cross-lab-review", "plan-review", "validation"])
def test_round_head_consumes_once_then_refuses(tmp_path, decision, role):
    dummy_python(tmp_path, decision[1])
    rows = [receipt(attempt=str(i)) for i in range(3)]
    first = invoke(tmp_path, rows, role=role, round_head=HEAD, child=True)
    assert first.returncode == 1, first.stderr
    assert "accepting one extra review round" in first.stderr
    assert "the routing policy changed after this decision" in first.stderr
    second = invoke(tmp_path, rows, role=role, round_head=HEAD, child=True)
    assert second.returncode == 25, second.stderr
    assert "consumed" in second.stderr


@pytest.mark.parametrize("role", ["cross-lab-review", "plan-review", "validation"])
@pytest.mark.parametrize("head", ["", "short", "a" * 39, "a" * 41, "A" * 40, "g" * 40])
def test_round_head_rejects_malformed_head(tmp_path, role, head):
    result = invoke(tmp_path, [], role=role, round_head=head)
    assert result.returncode == 1, result.stderr
    assert "--round-head" in result.stderr
    assert "requires a value" in result.stderr or "lowercase 40-hex" in result.stderr


@pytest.mark.parametrize("role", ["cross-lab-review", "plan-review", "validation"])
@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("head", [None, "b" * 40])
def test_round_head_mismatch_or_absence_keeps_decision(tmp_path, decision, role, child, head):
    dummy_python(tmp_path, decision[1])
    result = invoke(tmp_path, [receipt(attempt=str(i)) for i in range(3)],
                    role=role, round_head=head, child=child)
    assert result.returncode == 25, result.stderr
    assert ("no exact review head" if head is None else
            "decision bead or head mismatch") in result.stderr
    assert gate(tmp_path, decision).returncode == 0


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("flag", ["head", "review_head"])
def test_conflicting_round_head_flags_keep_decision(tmp_path, decision, child, flag):
    dummy_python(tmp_path, decision[1])
    role = "cross-lab-review" if flag == "head" else "plan-review"
    result = invoke(tmp_path, [receipt(attempt=str(i)) for i in range(3)],
                    role=role, round_head=HEAD, child=child, **{flag: "b" * 40})
    assert result.returncode == 1, result.stderr
    assert "--round-head" in result.stderr and "must match" in result.stderr
    assert gate(tmp_path, decision).returncode == 0


def test_matching_round_and_receipt_heads_without_other_receipt_flags_do_not_spend_decision(tmp_path, decision):
    dummy_python(tmp_path, decision[1])
    result = invoke(tmp_path, [receipt(attempt=str(i)) for i in range(3)],
                    head=HEAD, round_head=HEAD, child=True)
    assert "review receipt needs all" in result.stderr
    assert gate(tmp_path, decision).returncode == 0


@pytest.mark.parametrize("role", ["plan-review", "validation"])
def test_matching_round_and_review_heads_keep_compatibility(tmp_path, decision, role):
    dummy_python(tmp_path, decision[1])
    result = invoke(tmp_path, [receipt(attempt=str(i)) for i in range(3)],
                    role=role, review_head=HEAD, round_head=HEAD, child=True)
    assert "accepting one extra review round" in result.stderr
    assert gate(tmp_path, decision).returncode == 25


def test_round_head_rejects_non_review_role(tmp_path):
    result = invoke(tmp_path, [], role="planning", round_head=HEAD)
    assert result.returncode == 1, result.stderr
    assert "--round-head applies to" in result.stderr


def bind_decision_role(decision, role):
    data = json.loads(decision[0].read_text())
    data["role"] = role
    data["mac"] = hmac.new(decision[1].read_bytes(), json.dumps(
        {k: v for k, v in data.items() if k != "mac"}, sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode(), hashlib.sha256).hexdigest()
    decision[0].write_text(json.dumps(data))


@pytest.mark.parametrize("role", ["plan-review", "validation", "cross-lab-review"])
def test_role_bound_decision_wrong_role_preserves_right_role_claim(tmp_path, decision, role):
    bind_decision_role(decision, role)
    for other in (None, "plan-review", "validation", "cross-lab-review"):
        if other == role:
            continue
        for check_only in (False, True):
            result = gate(tmp_path, decision, role=other, check_only=check_only)
            assert result.returncode == 25, result.stderr
            assert "role mismatch" in result.stderr
    assert gate(tmp_path, decision, role=role, check_only=True).returncode == 0
    assert gate(tmp_path, decision, role=role).returncode == 0
    assert gate(tmp_path, decision, role=role).returncode == 25


@pytest.mark.parametrize("role", [None, "", "planning", 3, []])
def test_invalid_bound_role_refuses_without_consuming(tmp_path, decision, role):
    bind_decision_role(decision, role)
    assert gate(tmp_path, decision, role="plan-review").returncode == 25
    bind_decision_role(decision, "plan-review")
    assert gate(tmp_path, decision, role="plan-review").returncode == 0


@pytest.mark.parametrize("role", ["plan-review", "validation", "cross-lab-review"])
def test_writer_optional_role(tmp_path, decision, role):
    decision[0].unlink()
    args = [str(ROOT / "scripts/review-round-decision.py"),
            "--reviews-dir", str(tmp_path / "reviews"), "--bead", "test-1", "--head", HEAD,
            "--accepted-failures", "3", "--ruling", "dummy stated limit", "--role", role]
    result = dummy_run(args, decision[1])
    assert result.returncode == 0, result.stderr
    assert json.loads(decision[0].read_text())["role"] == role
    assert gate(tmp_path, decision, role=role).returncode == 0


def test_bound_role_tamper_fails_mac(tmp_path, decision):
    bind_decision_role(decision, "plan-review")
    data = json.loads(decision[0].read_text())
    data["role"] = "validation"
    decision[0].write_text(json.dumps(data))
    result = gate(tmp_path, decision, role="validation")
    assert result.returncode == 25, result.stderr
    assert "MAC mismatch" in result.stderr


def test_dispatch_plumbs_role_before_claim(tmp_path, decision):
    bind_decision_role(decision, "plan-review")
    dummy_python(tmp_path, decision[1])
    rows = [receipt(attempt=str(i)) for i in range(3)]
    for child in (False, True):
        wrong = invoke(tmp_path, rows, role="validation", review_head=HEAD, child=child)
        assert wrong.returncode == 25, wrong.stderr
        assert "role mismatch" in wrong.stderr
    right = invoke(tmp_path, rows, role="plan-review", review_head=HEAD, child=True)
    assert "accepting one extra review round" in right.stderr
    assert gate(tmp_path, decision, role="plan-review").returncode == 25


def test_unbound_plan_review_claim_blocks_cross_lab_review(tmp_path, decision):
    dummy_python(tmp_path, decision[1])
    rows = [receipt(attempt=str(i)) for i in range(3)]
    first = invoke(tmp_path, rows, role="plan-review", review_head=HEAD, child=True)
    assert "accepting one extra review round" in first.stderr
    later = invoke(tmp_path, rows, role="cross-lab-review", round_head=HEAD, child=True)
    assert later.returncode == 25, later.stderr
    assert "consumed" in later.stderr


def legacy_paths(tmp_path):
    return (tmp_path / "reviews/round-limits/decisions/test-1.json",
            tmp_path / ".local/state/clavain/review-round-decision.key")


def seed_legacy(tmp_path, decision):
    old_path, old_key = legacy_paths(tmp_path)
    private_fixture_dir(tmp_path / "reviews")
    private_fixture_dir(old_path.parent.parent)
    for source, target in zip(decision, (old_path, old_key)):
        private_fixture_dir(target.parent)
        shutil.copy2(source, target)
    return old_path, old_key


@pytest.mark.parametrize("legacy_present", [True, False])
@pytest.mark.parametrize("missing", ["decision", "key", "both"])
def test_legacy_material_cannot_admit_round(tmp_path, decision, missing, legacy_present):
    if legacy_present:
        seed_legacy(tmp_path, decision)
    if missing in ("decision", "both"):
        decision[0].unlink()
    if missing in ("key", "both"):
        decision[1].unlink()
    result = gate(tmp_path, decision)
    assert result.returncode == 25, result.stderr
    if missing == "key":
        expected = ("missing authority key in the authority folder. The gate never reads the old location. "
                    "If the key is there, move it to the authority folder.")
    else:
        expected = ("no recorded decision in the authority folder. The gate never reads the old location. "
                    "If the decision is there, move it into the authority folder's decisions subfolder.")
    assert expected in result.stderr
    assert "dummy-test-key-only" not in result.stderr
    assert "dummy stated limit" not in result.stderr


def test_legacy_marker_cannot_block_or_restore_claim(tmp_path, decision):
    old_path, _ = seed_legacy(tmp_path, decision)
    name = hashlib.sha256(b"dummy-decision").hexdigest() + ".consumed"
    (old_path.parent / name).touch()
    assert gate(tmp_path, decision).returncode == 0
    (old_path.parent / name).unlink()
    assert gate(tmp_path, decision).returncode == 25
    assert (decision[0].parent / name).exists()


def test_receipt_overrides_cannot_redirect_writer(tmp_path, decision, monkeypatch):
    decision[0].unlink()
    other = tmp_path / "other"
    for var in ("HOME", "XDG_STATE_HOME", "CLAVAIN_REVIEW_RECEIPT_DIR"):
        monkeypatch.setenv(var, str(other))
    args = [str(ROOT / "scripts/review-round-decision.py"), "--reviews-dir", str(other),
            "--bead", "test-1", "--head", HEAD, "--accepted-failures", "3", "--ruling", "dummy"]
    result = dummy_run(args, decision[1])
    assert result.returncode == 0, result.stderr
    assert decision[0].is_file()
    assert not other.exists()
    assert gate(tmp_path, decision).returncode == 0


@pytest.mark.parametrize("damage", ["symlink", "ancestor-link", "group-write", "world-write", "owner"])
def test_unsafe_authority_refuses_claim_and_writer(tmp_path, decision, damage, monkeypatch):
    from types import SimpleNamespace
    import review_round_decision as module
    seed_legacy(tmp_path, decision)
    folder = decision[1].parent
    if damage in ("symlink", "ancestor-link"):
        link = folder if damage == "symlink" else folder.parent
        target = link.rename(link.with_name("relocated"))
        link.symlink_to(target, target_is_directory=True)
    elif damage == "owner":
        original = Path.lstat
        def lstat(path):
            info = original(path)
            if path == folder:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=info.st_uid + 1)
            return info
        monkeypatch.setattr(Path, "lstat", lstat)
    else:
        folder.chmod(0o720 if damage == "group-write" else 0o702)
    monkeypatch.setattr(module.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    with pytest.raises(module.DecisionRefused, match="unsafe"):
        module.key_bytes()
    ledger = tmp_path / "runs.jsonl"
    ledger.write_text("".join(json.dumps(receipt(attempt=str(i))) + "\n" for i in range(3)))
    for script, args, code in (
        ("review-round-limit.py", ["test-1", str(ledger), str(tmp_path / "reviews"), "--head", HEAD], 25),
        ("review-round-decision.py", ["--reviews-dir", str(tmp_path / "reviews"), "--bead", "fresh",
         "--head", HEAD, "--accepted-failures", "3", "--ruling", "dummy"], 26),
    ):
        entry = str(ROOT / "scripts" / script)
        monkeypatch.setattr(sys, "argv", [entry, *args])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(entry, run_name="__main__")
        assert result.value.code == code
    assert not (decision[0].parent / "fresh.json").exists()
    assert not list(decision[0].parent.glob("*.consumed"))


def test_missing_authority_only_affects_extra_round(tmp_path, decision):
    seed_legacy(tmp_path, decision)
    shutil.rmtree(decision[1].parent)
    assert gate(tmp_path, decision, count=2).returncode == 0
    assert not decision[1].parent.exists()
    with (tmp_path / "runs.jsonl").open("a") as stream:
        stream.write(json.dumps(receipt(attempt="third")) + "\n")
    assert gate(tmp_path, decision).returncode == 25
    assert (tmp_path / "reviews/round-limits/test-1.md").is_file()
    assert not decision[1].parent.exists()


@pytest.fixture
def old_install(tmp_path, decision):
    path, key = seed_legacy(tmp_path, decision)
    shutil.rmtree(decision[1].parent)
    (path.parent / ".writer.lock").touch(mode=0o600)
    (path.parent / (hashlib.sha256(b"dummy-decision").hexdigest() + ".consumed")).touch(mode=0o600)
    archive = private_fixture_dir(path.parent / "archive")
    shutil.copy2(path, archive / "test-1.dummy.20261001T000000000000Z.json")
    return path, key


def move(tmp_path, decision, *options):
    return dummy_run([str(ROOT / "scripts/move-review-round-authority.py"), "--reviews-dir",
                      str(tmp_path / "reviews"), *options], decision[1])


def test_operator_dry_run_keeps_archived_ruling_private(tmp_path, decision, old_install):
    # Older writers embedded the URL-quoted ruling in the archive basename.
    archived, = (old_install[0].parent / "archive").iterdir()
    archived.rename(archived.with_name("test-1.dummy%20stated%20limit.20261001T000000000000Z.json"))
    dry = move(tmp_path, decision, "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "dummy stated limit" not in unquote(dry.stdout + dry.stderr)


@pytest.mark.parametrize("options", [("--dry-run",), ()])
def test_operator_counts_bad_archive_entries_privately(tmp_path, decision, old_install, options):
    archive = old_install[0].parent / "archive"
    for label in ("first", "second"):
        entry = archive / f"{label}.private%20ruling.json"
        entry.write_bytes(b"invalid private contents")
        entry.chmod(0o600)
    result = move(tmp_path, decision, *options)
    assert result.returncode == 26, result.stderr
    output = result.stdout + result.stderr
    assert all(entry.name not in output for entry in archive.iterdir())
    assert "private ruling" not in unquote(output) and "invalid private contents" not in output
    assert "invalid decision data: 2" in result.stderr
    assert all(path.exists() for path in old_install)
    assert not decision[1].parent.exists()


def test_operator_counts_both_destination_collisions(tmp_path, decision, old_install):
    private_fixture_dir(decision[1].parent)
    private_fixture_dir(decision[0].parent)
    decision[1].touch()
    result = move(tmp_path, decision)
    assert result.returncode == 26, result.stderr
    assert "destination already exists: 2" in result.stderr
    assert all(path.exists() for path in old_install)


def test_operator_move_preserves_tree_and_consumption(tmp_path, decision, old_install):
    path, key = old_install
    before = {p.relative_to(path.parent): p.stat().st_ino for p in path.parent.rglob("*")}
    key_ino = key.stat().st_ino
    dry = move(tmp_path, decision, "--dry-run")
    assert dry.returncode == 0, dry.stderr
    report = [f"{ascii(str(src))} -> {ascii(str(dst))}" for src, dst in
              ((path.parent, decision[0].parent), (key, decision[1]))]
    report.append("Decision files: 1, consumed markers: 1, archived files: 1, other entries: 2.")
    assert dry.stdout.splitlines() == report
    assert not dry.stderr
    assert "dummy-test-key-only" not in dry.stdout and "dummy stated limit" not in dry.stdout
    assert path.exists() and key.exists() and not decision[1].parent.exists()
    result = move(tmp_path, decision)
    assert result.returncode == 0, result.stderr
    assert "verified" in result.stdout.lower()
    assert result.stdout.splitlines() == [*report, "Verified signed decisions and 1 consumed markers."]
    assert not result.stderr
    assert not path.parent.exists() and not key.exists()
    assert decision[1].stat().st_ino == key_ino
    assert before == {p.relative_to(decision[0].parent): p.stat().st_ino
                      for p in decision[0].parent.rglob("*")}
    result = gate(tmp_path, decision)
    assert result.returncode == 25 and "consumed" in result.stderr
    again = move(tmp_path, decision)
    assert again.returncode == 0 and "nothing to do" in again.stdout.lower()


def test_operator_refuses_group_writable_state_parent(tmp_path, decision, old_install):
    path, key = old_install
    decision[1].parent.parent.chmod(0o775)
    tree_inode = path.parent.stat().st_ino
    originals = {source: (source.stat().st_ino, source.read_bytes()) for source in old_install}

    result = move(tmp_path, decision)

    assert result.returncode == 26, result.stderr
    assert not result.stdout
    assert result.stderr.splitlines() == [
        "Move refused: unsafe authority directory: 1. Current locations:",
        ascii(str(path.parent)),
        ascii(str(key)),
    ]
    assert path.parent.stat().st_ino == tree_inode
    assert {source: (source.stat().st_ino, source.read_bytes()) for source in old_install} == originals
    # The mover creates the destination folder before its first rename.
    assert not decision[1].parent.exists()


@pytest.mark.parametrize("damage", ["key-collision", "tree-collision", "archive-link", "key-link",
                                    "parent-link", "writable-lock", "archive-mac", "archive-mac-uppercase", "key-mode",
                                    "marker-directory", "decision-directory", "lock-directory",
                                    "archive-file", "key-hardlink"])
def test_operator_refuses_before_moving_anything(tmp_path, decision, old_install, damage):
    path, key = old_install
    if damage.endswith("collision"):
        private_fixture_dir(decision[1].parent)
        if damage == "key-collision":
            decision[1].write_bytes(b"untouched")
        else:
            private_fixture_dir(decision[0].parent)
    elif damage == "archive-link":
        (path.parent / "archive/link").symlink_to(path)
    elif damage == "key-link":
        key.symlink_to(key.rename(key.with_suffix(".other")))
    elif damage == "parent-link":
        parent = path.parent.parent
        parent.symlink_to(parent.rename(parent.with_name("other")))
    elif damage == "writable-lock":
        (path.parent / ".writer.lock").chmod(0o620)
    elif damage in ("archive-mac", "archive-mac-uppercase"):
        archived, = (path.parent / "archive").glob("*.json")
        if damage == "archive-mac-uppercase":
            archived = archived.rename(archived.with_suffix(".JSON"))
        archived.write_bytes(archived.read_bytes().replace(b"dummy stated limit", b"edited ruling"))
    elif damage in ("marker-directory", "decision-directory", "lock-directory"):
        wrong = path
        if damage == "marker-directory":
            wrong, = path.parent.glob("*.consumed")
        elif damage == "lock-directory":
            wrong = path.parent / ".writer.lock"
        wrong.unlink()
        private_fixture_dir(wrong)
    elif damage == "archive-file":
        archive = path.parent / "archive"
        archived, = archive.iterdir()
        archived.unlink()
        archive.rmdir()
        archive.touch(mode=0o600)
    elif damage == "key-hardlink":
        os.link(key, tmp_path / "alias")
    else:
        key.chmod(0o644)
    result = move(tmp_path, decision)
    assert result.returncode == 26, result.stderr
    assert path.exists() and key.exists()
    assert not decision[0].exists()
    if not damage.endswith("collision"):
        assert not decision[1].parent.exists()
    if damage == "key-collision":
        assert decision[1].read_bytes() == b"untouched"
    if damage == "tree-collision":
        assert list(decision[0].parent.iterdir()) == []


def test_operator_reports_loop_in_reviews_path(tmp_path, decision, old_install):
    loop = tmp_path / "loop"
    loop.symlink_to(loop, target_is_directory=True)
    result = dummy_run([str(ROOT / "scripts/move-review-round-authority.py"),
                        "--reviews-dir", str(loop / "reviews")], decision[1])
    assert result.returncode == 26, result.stderr
    assert str(old_install[1]) in result.stderr
    assert all(path.exists() for path in old_install)
    assert not decision[1].parent.exists()


@pytest.mark.parametrize("fault", ["second-rename", "late-key-collision", "post-move-mac", "post-move-marker"])
def test_operator_reports_partial_move_and_checks_destination(tmp_path, decision, old_install,
                                                             monkeypatch, capsys, fault):
    import importlib.util
    import pwd
    from types import SimpleNamespace
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    spec = importlib.util.spec_from_file_location("mover", ROOT / "scripts/move-review-round-authority.py")
    mover = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mover)
    rename = mover.rename_exclusive
    def inject(source, target):
        if target == decision[1] and fault == "second-rename":
            raise OSError("dummy interrupted move")
        if target == decision[1] and fault == "late-key-collision":
            target.write_bytes(b"untouched")
        rename(source, target)
        if target == decision[1] and fault == "post-move-mac":
            archived, = decision[0].parent.glob("archive/*.json")
            archived.write_bytes(archived.read_bytes().replace(b"dummy stated limit", b"edited ruling"))
        if target == decision[1] and fault == "post-move-marker":
            marker, = decision[0].parent.glob("*.consumed")
            marker.unlink()
    monkeypatch.setattr(mover, "rename_exclusive", inject)
    monkeypatch.setattr(sys, "argv", ["move", "--reviews-dir", str(tmp_path / "reviews")])
    assert mover.main() == 26
    _, err = capsys.readouterr()
    if fault == "post-move-marker":
        assert "authority inventory changed: 1" in err
    assert str(decision[0].parent) in err and decision[0].exists()
    expected_key = old_install[1] if fault in ("second-rename", "late-key-collision") else decision[1]
    assert str(expected_key) in err and expected_key.exists()
    assert not old_install[0].parent.exists()
    if fault == "second-rename":
        assert not decision[1].exists()
        assert move(tmp_path, decision).returncode == 0
    if fault == "late-key-collision":
        assert str(decision[1]) in err and decision[1].read_bytes() == b"untouched"
