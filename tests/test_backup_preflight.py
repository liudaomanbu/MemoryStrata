"""Ordinary offline checks, using only generated ledgers in temporary directories."""
from hashlib import sha256
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.recovery import Kit
from memorystrata.workspace import Workspace, default_config

ROOT = Path(__file__).resolve().parents[1]


def files(path):
    return {p.relative_to(path): sha256(p.read_bytes()).digest()
            for p in path.rglob("*") if p.is_file()}


@unittest.skipUnless(which("git"), "Git required")
class BackupPreflightTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.programs = TemporaryDirectory()
        cls.addClassCleanup(cls.programs.cleanup)
        cls.app = Path(cls.programs.name)/"memorystrata.pyz"
        subprocess.run([sys.executable, str(ROOT/"tools"/"build_zipapp.py"), str(cls.app)], check=True)

    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.tmp/"source"
        self.archive = self.tmp/"backup"
        self.kit = self.tmp/"independent"
        self.dest = self.tmp/"restored"

    def cmd(self, *args, data=None, ok=True):
        run = subprocess.run([sys.executable, "-I", str(self.app), "project", *map(str, args)],
                             cwd=self.tmp, capture_output=True,
                             input=json.dumps(data).encode() if data is not None else None)
        if ok:
            self.assertEqual(run.returncode, 0, run.stderr.decode())
            return json.loads(run.stdout)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(run.stdout, b"")
        return run.stderr.decode()

    def admin(self, action, *, home=None, ok=True, **data):
        return self.cmd("admin", "--home", home or self.home,
                        data={"action": action, **data}, ok=ok)

    def prepare_backup(self):
        self.cmd("init", "--home", self.home)
        self.admin("kit", path=str(self.kit))
        self.admin("backup", kit=str(self.kit), destination=str(self.archive))

    def verify(self, *, archive=None, kit=None, ok=True):
        result = self.cmd("verify-backup", "--archive", archive or self.archive,
                          "--kit", kit or self.kit, ok=ok)
        if not ok:
            self.assertEqual(result.strip(), "memorystrata: backup preflight failed")
        return result

    def test_packaged_offline_then_independent_paused_restore(self):
        self.cmd("init", "--home", self.home)
        day = "2020-06-01"
        anchor = "fixture-choice"
        self.cmd("send", "--home", self.home, data={
            "action":"suggest", "id":"seed-field", "anchor":anchor, "day":day,
            "text":"Synthetic color choice.", "value":"blue"})
        view = self.admin("review", anchor=anchor, when=day)
        self.admin("decide", anchor=anchor, when=day, ticket=view["ticket"],
                   choose=view["claims"][0]["id"], reason="Checked synthetic choice.")
        capture = dict(anchor="draft-field", source="Synthetic excerpt only.",
                       value="Synthetic draft.", rationale="Separate human review.")
        self.admin("owner-intake-capture", id="pending-one", **capture)
        old = self.admin("owner-intake-view", receipt="pending-one")
        basis = self.admin("owner-intake-prepare", anchor=capture["anchor"], when=day)["basis"]
        self.admin("kit", path=str(self.kit))
        saved = self.admin("backup", kit=str(self.kit), destination=str(self.archive))
        # Freeze the origin and remove its original address before any offline call.
        self.admin("pause", policy=self.admin("config")["policy"])
        detached = self.tmp/"frozen"
        self.home.rename(detached)
        before = files(self.tmp)
        chk = self.verify()
        self.assertEqual(chk, {"status":"preflight_ok", "counts": saved["counts"]})
        self.assertFalse(self.dest.exists())
        self.assertEqual(files(self.tmp), before)
        restored = self.cmd("restore", "--home", self.dest, "--archive", self.archive, "--kit", self.kit)
        self.assertEqual(restored["status"], "verified_paused")
        config = self.admin("config", home=self.dest)
        self.assertTrue(config["paused"])
        self.admin("resume", home=self.dest, policy=config["policy"])
        self.assertEqual(self.admin("owner-intake-prepare", home=self.dest,
                                    anchor=anchor, when=day)["field"]["value"], "blue")
        new = self.admin("owner-intake-view", home=self.dest, receipt="pending-one")
        self.assertEqual(old["source"], new["source"])
        self.assertNotEqual(old["ticket"], new["ticket"])
        req = dict(receipt="pending-one", choice="nominate", reason="Checked the synthetic source anew.")
        self.admin("owner-intake-review", home=self.dest, ticket=old["ticket"], ok=False, **req)
        self.admin("owner-intake-capture", home=self.dest, id="duplicate-test", basis=basis,
                   ok=False, **capture)
        self.assertEqual(len(self.admin("owner-intake-list", home=self.dest)["receipts"]), 1)
        self.assertEqual(self.admin("owner-intake-review", home=self.dest, ticket=new["ticket"],
                                    **req)["status"], "reviewed")
        self.assertEqual(self.admin("owner-intake-review", home=self.dest, ticket=new["ticket"],
                                    **req)["status"], "already_reviewed")
        self.assertEqual(self.admin("owner-intake-list", home=self.dest)["receipts"], [])

    def test_preflight_is_not_a_restore_permit(self):
        self.prepare_backup()
        self.verify()
        pristine = (self.archive/"policy.bundle").read_bytes()
        (self.archive/"policy.bundle").write_bytes(b"synthetic replacement")
        self.verify(ok=False)
        self.cmd("restore", "--home", self.dest, "--kit", self.kit, "--archive", self.archive, ok=False)
        self.assertFalse(self.dest.exists())
        (self.archive/"policy.bundle").write_bytes(pristine)
        self.verify()
        fresh = self.tmp/"next"
        self.admin("backup", kit=str(self.kit), destination=str(fresh))
        self.verify(ok=False)
        self.cmd("restore", "--home", self.dest, "--kit", self.kit, "--archive", self.archive, ok=False)
        self.assertFalse(self.dest.exists())
        self.verify(archive=fresh)

    def test_missing_member_wrong_kit_and_overlapping_paths(self):
        self.prepare_backup()
        sibling = Workspace.create(self.tmp/"sibling", default_config("project"))
        wrong = Kit.create(self.tmp/"other-kit", sibling)
        self.verify(kit=wrong.path, ok=False)
        for path in (self.kit, self.kit/"nested", self.tmp):
            self.verify(archive=path, ok=False)
        (self.archive/"private.bundle").unlink()
        self.verify(ok=False)
        self.verify(kit=self.tmp/"absent", ok=False)

    def test_revoked_kit_and_out_of_scope_partitions(self):
        self.prepare_backup()
        original = Workspace(self.home)
        paused = original.change(paused=True)
        kit = Kit(self.kit)
        plan = kit.plan(paused, ["project"], self.tmp/"other")
        kit.isolate(paused, ["project"], self.tmp/"other", plan["approve"])
        self.verify(ok=False)
        cfg = default_config("project")
        cfg["levels"] = ["public", "private"]
        multi = Workspace.create(self.tmp/"multi", cfg)
        other = Kit.create(self.tmp/"multi-kit", multi)
        other.backup(multi, self.tmp/"multi-backup")
        self.verify(kit=other.path, archive=self.tmp/"multi-backup", ok=False)


if __name__ == "__main__":
    unittest.main()
