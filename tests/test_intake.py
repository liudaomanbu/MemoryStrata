"""Only synthetic documents; no renderer, network or OCR."""
from base64 import b64decode
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.intake import intake
from memorystrata.journal import parse, stable
from memorystrata.operator import operate
from memorystrata.tasks import status
from memorystrata.wire import Invalid, sha
from memorystrata.workspace import Workspace, default_config


DAY = "2020-05-02"


def two_pages():
    pages = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Count 2 /Kids [3 0 R 4 0 R] >>"]
    for page in (5, 6):
        pages.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents {page} 0 R "
                     "/Resources << /Font << /F1 7 0 R >> >> >>".encode())
    for title in ("Width 1.5 mm", "End of sample"):
        content = f"BT /F1 12 Tf 20 100 Td ({title}) Tj ET".encode()
        pages.append(b"<< /Length %d >>\nstream\n" % len(content)+content+b"\nendstream")
    pages.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    payload, offsets = b"%PDF-1.4\n", []
    for i, page in enumerate(pages, 1):
        offsets.append(len(payload))
        payload += b"%d 0 obj\n" % i+page+b"\nendobj\n"
    xref = len(payload)
    payload += b"xref\n0 8\n0000000000 65535 f \n"
    for offset in offsets:
        payload += b"%010d 00000 n \n" % offset
    return payload+b"trailer\n<< /Root 1 0 R /Size 8 >>\nstartxref\n%d\n%%%%EOF\n" % xref


def inspection(data):
    return {"inspected": True, "text": "Width 1.5 mm", "trace": "origin", "issued": "2020-05-03T00:00:00Z",
            "sha256": sha(data), "report": {"subject": "sample", "batch": "batch", "category": "metrics",
            "sampled": DAY, "locator": "sheet", "units": {"width": "mm"}, "pages": 2, "checked_pages": [1],
            "rows": {"width": {"page": 1, "location": "r1c2", "fragment": "Width 1.5 mm",
                               "label": "Width", "value": "1.5", "checked": True}}}}


@unittest.skipUnless(which("git"), "requires Git")
class Import(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"main", default_config("unit"))
        self.file = self.root/"selected.md"
        self.doc = self.root/"attachment.pdf"
        self.doc.write_bytes(two_pages())
        self.side = self.root/"checked.json"

    def protected(self):
        cfg = default_config("unit")
        cfg.update(levels=["sensitive"], scopes={"unit": "sensitive"}, admitted=True)
        return Workspace.create(self.root/"protected", cfg)

    def test_utf8_selection_checksum_and_retries(self):
        self.file.write_bytes("测试\r\n保留换行".encode())
        args = dict(path=self.file, external="article")
        preview = intake(self.w, "unit", **args)
        self.assertEqual(self.w.broker.stores["private"].read().version, 0)
        self.assertNotIn(b"selected.md", stable(preview))
        self.file.write_bytes(b"changed")
        with self.assertRaises(Invalid):
            intake(self.w, "unit", **args, approve=preview["approve"])
        self.file.write_bytes("测试\r\n保留换行".encode())
        args["approve"] = preview["approve"]
        a = intake(self.w, "unit", **args)
        self.assertEqual(intake(self.w, "unit", **args), a)
        b = self.w.broker.stores["private"].read()
        self.assertEqual(b.version, 1)
        self.assertEqual(b.raw[a["receipt"]]["text"].encode(), self.file.read_bytes())
        self.file.write_bytes(b"password: example-only")
        with self.assertRaises(Invalid):
            intake(self.w, "unit", path=self.file, external="other")

    def test_cli_preview_from_foreign_file(self):
        self.file.write_text("synthetic", encoding="utf-8")
        cmd = [sys.executable, "-B", "-m", "memorystrata", "project", "intake", "--home", self.w.root,
               "--scope", "unit", "--id", "one", "--file", self.file]
        plan = parse(subprocess.run(cmd, capture_output=True, check=True, timeout=40).stdout)
        res = subprocess.run(cmd+["--approve", plan["approve"]], capture_output=True, check=True, timeout=40)
        self.assertEqual(parse(res.stdout)["status"], "received")

    def test_reject_low_visibility_incomplete_and_bad_rows(self):
        with self.assertRaises(Invalid):
            intake(self.w, "unit", path=self.doc, external="doc")
        w = self.protected()
        self.assertEqual(intake(w, "unit", path=self.doc, external="doc")["status"], "inspection_required")
        for key, bad in (("page", 2), ("fragment", "Width 15 mm"), ("value", "15"), ("checked", False)):
            data = inspection(self.doc.read_bytes())
            data["report"]["rows"]["width"][key] = bad
            self.side.write_bytes(stable(data))
            with self.assertRaises(Invalid):
                intake(w, "unit", path=self.doc, external="doc", inspection=self.side)
        self.assertEqual(w.broker.stores["sensitive"].read().version, 0)

    def test_partial_does_not_finish_then_review_exact_supplement(self):
        w = self.protected()
        journal = w.broker.stores["sensitive"]

        def owner(action, **kw):
            return operate(w, "unit", dict(action=action, **kw))

        def submit(uid, phase, **kw):
            data = {"task": "check", "phase": phase, "reason": "fixture", **kw}
            return owner("submit", expected=journal.read().version, events=[{"id": uid, "op": "task", "data": data}])

        submit("begin", "awaiting_evidence", goal="verify sample", requirements={"width": "mm"},
               previous=None, match={"subject": "sample", "batch": "batch", "category": "metrics",
                                     "start": DAY, "end": DAY})
        for i in (1, 2):
            data = inspection(self.doc.read_bytes())
            data["report"]["checked_pages"] = list(range(1, i+1))
            self.side.write_bytes(stable(data))
            opts = dict(path=self.doc, external="doc", inspection=self.side, edition=f"v{i}")
            plan = intake(w, "unit", **opts)
            receipt = intake(w, "unit", **opts, approve=plan["approve"])
            self.assertEqual(receipt, intake(w, "unit", **opts, approve=plan["approve"]))
            slot = dict(anchor="width", when=DAY)
            ticket = owner("review", **slot)["ticket"]
            owner("decide", **slot, ticket=ticket, choose=receipt["claims"][0], reason="checked")
            current = status(journal.read(), "unit", "check", DAY)
            self.assertEqual(current["can_confirm"], i == 2)
            if i == 1:
                with self.assertRaises(Invalid):
                    submit("bad", "completed", previous="begin", confirm=True)
        submit("done", "completed", previous="begin", confirm=True)
        self.assertEqual(status(journal.read(), "unit", "check", DAY)["effective_phase"], "completed")

    def test_png_and_substitution(self):
        path = self.root/"attachment.png"
        image = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                          "+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        path.write_bytes(image)
        w = self.protected()
        data = inspection(image)
        data["report"]["pages"] = 1
        self.side.write_bytes(stable(data))
        opts = dict(path=path, external="image", inspection=self.side)
        preview = intake(w, "unit", **opts)
        data["report"]["subject"] = "another"
        self.side.write_bytes(stable(data))
        with self.assertRaises(Invalid):
            intake(w, "unit", **opts, approve=preview["approve"])
        path.write_bytes(image[:-3])
        with self.assertRaises(Invalid):
            intake(w, "unit", **opts)
