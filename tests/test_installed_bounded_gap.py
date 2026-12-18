"""Verify a scoped ingestion failure and a lost acknowledgment across installed processes."""
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.accept_project import EARLY, KEY, LATE, Trial


SOURCE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(which("git"), "project acceptance needs Git")
class InstalledBoundedGap(unittest.TestCase):
    def test_discarded_intake_ack_restarted_worker_and_an_independent_safe_read(self):
        with TemporaryDirectory(prefix="strata-installed-gap-") as temp:
            # The installed connect command returns physical paths, as does
            # the standalone Trial runner. macOS temp roots may use /var
            # while the physical directory is /private/var.
            root = Path(temp).resolve()
            program = root/"independent.pyz"
            subprocess.run([sys.executable, "-I", str(SOURCE/"tools"/"build_zipapp.py"), str(program)],
                           check=True, capture_output=True, timeout=30)
            trial = Trial(root, program)
            trial.command("init")
            trial.connect()
            other = "shipping.channel"
            with trial.session(True) as reader:
                blue = reader("suggest", id="choose-blue", anchor=KEY, day=EARLY, text="blue", value="blue")
                fixed = reader("suggest", id="choose-other", anchor=other, day=EARLY,
                               text="independent scope item", value="steady")
                trial.decide(EARLY, blue["claim"])
                checked = trial.admin("review", anchor=other, when=EARLY)
                trial.admin("decide", anchor=other, when=EARLY, choose=fixed["claim"],
                            ticket=checked["ticket"], reason="compared the unrelated fictional original")
                old = reader("read", anchor=KEY, day=LATE)
                self.assertEqual(reader("check", day=LATE, pin=old["pin"])["status"], "ready")
                initial_version = trial.version()

                gap = root/"ambiguous-original.md"
                gap_bytes = b"Discussion about changing this channel is still unresolved."
                gap.write_bytes(gap_bytes)
                selected = ["--file", str(gap), "--id", "one-gap", "--target", KEY]
                preview = trial.command("intake", None, *selected)
                args = selected+["--approve", preview["approve"]]
                # The installed producer publishes and exits, but its reply
                # is physically discarded, not carried into the retry.
                subprocess.run(trial.args("intake")+args, cwd=trial.work, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=45)
                self.assertEqual(trial.version(), initial_version+1)
                recovered = trial.command("intake", None, *args)
                self.assertEqual(recovered["status"], "received")
                self.assertEqual(trial.version(), initial_version+1)
                self.assertEqual(reader("check", day=LATE, pin=old["pin"])["status"], "pending")
                self.assertEqual(reader("read", anchor=KEY, day=LATE), {"status":"pending"})
                self.assertEqual(reader("read", anchor=other, day=LATE)["value"], "steady")
                self.assertEqual(trial.command("worker", None, "--once", "--batch", "1")["results"],
                                 {"degraded":1})

                late = root/"late-original.md"
                late_bytes = f"remember {LATE} {KEY}: green".encode()
                late.write_bytes(late_bytes)
                next_source = ["--file", str(late), "--id", "late-green", "--target", KEY]
                preview = trial.command("intake", None, *next_source)
                admitted = trial.command("intake", None, *next_source, "--approve", preview["approve"])
                # A fresh executable starts from committed receipts, not a
                # passed notification or the memory of the first worker.
                self.assertEqual(trial.command("worker", None, "--once", "--batch", "1")["results"], {"ok":1})
                before_repeat = trial.version()
                self.assertEqual(trial.command("worker", None, "--once", "--batch", "1")["results"],
                                 {"degraded":1})
                self.assertEqual(trial.version(), before_repeat)  # no duplicate failed re-assessment
                self.assertEqual(reader("read", anchor=KEY, day=LATE), {"status":"pending"})
                self.assertEqual(reader("read", anchor=other, day=LATE)["value"], "steady")

                row = trial.admin("receipt", id=recovered["receipt"])
                self.assertEqual(row["data"]["text"], gap_bytes.decode())
                trial.publish({"id":"owner-reviewed-no-decision", "op":"assess", "data":{
                    "receipt": recovered["receipt"], "outcome":"ok", "claims":[]}})
                with trial.session(True) as fresh:
                    warning = fresh("read", anchor=KEY, day=LATE)
                    self.assertEqual((warning.get("value"), warning.get("action_status")),
                                     ("blue", "verify_change"))
                    self.assertEqual(fresh("check", day=LATE, pin=warning["pin"]),
                                     {"status":"pending", "reason":"verify_change"})
                    draft = trial.admin("review", anchor=KEY, when=LATE)
                    claims = [row for row in draft["claims"] if row["receipt"] == admitted["receipt"]]
                    self.assertEqual(len(claims), 1)
                    trial.decide(LATE, claims[0]["id"])
                    answer = fresh("read", anchor=KEY, day=LATE)
                    self.assertEqual(answer["value"], "green")
                    self.assertEqual(fresh("read", anchor=KEY, day=EARLY)["value"], "blue")
                    self.assertEqual(fresh("check", day=LATE, pin=answer["pin"])["status"], "ready")
                self.assertEqual(gap.read_bytes(), gap_bytes)
                self.assertEqual(late.read_bytes(), late_bytes)
