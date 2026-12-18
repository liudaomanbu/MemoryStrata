"""Independent installed process sessions against one fictional Markdown/Git vault."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from tools.accept_project import Trial, line


SOURCE = Path(__file__).resolve().parents[1]
TASK = {"level": "private", "task": "publish"}


@unittest.skipUnless(which("git"), "project acceptance needs Git")
class InstalledConcurrentSessions(unittest.TestCase):
    def test_distinct_retries_collisions_and_checkpoint_version(self):
        with TemporaryDirectory(prefix="strata-owned-sessions-") as temp:
            root = Path(temp)
            program = root / "independent.pyz"
            subprocess.run([sys.executable, "-I", str(SOURCE / "tools" / "build_zipapp.py"), str(program)],
                           check=True, capture_output=True, timeout=30)
            trial = Trial(root, program)
            trial.command("init")
            marker = trial.work / "original.md"
            original = b"independent synthetic business source\n"
            marker.write_bytes(original)

            def call(tool, arguments, start=None):
                frames = (
                    {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
                       "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"}}},
                    {"method": "notifications/initialized"},
                    {"id": 2, "method": "tools/call", "params": {"name": "memory_" + tool,
                     "arguments": arguments}},
                )
                if start is not None:
                    start.wait(timeout=15)
                result = subprocess.run(trial.args("mcp"), cwd=trial.work, capture_output=True,
                                        input=b"".join(line({"jsonrpc": "2.0", **f}) for f in frames),
                                        check=True, timeout=45)
                messages = [json.loads(item) for item in result.stdout.splitlines()]
                self.assertEqual([1, 2], [item.get("id") for item in messages])
                self.assertEqual(messages[0]["result"]["protocolVersion"], "2025-11-25")
                return json.loads(messages[1]["result"]["content"][0]["text"])

            def pair(tool, first, second):
                start = Barrier(2)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    jobs = [pool.submit(call, tool, row, start) for row in (first, second)]
                    return [job.result(timeout=52) for job in jobs]

            def receipt(reply):
                return trial.admin("receipt", id=reply["receipt"])["data"]["text"]

            before = trial.version()
            message = {"id": "same-input", "text": "One receipt for matching retries."}
            a, b = pair("capture", message, message)
            self.assertEqual(a, b)
            self.assertEqual(a["status"], "received")
            self.assertEqual(receipt(a), message["text"])
            self.assertEqual(trial.version(), before + 1)

            competing = [{"id": "contested-input", "text": text} for text in
                         ("Use the first proposal.", "Use the competing proposal.")]
            race = pair("capture", *competing)
            self.assertCountEqual([item["status"] for item in race], ["received", "denied"])
            i = next(i for i, item in enumerate(race) if item["status"] == "received")
            self.assertEqual(receipt(race[i]), competing[i]["text"])
            self.assertEqual(trial.version(), before + 2)

            independent = [dict(row, id=f"unique-{i}") for i, row in enumerate(competing)]
            result = pair("capture", *independent)
            self.assertEqual([item["status"] for item in result], ["received"] * 2)
            self.assertEqual([receipt(item) for item in result], [item["text"] for item in independent])
            self.assertEqual(trial.version(), before + 4)

            trial.publish({"id": "start-task", "op": "task", "data": {"task": "publish", "phase": "active",
                           "previous": None, "reason": "start synthetic test", "goal": "check publish"}})
            plan = {"goal": "check publish", "next": "first checkpoint", "pointers": "fixture",
                    "ruled_out": "production", "constraints": "no source edits"}
            first = call("handoff", {**TASK, "content": plan})
            self.assertEqual(first["status"], "ready")
            candidates = [dict(plan, next=value) for value in ("verify blue label", "verify amber label")]
            race = pair("handoff", *[{**TASK, "previous": first["version"], "content": item}
                                      for item in candidates])
            self.assertCountEqual([item["status"] for item in race], ["ready", "denied"])
            i = next(i for i, item in enumerate(race) if item["status"] == "ready")
            after = call("handoff", TASK)
            self.assertEqual(after, race[i])
            self.assertEqual(after["content"], candidates[i])
            self.assertNotEqual(first["version"], after["version"])
            self.assertEqual(trial.version(), before + 5)
            self.assertEqual(marker.read_bytes(), original)
