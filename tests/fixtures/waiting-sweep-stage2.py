"""Offline Stage 2 card replay against a dotfiles checkout.

Run with python3 -B FILE DOTFILES_ROOT. Set SWEEP_UNDER_TEST to select an
older sweep for comparison. The replay uses a fixture Home database and fake
routing commands. It never edits live cards.
"""
import importlib.util
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
import unittest

if len(sys.argv) < 2:
    sys.exit("usage: waiting-sweep-stage2.py DOTFILES_ROOT [unittest arguments]")
bin_dir = Path(sys.argv.pop(1)).resolve() / "common/.local/bin"
harness = bin_dir / "tests/test_mk_waiting_sweep.py"
spec = importlib.util.spec_from_file_location("sweep_fixtures", harness)
tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tests)
tests.PATH = os.environ.get("SWEEP_UNDER_TEST", str(bin_dir / "mk-waiting-sweep"))


class CompletedStage2(tests.Base):
    def report(self, path, result):
        fake_bb = Path(self.tmp) / "fake-bb"
        fake_bb.write_text("""#!/bin/bash
case "$1 $2" in
  'home report') echo '{"matched":0}' ;;
  'thread tell') exit 0 ;;
  *) exit 64 ;;
esac
""")
        fake_bb.chmod(0o755)
        message = Path(self.tmp) / "result.txt"
        message.write_text(f"Stage 2 fixture: {result}\n")
        args = [str(bin_dir / "report-tell"), "thr_88gdh42g9a",
                "--message-file", str(message), "--script", path, "--result", result]
        if result == "failed":
            args += ["--step", "step1-preflight.sh", "--log", str(message)]
        proc = subprocess.run(args, capture_output=True, text=True, check=False,
                              env=dict(os.environ, REPORT_TELL_TESTING="1", REPORT_TELL_BB=str(fake_bb),
                                       REPORT_TELL_VIZIER="/usr/bin/false", REPORT_TELL_STORAGE=self.storage,
                                       REPORT_TELL_RECEIPTS=self.receipts_log))
        self.assertEqual(proc.returncode, 0, proc)

    def run_case(self, *, done, has_receipt):
        thread = "thr_88gdh42g9a"
        path, digest = self.script(thread=thread, name="stage2-publish-clavain.sh")
        failed = f"bash {path}\n\nAssertionError\nresult: failed (step step1-preflight.sh)"
        self.card("FIXTURE-1", "closed", status="done" if done else "backlog",
                  thread=thread, question=f"Run this script:\nbash {path}\nsha256 {digest}",
                  options=[{"id": "run", "label": "Run it", "instruction": f"bash {path}\nsha256 {digest}"}],
                  recommendation="run", pick="other", reason=failed)
        if done:
            # Separate the older pasted answer from the new open decision, and
            # leave moves empty to reproduce a missing Your-move row.
            with sqlite3.connect(self.db) as db:
                db.execute("insert into decisions select 'fixture-g5',task_id,5,body_json,filed_at,project,project_root from decisions")
                db.execute("update cards set state='open'")
                assert db.execute("select state,status from cards").fetchone() == ("open", "done")
                assert db.execute("select max(generation) from decisions").fetchone() == (5,)
                assert db.execute("select count(*) from moves").fetchone() == (0,)
        if has_receipt:
            self.report(path, "ok")
        self.report(path, "failed")
        fake = tests.Fake(threads=[{"id": thread}])
        self.mod.RUNNER = fake
        args = self.common()
        if "--receipts-log" not in self.mod.parse_args.__code__.co_consts:
            args = args[:-2]
        self.assertEqual(self.mod.main(args + ["--sources", "b", "--apply"]), 0)
        self.assertEqual(fake.bring_backs(), [])
        self.assertEqual([argv for argv, _ in fake.calls if os.path.basename(argv[0]) == "autarch"], [])

    def test_done_task_open_generation_five_with_no_move(self):
        self.run_case(done=True, has_receipt=True)

    def test_prior_verification_suppresses_refile_even_if_task_not_done(self):
        self.run_case(done=False, has_receipt=True)


if __name__ == "__main__":
    unittest.main()
