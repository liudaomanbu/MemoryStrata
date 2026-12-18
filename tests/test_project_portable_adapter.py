"""Fictional portability proof, not a second project-storage backend."""
from base64 import b64encode
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata import authority, storage
from memorystrata.git_bridge import pinned_git
from memorystrata.journal import Journal, read_snapshot
from memorystrata.wire import sha
from test_journal import DAY, event, moment, receipt, review


@unittest.skipUnless(which("git"), "portable project test requires Git")
class ProjectPortableAdapter(unittest.TestCase):
    def test_project_roundtrip_preserves_publication_time_approval_and_protected_original(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            private = Journal.create(root/"private.git")
            sensitive = Journal.create(root/"sensitive.git", "sensitive")
            earlier, later = DAY+"T09:00:00Z", DAY+"T09:00:01Z"
            early_rows = receipt("early", "原先路径 β", when=earlier)
            early_rows += [review("early", ["early"], uid="owner-early", when=earlier)]
            other = receipt("another", "separately scoped", anchor="other.channel")
            other += [review("another", ["another"], uid="owner-other", anchor="other.channel")]
            private.commit(early_rows + [{**e,"scope":"other"} for e in other])
            late_rows = receipt("late", "更正后的路径 β", when=later, day=3)
            late_rows += [review("late", ["late"], uid="owner-late", when=later, day=3)]
            private.commit(late_rows + [
                event("open", "capture", day=3, origin="fixture", edition="v1",
                      text="This independent item is still ambiguous.", targets=["unresolved"]),
                event("gap", "assess", day=3, receipt="open", outcome="degraded",
                      reason="not enough context", retry="after verified context", claims=[]),
            ])

            attachment = b"%PDF-1.4\nsynthetic fixture only\n%%EOF\n"
            marker = "Protected fictional transcript only."
            sensitive.commit([event("only-sensitive", "capture", origin="inspected", edition="v1",
                                    text=marker, targets=["protected.file"], authority=True,
                                    attachment={"sha256":sha(attachment),
                                                "bytes":b64encode(attachment).decode("ascii")},
                                    media="application/pdf")])
            self.assertNotIn("only-sensitive", private.read().raw)

            for original in (private, sensitive):
                with self.subTest(partition=original.path.stem):
                    ref, full = pinned_git(original.path)
                    db = root/(original.path.stem+".scratch.sqlite")
                    restored = root/(original.path.stem+"-roundtrip.git")
                    storage.restore(db, full)
                    imported, _ = storage.load(db)
                    _, _, independent = read_snapshot(imported)
                    portable = storage.export(db)
                    self.assertEqual(portable, full)
                    authority.restore(restored, portable)
                    self.assertEqual(authority.export(restored), full)
                    self.assertEqual(pinned_git(original.path), (ref, full))
                    log = Journal(restored)
                    replay = log.read()
                    self.assertEqual(replay.events, independent.events)
                    self.assertEqual(replay.cards, independent.cards)
                    self.assertEqual(replay.raw, original.read().raw)
                    if original is private:
                        self.assertEqual(replay.query("unit", "channel", earlier)["value"], "原先路径 β")
                        self.assertEqual(replay.query("unit", "channel", later)["value"], "更正后的路径 β")
                        self.assertEqual(log.read(known_at=moment(2)).query("unit", "channel", later)["value"],
                                         "原先路径 β")
                        self.assertEqual(replay.query("unit", "unresolved", later)["status"], "pending")
                        self.assertEqual(replay.query("other", "other.channel", DAY)["value"], "separately scoped")
                        self.assertEqual(replay.query("unit", "other.channel", DAY)["status"], "absent")
                    else:
                        old = replay.raw["only-sensitive"]["attachment"]
                        self.assertEqual(old, {"sha256":sha(attachment),
                                               "bytes":b64encode(attachment).decode("ascii")})
                        self.assertNotIn("open", replay.raw)
