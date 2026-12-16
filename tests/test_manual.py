"""Fixture tests for Markdown edits against a separate published authority."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
import json
import subprocess
import sys
import unittest

from memorystrata import demo, git_bridge, manual
from memorystrata.ledger import Invalid, Reuse, Stale, attachment, package, replay, unpackage
from memorystrata.storage import from_operations
from memorystrata.wire import decode


@unittest.skipUnless(which("git"), "the optional Markdown workbench needs Git")
class ManualWorkbench(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = manual.init_lab(self.root)
        self.desk = self.root / "draft"
        manual.stage(self.repo, self.desk, record_id="b", scope="launch", published_at=demo.moment(11))

    def pinned(self):
        return git_bridge.pinned_git(self.repo)

    def review(self, desk=None):
        return manual.review(self.repo, desk or self.desk, scope="launch")

    def publish(self, desk=None, token=None):
        return manual.apply(
            self.repo, desk or self.desk, scope="launch",
            approve=token or self.review(desk)["approval_sha256"],
        )

    def edit(self, value="B-corrected", *, body=None, reviewed=None, desk=None):
        d = desk or self.desk
        _, _, checked, old, _ = manual._draft(d)
        raw = manual._markdown(value, reviewed if reviewed is not None else checked,
                               body if body is not None else old + "\nManual review.\n")
        (d / "draft.md").write_bytes(raw)
        return raw

    def test_body_edit_stays_draft_then_preserves_two_time_axes_and_original(self):
        initial = self.pinned()
        body = "Synthetic body with CRLF\r\n\r\n---\n保留空格  \n"
        raw = self.edit(body=body)
        path = self.root / "renamed-workspace"
        self.desk.rename(path)
        self.assertEqual(self.pinned(),initial)
        p = self.review(path)
        self.assertEqual((p["old_value"],p["new_value"],p["valid_from"]),("B","B-corrected",demo.day(5)))
        self.assertEqual(self.pinned(),initial)
        ack = self.publish(path,p["approval_sha256"])
        self.assertEqual((ack["intake_receipt"]["version"],ack["publication_receipt"]["version"]),(4,5))
        s = unpackage(self.pinned()[1])
        def view(v):
            return replay(s,version=v).query(**demo.OPTIONS,valid_at=demo.day(6))
        self.assertEqual(view(3)["value"],"B")
        self.assertEqual(view(4)["status"],"pending")
        self.assertEqual(view(5)["value"],"B-corrected")
        early = manual.query(self.repo,**demo.OPTIONS,valid_at=demo.day(6),known_at=demo.moment(6))
        self.assertEqual(early["value"],"A")
        a = replay(s,version=5)
        old, new = a.records["b",1], a.records["b",2]
        self.assertEqual(old["value"],"B")
        self.assertEqual(old["confidence"],0.17)
        self.assertIsNone(new["confidence"])
        self.assertEqual(new["extensions"],old["extensions"])
        self.assertEqual(new["created_at"],old["created_at"])
        self.assertEqual(new["body"],body)
        source = a.sources[new["evidence"][0]["source"]]
        proof = decode(attachment(source))
        import base64
        self.assertEqual(base64.b64decode(proof["markdown_base64"]), raw)
        self.assertIn("r-b",a.decisions[new["decision"]]["reviewed"])
        after = self.pinned()
        repeated = self.publish(path,p["approval_sha256"])
        self.assertTrue(repeated["replayed"])
        self.assertEqual(repeated["publication_receipt"],ack["publication_receipt"])
        self.assertEqual(self.pinned(),after)

    def test_validation_and_failed_confirmation_leave_ref_unchanged(self):
        before = self.pinned()
        raw = self.edit()
        for bad in (raw+b"\n<<<<<<< HEAD\n", raw.replace(b'"value":', b'"scope":"console","value":',1),
                    raw.replace(b'"r-b"',b'"wrong-receipt"',1)):
            (self.desk/"draft.md").write_bytes(bad)
            with self.assertRaises(Invalid):
                self.review()
            self.assertEqual(self.pinned(),before)
        (self.desk/"draft.md").write_bytes(raw)
        with self.assertRaisesRegex(Invalid, "operator scope"):
            manual.review(self.repo,self.desk,scope="elsewhere")
        p = self.review()
        with self.assertRaisesRegex(Invalid,"approval does not match"):
            self.publish(token="0"*64)
        (self.desk/"draft.md").write_bytes(raw+b"changed after review\n")
        with self.assertRaisesRegex(Invalid,"approval does not match"):
            self.publish(token=p["approval_sha256"])
        self.assertEqual(self.pinned(),before)

    def test_held_out_repo_requires_interlock_and_wrong_base_rejected(self):
        s = from_operations(demo.fixture()[:3])
        non_lab = self.root/"stock.git"
        git_bridge.import_git(non_lab,package(s))
        with self.assertRaises(Invalid):
            manual.stage(non_lab,self.root/"other",record_id="b",scope="launch",published_at=demo.moment(11))
        raw = self.edit()
        descriptor = self.desk/"review.json"
        meta = json.loads(descriptor.read_bytes())
        meta["base_receipt"] = "0"*64
        descriptor.write_text(json.dumps(meta),encoding="utf-8")
        with self.assertRaisesRegex(Invalid,"different publication"):
            self.review()
        self.assertEqual((self.desk/"draft.md").read_bytes(),raw)

    def test_editable_files_cannot_be_staged_in_the_published_store(self):
        nested = self.repo/"work"
        baseline = self.pinned()
        with self.assertRaisesRegex(Invalid,"outside the published"):
            manual.stage(self.repo,nested,record_id="b",scope="launch",published_at=demo.moment(11))
        self.assertFalse(nested.exists())
        self.assertEqual(self.pinned(),baseline)

    def test_stale_base_and_same_operation_with_new_payload_fail(self):
        other = self.root/"other"
        manual.stage(self.repo,other,record_id="b",scope="launch",published_at=demo.moment(11))
        self.edit("other-answer",desk=other)
        self.edit()
        p = self.review()
        self.publish(token=p["approval_sha256"])
        after = self.pinned()
        with self.assertRaises(Stale):
            self.review(other)
        self.edit("changed-retry")
        with self.assertRaises(Reuse):
            self.publish(token=p["approval_sha256"])
        self.assertEqual(self.pinned(),after)

    def test_racing_writers_do_not_publish_torn_versions(self):
        other = self.root/"other"
        manual.stage(self.repo,other,record_id="b",scope="launch",published_at=demo.moment(11))
        self.edit("first")
        self.edit("second",desk=other)
        a,b = self.review()["approval_sha256"],self.review(other)["approval_sha256"]
        barrier = Barrier(2)
        real = git_bridge._publish_git

        def synchronize(*args):
            barrier.wait(timeout=15)
            return real(*args)

        def submit(job):
            desk, token = job
            try:
                return self.publish(desk,token)
            except Invalid:
                return None

        with patch("memorystrata.manual.git_bridge._publish_git",side_effect=synchronize):
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(submit,[(self.desk,a),(other,b)]))
        self.assertEqual(sum(x is not None for x in outcomes),1)
        s = unpackage(self.pinned()[1])
        self.assertEqual(len(s["history"]),5)
        self.assertIn(replay(s).query(**demo.OPTIONS,valid_at=demo.day(6))["value"],{"first","second"})

    def test_interruption_before_ref_update_does_not_publish_a_half_edit(self):
        self.edit()
        approval = self.review()["approval_sha256"]
        before = self.pinned()
        real = git_bridge._git

        def fail_update(path,*args,**opts):
            if args[0]=="update-ref":
                raise Invalid("simulated exit before the ref update")
            return real(path,*args,**opts)

        with patch("memorystrata.manual.git_bridge._git",side_effect=fail_update):
            with self.assertRaisesRegex(Invalid,"before the ref update"):
                self.publish(token=approval)
        self.assertEqual(self.pinned(),before)
        self.assertEqual(self.publish(token=approval)["publication_receipt"]["version"],5)

    def test_restoring_old_value_is_another_correction_not_a_ref_rollback(self):
        self.edit()
        ack = self.publish()
        self.assertEqual(ack["publication_receipt"]["version"],5)
        s = unpackage(self.pinned()[1])
        original = replay(s,version=3).records["b",1]
        other = self.root/"revert-by-edit"
        manual.stage(self.repo,other,record_id="b",scope="launch",published_at=demo.moment(12))
        self.edit(original["value"],body=original["body"],desk=other)
        rev = self.publish(other)
        self.assertEqual(rev["publication_receipt"]["version"],7)
        at = {**demo.OPTIONS,"valid_at":demo.day(6)}
        self.assertEqual(manual.query(self.repo,**at,version=5)["value"],"B-corrected")
        self.assertEqual(manual.query(self.repo,**at)["value"],"B")

    def test_cli_draft_and_confirmation(self):
        root = self.root/"cli"
        cmd = [sys.executable,"-B","-m","memorystrata","manual"]
        result = subprocess.run(cmd+["demo","--out",str(root)],capture_output=True,check=True,timeout=45)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["receipt_versions"],[4,5])
        self.assertTrue(answer["same_retry_returned_original_receipts"])
        self.assertTrue((root/"published.git").is_dir())
        self.assertTrue((root/"editable"/"draft.md").is_file())


if __name__ == "__main__":
    unittest.main()
