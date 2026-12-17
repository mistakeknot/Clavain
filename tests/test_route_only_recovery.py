#!/usr/bin/env python3
"""End-to-end cryptographic, PTY CLI, and Panel-2 mutation-killing suite for route-only-recovery.py (D2b v2)."""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import pty
import select
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "route-only-recovery.py"
SPEC = importlib.util.spec_from_file_location("route_only_recovery", SCRIPT_PATH)
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
sys.modules["route_only_recovery"] = MOD
SPEC.loader.exec_module(MOD)


def _clean_git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _clean_cli_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LC_ALL": "C",
    }
    if extra:
        env.update(extra)
    return env


def _init_temp_git_repo(repo_dir: Path, content: str = "v1\n") -> str:
    env = _clean_git_env()
    repo_dir.mkdir(mode=0o700, exist_ok=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "init", "-q"], env=env, check=True)
    top = subprocess.run(
        ["/usr/bin/git", "-C", str(repo_dir), "rev-parse", "--show-toplevel"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert Path(top).resolve() == repo_dir.resolve(), f"git toplevel escaped temp root: {top}"
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "config", "user.email", "test@example.invalid"], env=env, check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "config", "user.name", "Test User"], env=env, check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "config", "commit.gpgsign", "false"], env=env, check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "config", "core.hooksPath", "/dev/null"], env=env, check=True)
    (repo_dir / "fix.txt").write_text(content, encoding="utf-8")
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "add", "fix.txt"], env=env, check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "commit", "-q", "--no-verify", "-m", "init"], env=env, check=True)
    return subprocess.run(
        ["/usr/bin/git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit_new_file(repo_dir: Path, name: str, text: str) -> str:
    env = _clean_git_env()
    (repo_dir / name).write_text(text, encoding="utf-8")
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "add", name], env=env, check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo_dir), "commit", "-q", "--no-verify", "-m", f"update {name}"], env=env, check=True)
    return subprocess.run(
        ["/usr/bin/git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class RouteOnlyRecoveryV2Test(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        os.chmod(self.root, 0o700)

        self.repo = self.root / "repo"
        self.repo_id = "example-org/example-repo"
        self.head = _init_temp_git_repo(self.repo)

        self.keys_dir = self.root / "keys"
        self.keys_dir.mkdir(mode=0o700)
        self.op_key = self._gen_ed25519("operator")
        self.ev_key = self._gen_ed25519("evidence")
        self.rogue_key = self._gen_ed25519("rogue")

        self.op_signers = self.keys_dir / "op.allowed_signers"
        self.op_signers.write_text(
            f"{MOD.OPERATOR_PRINCIPAL} {self.op_key.with_suffix('.pub').read_text().strip()}\n",
            encoding="utf-8",
        )
        os.chmod(self.op_signers, 0o600)

        self.ev_signers = self.keys_dir / "ev.allowed_signers"
        self.ev_signers.write_text(
            f"{MOD.EVIDENCE_PRINCIPAL} {self.ev_key.with_suffix('.pub').read_text().strip()}\n",
            encoding="utf-8",
        )
        os.chmod(self.ev_signers, 0o600)

        # Provision rehearsal policy dir via real CLI `init --mode rehearsal`
        self.policy_dir = self.root / "policy-rehearsal"
        self.ledger_id = "ledger-test-20261217-01"
        init_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "init",
                "--policy-dir",
                str(self.policy_dir),
                "--operator-signers",
                str(self.op_signers),
                "--evidence-signers",
                str(self.ev_signers),
                "--ledger-id",
                self.ledger_id,
                "--mode",
                "rehearsal",
            ],
            env=_clean_cli_env(),
            capture_output=True,
            text=True,
            check=True,
        )
        init_out = json.loads(init_proc.stdout)
        self.assertEqual(init_out["status"], "INITIALIZED")
        self.assertEqual(init_out["ledger_mode"], "rehearsal")
        self.assertEqual(init_out["ledger_id"], self.ledger_id)

        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _gen_ed25519(self, name: str) -> Path:
        key_path = self.keys_dir / f"{name}_ed25519"
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key_path)],
            check=True,
        )
        os.chmod(key_path, 0o600)
        return key_path

    def _sign_file(self, data_path: Path, key_path: Path, namespace: str) -> Path:
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-Y", "sign", "-f", str(key_path), "-n", namespace, str(data_path)],
            check=True,
        )
        sig_path = Path(str(data_path) + ".sig")
        os.chmod(sig_path, 0o600)
        return sig_path

    def _make_signed_evidence(self, name: str = "ev.json", sign_key: Path | None = None, **overrides) -> tuple[Path, Path, str]:
        payload = {
            "schema_version": 2,
            "repo_id": self.repo_id,
            "commit_sha": self.head,
            "author_lab": "anthropic",
            "reviewer_lab": "openai",
            "verdict": "PASS",
            "open_blocking_findings": 0,
            "unresolved_prior_fails": 0,
            "fresh_guest_checks_passed": True,
            "fresh_guest_commit_sha": self.head,
            "issued_at": (self.now - dt.timedelta(minutes=5)).isoformat(),
        }
        payload.update(overrides)
        p = self.root / name
        raw = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
        p.write_bytes(raw)
        os.chmod(p, 0o600)
        sig = self._sign_file(p, sign_key or self.ev_key, MOD.EVIDENCE_SIG_NAMESPACE)
        return p, sig, hashlib.sha256(raw).hexdigest()

    def _make_signed_approval(
        self,
        evidence_sha: str,
        name: str = "ap.json",
        sign_key: Path | None = None,
        raw_override: bytes | None = None,
        **overrides,
    ) -> tuple[Path, Path]:
        payload = {
            "schema_version": 2,
            "incident_id": "inc-synth-001",
            "repo_id": self.repo_id,
            "commit_sha": self.head,
            "scope_class": "route_repair",
            "grants_merge_or_publish": False,
            "canary_down": True,
            "route_outage_hours": 0,
            "issued_at": (self.now - dt.timedelta(minutes=5)).isoformat(),
            "expires_at": (self.now + dt.timedelta(hours=2)).isoformat(),
            "evidence_sha256": evidence_sha,
            "ledger_id": self.ledger_id,
            "nonce": f"nonce-{hashlib.sha256(name.encode()).hexdigest()[:24]}",
        }
        payload.update(overrides)
        p = self.root / name
        raw = raw_override if raw_override is not None else json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
        p.write_bytes(raw)
        os.chmod(p, 0o600)
        sig = self._sign_file(p, sign_key or self.op_key, MOD.APPROVAL_SIG_NAMESPACE)
        return p, sig

    def _run_cli_pty(
        self,
        args: list[str],
        confirm_line: str | None,
        env_extra: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        master_fd, slave_fd = pty.openpty()
        proc = None
        try:
            proc = subprocess.Popen(
                [sys.executable, "-u", str(SCRIPT_PATH), *args],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=subprocess.PIPE,
                env=_clean_cli_env(env_extra),
                start_new_session=True,
                close_fds=True,
            )
            os.close(slave_fd)
            slave_fd = -1
            assert proc.stderr is not None
            err_fd = proc.stderr.fileno()

            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []
            sent = False
            err_eof = False
            master_eof = False
            deadline = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=10)

            while dt.datetime.now(dt.timezone.utc) < deadline:
                watch: list[int] = []
                if not master_eof:
                    watch.append(master_fd)
                if not err_eof:
                    watch.append(err_fd)
                if not watch:
                    break
                rlist, _, _ = select.select(watch, [], [], 0.05)
                if err_fd in rlist:
                    data = os.read(err_fd, 4096)
                    if not data:
                        err_eof = True
                    else:
                        err_chunks.append(data)
                        if confirm_line is not None and not sent and b"to continue:" in b"".join(err_chunks):
                            os.write(master_fd, (confirm_line + "\n").encode("utf-8"))
                            sent = True
                if master_fd in rlist:
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError:
                        master_eof = True
                    else:
                        if not data:
                            master_eof = True
                        else:
                            out_chunks.append(data)
                if proc.poll() is not None and err_eof:
                    while not master_eof:
                        r2, _, _ = select.select([master_fd], [], [], 0.02)
                        if not r2:
                            break
                        try:
                            d2 = os.read(master_fd, 4096)
                            if not d2:
                                break
                            out_chunks.append(d2)
                        except OSError:
                            break
                    break

            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            err_text = b"".join(err_chunks).decode("utf-8", errors="replace")
            json_err = ""
            for line in reversed(err_text.splitlines()):
                if line.strip().startswith("{"):
                    json_err = line.strip()
                    break
            return (
                proc.returncode,
                b"".join(out_chunks).decode("utf-8", errors="replace"),
                json_err or err_text,
            )
        finally:
            if proc is not None and proc.stderr is not None:
                proc.stderr.close()
            if slave_fd >= 0:
                os.close(slave_fd)
            os.close(master_fd)

    def _ledger_bytes(self) -> bytes:
        return (self.policy_dir / "ledger.jsonl").read_bytes()

    # --- 1. End-to-end CLI: happy path, idempotency, incident conflict across HEADs, and cap ---
    def test_cli_happy_path_idempotency_incident_conflict_across_heads_and_cap(self) -> None:
        ev, ev_sig, ev_sha = self._make_signed_evidence("ev1.json")
        ap1, ap1_sig = self._make_signed_approval(ev_sha, "ap1.json", incident_id="inc-synth-01")
        args1 = [
            "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
            "--repo", str(self.repo), "--repo-id", self.repo_id,
            "--approval", str(ap1), "--approval-sig", str(ap1_sig),
            "--evidence", str(ev), "--evidence-sig", str(ev_sig),
        ]
        rc, out, err = self._run_cli_pty(args1, f"RECOVER inc-synth-01 {self.head[:12]}")
        self.assertEqual(rc, 0, f"stderr={err} out={out}")
        self.assertIn('"status": "RECORDED"', out)

        # Exact identical signed approval -> ALREADY_RECORDED (0 extra slots)
        rc_dup, out_dup, err_dup = self._run_cli_pty(args1, f"RECOVER inc-synth-01 {self.head[:12]}")
        self.assertEqual(rc_dup, 0, f"stderr={err_dup}")
        self.assertIn('"status": "ALREADY_RECORDED"', out_dup)
        self.assertIn('"activations_in_window": 1', out_dup)

        # Fresh approval for SAME incident on SAME HEAD -> REPLAY_CONFLICT
        before = self._ledger_bytes()
        ap1_same, ap1_same_sig = self._make_signed_approval(ev_sha, "ap1_same.json", incident_id="inc-synth-01", scope_class="security_fix")
        rc_c1, _, err_c1 = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap1_same), "--approval-sig", str(ap1_same_sig),
                "--evidence", str(ev), "--evidence-sig", str(ev_sig),
            ],
            f"RECOVER inc-synth-01 {self.head[:12]}",
        )
        self.assertEqual(rc_c1, 2)
        self.assertEqual(json.loads(err_c1)["code"], "REPLAY_CONFLICT")
        self.assertEqual(self._ledger_bytes(), before)

        # Fresh approval for SAME incident on a NEW commit HEAD H2 -> REPLAY_CONFLICT (R1 Opus / R5 Astra)!
        head2 = _commit_new_file(self.repo, "v2.txt", "v2\n")
        ev2, ev2_sig, ev2_sha = self._make_signed_evidence("ev2.json", commit_sha=head2, fresh_guest_commit_sha=head2)
        ap1_h2, ap1_h2_sig = self._make_signed_approval(ev2_sha, "ap1_h2.json", incident_id="inc-synth-01", commit_sha=head2)
        rc_c2, _, err_c2 = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap1_h2), "--approval-sig", str(ap1_h2_sig),
                "--evidence", str(ev2), "--evidence-sig", str(ev2_sig),
            ],
            f"RECOVER inc-synth-01 {head2[:12]}",
        )
        self.assertEqual(rc_c2, 2)
        self.assertEqual(json.loads(err_c2)["code"], "REPLAY_CONFLICT")
        self.assertEqual(self._ledger_bytes(), before)

        # Activation 2 on head2 with distinct incident succeeds
        ap2, ap2_sig = self._make_signed_approval(ev2_sha, "ap2.json", incident_id="inc-synth-02", commit_sha=head2)
        rc2, out2, err2 = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap2), "--approval-sig", str(ap2_sig),
                "--evidence", str(ev2), "--evidence-sig", str(ev2_sig),
            ],
            f"RECOVER inc-synth-02 {head2[:12]}",
        )
        self.assertEqual(rc2, 0, f"stderr={err2}")
        self.assertIn('"activations_in_window": 2', out2)

        # Activation 3 -> MONTHLY_CAP_EXCEEDED
        before_cap = self._ledger_bytes()
        ap3, ap3_sig = self._make_signed_approval(ev2_sha, "ap3.json", incident_id="inc-synth-03", commit_sha=head2)
        rc3, _, err3 = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap3), "--approval-sig", str(ap3_sig),
                "--evidence", str(ev2), "--evidence-sig", str(ev2_sig),
            ],
            f"RECOVER inc-synth-03 {head2[:12]}",
        )
        self.assertEqual(rc3, 2)
        self.assertEqual(json.loads(err3)["code"], "MONTHLY_CAP_EXCEEDED")
        self.assertEqual(self._ledger_bytes(), before_cap)

    # --- 2. Production trust-root isolation & mode separation (R2/R3 Opus) ---
    def test_production_trust_root_owner_and_mode_separation(self) -> None:
        prod_dir = self.root / "policy-prod"
        prod_lid = "ledger-prod-20261217-01"
        MOD.init_policy_dir(
            policy_dir=prod_dir,
            operator_signers=self.op_signers,
            evidence_signers=self.ev_signers,
            ledger_id=prod_lid,
            ledger_mode="production",
        )
        ev, ev_sig, ev_sha = self._make_signed_evidence("ev_prod.json")
        ap, ap_sig = self._make_signed_approval(ev_sha, "ap_prod.json", ledger_id=prod_lid, incident_id="inc-prod-01")

        # 2a: Production mode with default trusted owner UID=0 REFUSES unprivileged self-owned dir (R2 Opus)!
        if os.getuid() != 0:
            with self.assertRaises(MOD.RecoveryRefusal) as ctx:
                MOD.record_route_only_recovery(
                    repo_path=self.repo,
                    repo_id=self.repo_id,
                    approval_path=ap,
                    approval_sig_path=ap_sig,
                    evidence_path=ev,
                    evidence_sig_path=ev_sig,
                    rehearsal=False,
                    _default_policy_dir=prod_dir,
                    _env={},
                    _is_tty=True,
                    _confirm_reader=lambda _p: f"RECOVER inc-prod-01 {self.head[:12]}",
                    _clock_fn=lambda: self.now,
                )
            self.assertEqual(ctx.exception.code, "UNSAFE_TRUST_ROOT_OWNER")

        # 2b: Rehearsal targeting production dir OR production genesis refuses (R3 Opus)!
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_dir:
            MOD.record_route_only_recovery(
                repo_path=self.repo,
                repo_id=self.repo_id,
                approval_path=ap,
                approval_sig_path=ap_sig,
                evidence_path=ev,
                evidence_sig_path=ev_sig,
                rehearsal=True,
                policy_dir=prod_dir,
                _default_policy_dir=prod_dir,
                _env={},
                _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-prod-01 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_dir.exception.code, "REHEARSAL_PRODUCTION_DIR_FORBIDDEN")

        with self.assertRaises(MOD.RecoveryRefusal) as ctx_mode:
            MOD.record_route_only_recovery(
                repo_path=self.repo,
                repo_id=self.repo_id,
                approval_path=ap,
                approval_sig_path=ap_sig,
                evidence_path=ev,
                evidence_sig_path=ev_sig,
                rehearsal=True,
                policy_dir=prod_dir,
                _default_policy_dir=self.root / "other-prod",
                _env={},
                _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-prod-01 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_mode.exception.code, "LEDGER_MODE_MISMATCH")

        # 2c: Production happy path when owner matches trusted UID (R5 Opus)
        res = MOD.record_route_only_recovery(
            repo_path=self.repo,
            repo_id=self.repo_id,
            approval_path=ap,
            approval_sig_path=ap_sig,
            evidence_path=ev,
            evidence_sig_path=ev_sig,
            rehearsal=False,
            _default_policy_dir=prod_dir,
            _trusted_policy_owner_uid=os.getuid(),
            _env={},
            _is_tty=True,
            _confirm_reader=lambda _p: f"RECOVER inc-prod-01 {self.head[:12]}",
            _clock_fn=lambda: self.now,
        )
        self.assertEqual(res.status, "RECORDED")
        self.assertEqual(res.mode, "production")

        # 2d: Same key in both operator and evidence signers refuses at init (R2 Opus)
        same_ev = self.keys_dir / "same_ev.allowed_signers"
        same_ev.write_text(
            f"{MOD.EVIDENCE_PRINCIPAL} {self.op_key.with_suffix('.pub').read_text().strip()}\n",
            encoding="utf-8",
        )
        os.chmod(same_ev, 0o600)
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_col:
            MOD.init_policy_dir(
                policy_dir=self.root / "policy-collision",
                operator_signers=self.op_signers,
                evidence_signers=same_ev,
                ledger_mode="rehearsal",
            )
        self.assertEqual(ctx_col.exception.code, "SIGNER_ROLE_COLLISION")

    # --- 3. Init durability: write-all short-write loop, parent dir fsync, no chmod on existing dir (R1/R2/R3 Astra) ---
    def test_init_short_write_dir_fsync_and_existing_mode_preserved(self) -> None:
        # 3a: Existing 0750 directory keeps 0750 mode on ALREADY_INITIALIZED refusal (R2 Astra)
        d750 = self.root / "pre750"
        d750.mkdir(mode=0o750)
        os.chmod(d750, 0o750)
        MOD.init_policy_dir(
            policy_dir=d750,
            operator_signers=self.op_signers,
            evidence_signers=self.ev_signers,
            ledger_mode="rehearsal",
        )
        self.assertEqual(os.stat(d750).st_mode & 0o777, 0o750)
        with self.assertRaises(MOD.RecoveryRefusal) as ctx:
            MOD.init_policy_dir(
                policy_dir=d750,
                operator_signers=self.op_signers,
                evidence_signers=self.ev_signers,
                ledger_mode="rehearsal",
            )
        self.assertEqual(ctx.exception.code, "ALREADY_INITIALIZED")
        self.assertEqual(os.stat(d750).st_mode & 0o777, 0o750)

        # 3b: Short-write writer completes cleanly via write-all loop AND fsyncs files + dir + parent (R1/R3 Astra)
        short_dir = self.root / "nested" / "short-policy"
        fsynced_fds: list[int] = []
        write_calls = {"n": 0}

        def _chunked_write(fd: int, data: bytes) -> int:
            write_calls["n"] += 1
            return os.write(fd, bytes(data[:17]))

        def _rec_fsync(fd: int) -> None:
            fsynced_fds.append(fd)
            os.fsync(fd)

        MOD.init_policy_dir(
            policy_dir=short_dir,
            operator_signers=self.op_signers,
            evidence_signers=self.ev_signers,
            ledger_id="ledger-short-0001",
            ledger_mode="rehearsal",
            _write_fn=_chunked_write,
            _fsync_fn=_rec_fsync,
        )
        self.assertGreater(write_calls["n"], 10)
        # 4 files + policy_dir + 2 newly created parent dirs = 7 fsync calls!
        self.assertGreaterEqual(len(fsynced_fds), 7)
        led_raw = (short_dir / "ledger.jsonl").read_bytes()
        self.assertTrue(led_raw.endswith(b"\n"))
        MOD._validate_ledger_bytes(led_raw, "ledger-short-0001", "rehearsal")

        # 3c: Zero-progress write raises LEDGER_ERROR (R1 Astra)
        fail_dir = self.root / "fail-write-policy"
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_w:
            MOD.init_policy_dir(
                policy_dir=fail_dir,
                operator_signers=self.op_signers,
                evidence_signers=self.ev_signers,
                ledger_mode="rehearsal",
                _write_fn=lambda _fd, _b: 0,
            )
        self.assertEqual(ctx_w.exception.code, "LEDGER_ERROR")

    # --- 4. All mutation-killing core refusals (R4/R5 Opus) ---
    def test_all_core_refusals_and_outage_72h_boundary(self) -> None:
        ev, ev_sig, ev_sha = self._make_signed_evidence("ev_core.json")

        # 4a: Outage boundary: canary_down=False with 72h -> ROUTE_NOT_ELIGIBLE; 72.1h -> RECORDED (R4 Opus)!
        ap72, ap72_sig = self._make_signed_approval(
            ev_sha, "ap72.json", incident_id="inc-out-72", canary_down=False, route_outage_hours=72
        )
        with self.assertRaises(MOD.RecoveryRefusal) as ctx:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap72, approval_sig_path=ap72_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-out-72 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx.exception.code, "ROUTE_NOT_ELIGIBLE")

        ap721, ap721_sig = self._make_signed_approval(
            ev_sha, "ap721.json", incident_id="inc-out-721", canary_down=False, route_outage_hours=72.1
        )
        res = MOD.record_route_only_recovery(
            repo_path=self.repo, repo_id=self.repo_id,
            approval_path=ap721, approval_sig_path=ap721_sig,
            evidence_path=ev, evidence_sig_path=ev_sig,
            rehearsal=True, policy_dir=self.policy_dir,
            _env={}, _is_tty=True,
            _confirm_reader=lambda _p: f"RECOVER inc-out-721 {self.head[:12]}",
            _clock_fn=lambda: self.now,
        )
        self.assertEqual(res.status, "RECORDED")

        # 4b: Every remaining mutant check (R5 Opus)
        mutant_cases = [
            ("grants_merge_true", {"grants_merge_or_publish": True}, "FORBIDDEN_AUTHORITY"),
            ("evidence_digest_mismatch", {"evidence_sha256": "a" * 64}, "EVIDENCE_DIGEST_MISMATCH"),
            ("not_yet_valid", {"issued_at": (self.now + dt.timedelta(hours=1)).isoformat(), "expires_at": (self.now + dt.timedelta(hours=3)).isoformat()}, "APPROVAL_NOT_YET_VALID"),
            ("ledger_id_mismatch", {"ledger_id": "ledger-wrong-9999"}, "LEDGER_ID_MISMATCH"),
        ]
        for label, overrides, want_code in mutant_cases:
            with self.subTest(case=label):
                ap_m, ap_m_sig = self._make_signed_approval(ev_sha, f"ap_{label}.json", incident_id=f"inc-{label}", **overrides)
                with self.assertRaises(MOD.RecoveryRefusal) as ctx_m:
                    MOD.record_route_only_recovery(
                        repo_path=self.repo, repo_id=self.repo_id,
                        approval_path=ap_m, approval_sig_path=ap_m_sig,
                        evidence_path=ev, evidence_sig_path=ev_sig,
                        rehearsal=True, policy_dir=self.policy_dir,
                        _env={}, _is_tty=True,
                        _confirm_reader=lambda _p, inc=f"inc-{label}": f"RECOVER {inc} {self.head[:12]}",
                        _clock_fn=lambda: self.now,
                    )
                self.assertEqual(ctx_m.exception.code, want_code)

        # Wrong confirmation phrase -> HUMAN_CONFIRMATION_FAILED
        ap_ok, ap_ok_sig = self._make_signed_approval(ev_sha, "ap_conf.json", incident_id="inc-wrong-conf")
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_c:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: "WRONG PHRASE",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_c.exception.code, "HUMAN_CONFIRMATION_FAILED")

        # Evidence commit_sha mismatch -> REVIEW_HASH_MISMATCH
        ev_badsha, ev_badsha_sig, ev_badsha_sha = self._make_signed_evidence("ev_badsha.json", commit_sha="0" * 40)
        ap_bs, ap_bs_sig = self._make_signed_approval(ev_badsha_sha, "ap_bs.json", incident_id="inc-badsha")
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_bs:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_bs, approval_sig_path=ap_bs_sig,
                evidence_path=ev_badsha, evidence_sig_path=ev_badsha_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-badsha {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_bs.exception.code, "REVIEW_HASH_MISMATCH")

        # Tampered entry_hash AND tampered prev_hash in ledger -> CORRUPT_LEDGER
        led = self.policy_dir / "ledger.jsonl"
        orig = led.read_bytes()
        lines = orig.decode("utf-8").splitlines()
        row1 = json.loads(lines[1])
        row1_bad_eh = dict(row1, entry_hash="f" * 64)
        led.write_text(lines[0] + "\n" + json.dumps(row1_bad_eh, sort_keys=True) + "\n", encoding="utf-8")
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_eh:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-wrong-conf {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_eh.exception.code, "CORRUPT_LEDGER")

        row1_bad_ph_body = {k: v for k, v in row1.items() if k != "entry_hash"}
        row1_bad_ph_body["prev_hash"] = "e" * 64
        row1_bad_ph = dict(row1_bad_ph_body, entry_hash=MOD._compute_entry_hash(row1_bad_ph_body))
        led.write_text(lines[0] + "\n" + json.dumps(row1_bad_ph, sort_keys=True) + "\n", encoding="utf-8")
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_ph:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-wrong-conf {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_ph.exception.code, "CORRUPT_LEDGER")
        led.write_bytes(orig)

    # --- 5. Remaining mandatory drills (TTY, GIT_DIR, expiry wait, canonical labs, rogue sig, strict JSON, concurrency) ---
    def test_drills_tty_git_hijack_expiry_labs_sigs_and_concurrency(self) -> None:
        ev, ev_sig, ev_sha = self._make_signed_evidence("ev_all.json")
        ap, ap_sig = self._make_signed_approval(ev_sha, "ap_all.json")
        before = self._ledger_bytes()

        # Non-TTY & agent env
        p = subprocess.run(
            [
                sys.executable, str(SCRIPT_PATH), "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap), "--approval-sig", str(ap_sig),
                "--evidence", str(ev), "--evidence-sig", str(ev_sig),
            ],
            env=_clean_cli_env(), input="x\n", capture_output=True, text=True,
        )
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stderr)["code"], "NON_TTY_FORBIDDEN")

        rc, _, err = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap), "--approval-sig", str(ap_sig),
                "--evidence", str(ev), "--evidence-sig", str(ev_sig),
            ],
            f"RECOVER inc-synth-001 {self.head[:12]}",
            env_extra={"AI_AGENT": "1"},
        )
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(err)["code"], "AGENT_INVOCATION_FORBIDDEN")

        # GIT_DIR hijack
        repo_b = self.root / "repo_b"
        head_b = _init_temp_git_repo(repo_b, content="distinct-b\n")
        ev_b, ev_b_sig, ev_b_sha = self._make_signed_evidence("ev_b.json", commit_sha=head_b, fresh_guest_commit_sha=head_b)
        ap_b, ap_b_sig = self._make_signed_approval(ev_b_sha, "ap_b.json", commit_sha=head_b)
        rc_g, _, err_g = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap_b), "--approval-sig", str(ap_b_sig),
                "--evidence", str(ev_b), "--evidence-sig", str(ev_b_sig),
            ],
            f"RECOVER inc-synth-001 {head_b[:12]}",
            env_extra={"GIT_DIR": str(repo_b / ".git"), "GIT_WORK_TREE": str(repo_b)},
        )
        self.assertEqual(rc_g, 2)
        self.assertEqual(json.loads(err_g)["code"], "COMMIT_HASH_MISMATCH")

        # Canonical lab alias anthropic vs claude & rogue sig
        ev_al, ev_al_sig, ev_al_sha = self._make_signed_evidence("ev_al.json", author_lab="anthropic", reviewer_lab="claude")
        ap_al, ap_al_sig = self._make_signed_approval(ev_al_sha, "ap_al.json")
        rc_al, _, err_al = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap_al), "--approval-sig", str(ap_al_sig),
                "--evidence", str(ev_al), "--evidence-sig", str(ev_al_sig),
            ],
            f"RECOVER inc-synth-001 {self.head[:12]}",
        )
        self.assertEqual(rc_al, 2)
        self.assertEqual(json.loads(err_al)["code"], "REVIEWER_NOT_INDEPENDENT")

        ap_rg, ap_rg_sig = self._make_signed_approval(ev_sha, "ap_rg.json", sign_key=self.rogue_key)
        rc_rg, _, err_rg = self._run_cli_pty(
            [
                "record", "--rehearsal", "--policy-dir", str(self.policy_dir),
                "--repo", str(self.repo), "--repo-id", self.repo_id,
                "--approval", str(ap_rg), "--approval-sig", str(ap_rg_sig),
                "--evidence", str(ev), "--evidence-sig", str(ev_sig),
            ],
            f"RECOVER inc-synth-001 {self.head[:12]}",
        )
        self.assertEqual(rc_rg, 2)
        self.assertEqual(json.loads(err_rg)["code"], "SIGNER_VERIFICATION_FAILED")
        self.assertEqual(self._ledger_bytes(), before)

        # 4 concurrent writers -> exactly 2 RECORDED, 2 MONTHLY_CAP_EXCEEDED
        aps = [self._make_signed_approval(ev_sha, f"ap_c{i}.json", incident_id=f"inc-conc-0{i}") for i in range(4)]
        outcomes: list[str] = []
        lock = threading.Lock()
        barrier = threading.Barrier(4)

        def _worker(i: int) -> None:
            ap_i, ap_i_sig = aps[i]
            barrier.wait()
            try:
                res = MOD.record_route_only_recovery(
                    repo_path=self.repo, repo_id=self.repo_id,
                    approval_path=ap_i, approval_sig_path=ap_i_sig,
                    evidence_path=ev, evidence_sig_path=ev_sig,
                    rehearsal=True, policy_dir=self.policy_dir,
                    _env={}, _is_tty=True,
                    _confirm_reader=lambda _p, idx=i: f"RECOVER inc-conc-0{idx} {self.head[:12]}",
                    _clock_fn=lambda: self.now,
                )
                with lock:
                    outcomes.append(res.status)
            except MOD.RecoveryRefusal as err:
                with lock:
                    outcomes.append(err.code)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        self.assertEqual(outcomes.count("RECORDED"), 2, f"outcomes={outcomes}")
        self.assertEqual(outcomes.count("MONTHLY_CAP_EXCEEDED"), 2, f"outcomes={outcomes}")

    def test_post_wait_revalidation_strict_json_descriptor_and_lock_timeout(self) -> None:
        ev, ev_sig, ev_sha = self._make_signed_evidence("ev_pw.json")

        # Expiry during prompt wait -> APPROVAL_EXPIRED under lock
        exp_t = self.now + dt.timedelta(seconds=20)
        ap_e, ap_e_sig = self._make_signed_approval(
            ev_sha, "ap_exp.json", incident_id="inc-exp-01",
            issued_at=(exp_t - dt.timedelta(hours=1)).isoformat(),
            expires_at=exp_t.isoformat(),
        )
        t_box = {"t": self.now}
        def _slow(_p: str) -> str:
            t_box["t"] = exp_t + dt.timedelta(seconds=5)
            return f"RECOVER inc-exp-01 {self.head[:12]}"
        with self.assertRaises(MOD.RecoveryRefusal) as ctx:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_e, approval_sig_path=ap_e_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True, _confirm_reader=_slow, _clock_fn=lambda: t_box["t"],
            )
        self.assertEqual(ctx.exception.code, "APPROVAL_EXPIRED")

        # Missing ssh-keygen binary -> SIGNER_VERIFICATION_FAILED
        ap_ok, ap_ok_sig = self._make_signed_approval(ev_sha, "ap_ok2.json", incident_id="inc-ok-02")
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_b:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-ok-02 {self.head[:12]}",
                _clock_fn=lambda: self.now,
                _ssh_keygen_bin="/nonexistent/ssh-keygen",
            )
        self.assertEqual(ctx_b.exception.code, "SIGNER_VERIFICATION_FAILED")

        # Lock timeout when lock held externally
        lfd = os.open(str(self.policy_dir / "ledger.lock"), os.O_RDWR)
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(MOD.RecoveryRefusal) as ctx_lt:
                MOD.record_route_only_recovery(
                    repo_path=self.repo, repo_id=self.repo_id,
                    approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                    evidence_path=ev, evidence_sig_path=ev_sig,
                    rehearsal=True, policy_dir=self.policy_dir,
                    _env={}, _is_tty=True,
                    _confirm_reader=lambda _p: f"RECOVER inc-ok-02 {self.head[:12]}",
                    _clock_fn=lambda: self.now, _lock_timeout_sec=0.1,
                )
            self.assertEqual(ctx_lt.exception.code, "LOCK_TIMEOUT")
        finally:
            fcntl.flock(lfd, fcntl.LOCK_UN)
            os.close(lfd)

        # Unterminated tail, hardlink (mode untouched), and deleted ledger
        led = self.policy_dir / "ledger.jsonl"
        orig = led.read_bytes()
        led.write_bytes(orig.rstrip(b"\n"))
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_t:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-ok-02 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_t.exception.code, "UNTERMINATED_LEDGER_TAIL")

        other = self.root / "other.txt"
        other.write_bytes(orig)
        os.chmod(other, 0o644)
        led.unlink()
        os.link(other, led)
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_hl:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-ok-02 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_hl.exception.code, "UNSAFE_PATH")
        self.assertEqual(os.stat(other).st_mode & 0o777, 0o644)

        led.unlink()
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_del:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap_ok, approval_sig_path=ap_ok_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=self.policy_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-ok-02 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_del.exception.code, "LEDGER_NOT_PROVISIONED")

    # --- 7. Panel-3 closure tests: RN-1 (root/userns git safe.directory), RT-1 (5 mutants), R3/R6 (parent fsync & replay fsync) ---
    def test_panel3_rn1_rt1_r3_r6_durability_signers_and_root_git(self) -> None:
        from unittest import mock

        # 7a (RT-1): Non-Ed25519 (RSA/ECDSA) signer key refused at init & parse
        rsa_signers = self.keys_dir / "rsa.allowed_signers"
        rsa_signers.write_text(f"{MOD.OPERATOR_PRINCIPAL} ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQDummy\n", encoding="utf-8")
        os.chmod(rsa_signers, 0o600)
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_rsa:
            MOD.init_policy_dir(
                policy_dir=self.root / "policy-rsa",
                operator_signers=rsa_signers,
                evidence_signers=self.ev_signers,
                ledger_mode="rehearsal",
            )
        self.assertEqual(ctx_rsa.exception.code, "INVALID_SIGNERS")

        # 7b (R3): Multi-level pre-existing directories (simulating concurrent initializer A
        # creating D/mid/P and pausing) STILL fsync P -> mid -> D in strict bottom-up order!
        pre_mid = self.root / "concurrent-mid-a"
        pre_mid.mkdir(mode=0o700)
        pre_dir = pre_mid / "pre-created-by-concurrent-a"
        pre_dir.mkdir(mode=0o700)
        synced_inodes: list[tuple[int, int]] = []
        def _track_fsync(fd: int) -> None:
            st = os.fstat(fd)
            synced_inodes.append((st.st_dev, st.st_ino))
            os.fsync(fd)
        MOD.init_policy_dir(
            policy_dir=pre_dir,
            operator_signers=self.op_signers,
            evidence_signers=self.ev_signers,
            ledger_id="ledger-r3-0001",
            ledger_mode="rehearsal",
            _fsync_fn=_track_fsync,
        )
        p_st = os.stat(pre_dir)
        mid_st = os.stat(pre_mid)
        root_st = os.stat(self.root)
        p_id = (p_st.st_dev, p_st.st_ino)
        mid_id = (mid_st.st_dev, mid_st.st_ino)
        root_id = (root_st.st_dev, root_st.st_ino)
        self.assertIn(p_id, synced_inodes)
        self.assertIn(mid_id, synced_inodes)
        self.assertIn(root_id, synced_inodes)
        self.assertLess(synced_inodes.index(p_id), synced_inodes.index(mid_id))
        self.assertLess(synced_inodes.index(mid_id), synced_inodes.index(root_id))

        # 7c (RT-1 + R6): Record fsyncs ledger fd on BOTH RECORDED and ALREADY_RECORDED, and propagates fsync error!
        ev, ev_sig, ev_sha = self._make_signed_evidence("ev_rt1.json")
        ap, ap_sig = self._make_signed_approval(ev_sha, "ap_rt1.json", incident_id="inc-rt1-01", ledger_id="ledger-r3-0001")
        led_st = os.stat(pre_dir / "ledger.jsonl")
        led_id = (led_st.st_dev, led_st.st_ino)

        rec_synced: list[tuple[int, int]] = []
        def _rec_fsync(fd: int) -> None:
            st = os.fstat(fd)
            rec_synced.append((st.st_dev, st.st_ino))
            os.fsync(fd)
        r1 = MOD.record_route_only_recovery(
            repo_path=self.repo, repo_id=self.repo_id,
            approval_path=ap, approval_sig_path=ap_sig,
            evidence_path=ev, evidence_sig_path=ev_sig,
            rehearsal=True, policy_dir=pre_dir,
            _env={}, _is_tty=True,
            _confirm_reader=lambda _p: f"RECOVER inc-rt1-01 {self.head[:12]}",
            _clock_fn=lambda: self.now, _fsync_fn=_rec_fsync,
        )
        self.assertEqual(r1.status, "RECORDED")
        self.assertIn(led_id, rec_synced)

        # Exact replay ALSO fsyncs ledger fd (R6)
        replay_synced: list[tuple[int, int]] = []
        def _rep_fsync(fd: int) -> None:
            st = os.fstat(fd)
            replay_synced.append((st.st_dev, st.st_ino))
            os.fsync(fd)
        r2 = MOD.record_route_only_recovery(
            repo_path=self.repo, repo_id=self.repo_id,
            approval_path=ap, approval_sig_path=ap_sig,
            evidence_path=ev, evidence_sig_path=ev_sig,
            rehearsal=True, policy_dir=pre_dir,
            _env={}, _is_tty=True,
            _confirm_reader=lambda _p: f"RECOVER inc-rt1-01 {self.head[:12]}",
            _clock_fn=lambda: self.now, _fsync_fn=_rep_fsync,
        )
        self.assertEqual(r2.status, "ALREADY_RECORDED")
        self.assertIn(led_id, replay_synced)

        # Failing fsync refuses with LEDGER_ERROR (RT-1 + R6)
        def _boom_fsync(_fd: int) -> None:
            raise OSError("simulated I/O error on fsync")
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_fs:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap, approval_sig_path=ap_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=pre_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-rt1-01 {self.head[:12]}",
                _clock_fn=lambda: self.now, _fsync_fn=_boom_fsync,
            )
        self.assertEqual(ctx_fs.exception.code, "LEDGER_ERROR")

        # 7d (RT-1): Record-time signer file owner mismatch rejected independently of policy dir owner!
        real_fstat = os.fstat
        signer_ino = os.stat(pre_dir / "operator.allowed_signers").st_ino
        def _fake_signer_uid(fd: int):
            st = real_fstat(fd)
            if st.st_ino == signer_ino:
                vals = list(st)
                vals[4] = st.st_uid + 1  # st_uid mismatch!
                return os.stat_result(vals)
            return st
        with mock.patch.object(os, "fstat", side_effect=_fake_signer_uid):
            with self.assertRaises(MOD.RecoveryRefusal) as ctx_so:
                MOD.record_route_only_recovery(
                    repo_path=self.repo, repo_id=self.repo_id,
                    approval_path=ap, approval_sig_path=ap_sig,
                    evidence_path=ev, evidence_sig_path=ev_sig,
                    rehearsal=True, policy_dir=pre_dir,
                    _env={}, _is_tty=True,
                    _confirm_reader=lambda _p: f"RECOVER inc-rt1-01 {self.head[:12]}",
                    _clock_fn=lambda: self.now,
                )
            self.assertEqual(ctx_so.exception.code, "UNSAFE_TRUST_ROOT_OWNER")

        # 7e (RT-1): Post-init key collision introduced into evidence.allowed_signers refused at record time!
        ev_file = pre_dir / "evidence.allowed_signers"
        os.chmod(ev_file, 0o600)
        ev_file.write_text(
            f"{MOD.EVIDENCE_PRINCIPAL} {self.op_key.with_suffix('.pub').read_text().strip()}\n",
            encoding="utf-8",
        )
        os.chmod(ev_file, 0o400)
        with self.assertRaises(MOD.RecoveryRefusal) as ctx_rc:
            MOD.record_route_only_recovery(
                repo_path=self.repo, repo_id=self.repo_id,
                approval_path=ap, approval_sig_path=ap_sig,
                evidence_path=ev, evidence_sig_path=ev_sig,
                rehearsal=True, policy_dir=pre_dir,
                _env={}, _is_tty=True,
                _confirm_reader=lambda _p: f"RECOVER inc-rt1-01 {self.head[:12]}",
                _clock_fn=lambda: self.now,
            )
        self.assertEqual(ctx_rc.exception.code, "SIGNER_ROLE_COLLISION")

        # 7f (RN-1): Root (euid 0 via unshare -r) inspecting an unprivileged-owned repo succeeds
        # AND when euid == 0, -c safe.directory=<resolved> is passed cleanly to read-only git rev-parse.
        probe = subprocess.run(
            [
                "/usr/bin/unshare", "-r",
                sys.executable, "-c",
                (
                    f"import importlib.util, pathlib, sys; "
                    f"s = importlib.util.spec_from_file_location('m', {str(SCRIPT_PATH)!r}); "
                    f"m = importlib.util.module_from_spec(s); sys.modules['m'] = m; s.loader.exec_module(m); "
                    f"print(m._git_verify_repo_and_head(pathlib.Path({str(self.repo)!r})))"
                ),
            ],
            env=_clean_cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(probe.returncode, 0, f"unshare -r root git probe failed: {probe.stderr}")
        self.assertEqual(probe.stdout.strip(), self.head)

        # Also verify a real root-euid subprocess invocation against a repo whose owner differs
        # (using unshare -r against a root-owned repo vs user-owned /tmp dir or mocked subprocess argv check).
        seen_cmds: list[list[str]] = []
        real_run = subprocess.run
        def _capture_run(cmd, *a, **kw):
            seen_cmds.append(list(cmd))
            return real_run(cmd, *a, **kw)
        with mock.patch.object(os, "geteuid", return_value=0), mock.patch.object(subprocess, "run", side_effect=_capture_run):
            got_head = MOD._git_verify_repo_and_head(self.repo)
        self.assertEqual(got_head, self.head)
        self.assertTrue(
            any(f"safe.directory={self.repo.resolve()}" in c for c in seen_cmds),
            f"expected -c safe.directory=<resolved> when euid==0, got {seen_cmds}",
        )


if __name__ == "__main__":
    unittest.main()
