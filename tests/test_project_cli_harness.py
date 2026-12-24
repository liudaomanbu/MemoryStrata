"""Synthetic installed CLI handoff and revalidation, not external host installation."""
import json
from pathlib import Path
from shutil import which
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest

from memorystrata.adapters import RENDERERS
from memorystrata.workspace import Workspace, default_config
from tools.accept_cross_harness import Trial, build, event, session, TASK
from tools.accept_project import LATE


NOTE = {"goal": "Check a synthetic choice", "next": "Review ordinary fixture",
        "ruled_out": "Keep the prior comparison", "constraints": "Isolated data",
        "pointers": "Synthetic checkpoint only"}
FLAGS = ["--task", TASK["task"], "--level", "private"]


def fingerprint(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@unittest.skipUnless(which("git"), "Git required")
class UnifiedCLI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.program = self.root/"memorystrata.pyz"
        build(self.program)
        self.t = Trial(self.root, self.program)
        self.t.command("init")
        (self.t.work/".synthetic").mkdir()
        (self.t.work/".synthetic"/"config.json").write_bytes(b"{}")
        self.before = fingerprint(self.t.work)
        self.addCleanup(lambda: self.assertEqual(fingerprint(self.t.work), self.before))

    def begin(self):
        self.t.publish(event("begin", "active", goal="Compare synthetic tiles", requirements={}))

    def config(self, name, *extra, data=b""):
        return sp.run(self.t.args("connect")+["--format",name,*extra], input=data,
                      cwd=self.t.work, capture_output=True, timeout=60)

    def test_seven_formats_share_literal_ordinary_setup(self):
        before = fingerprint(self.t.home)
        expected = self.t.args("mcp")
        for name in RENDERERS:
            with self.subTest(name=name):
                result = self.config(name)
                self.assertEqual(result.returncode, 0)
                if name == "codex":
                    setup = tomllib.loads(result.stdout.decode("utf-8"))["mcp_servers"]
                else:
                    setup = json.loads(result.stdout)["mcpServers"]
                entry = setup["memorystrata"]
                self.assertTrue(Path(entry["command"]).samefile(expected[0]))
                self.assertEqual(entry["args"], expected[1:])
                if name == "claude-code":
                    self.assertEqual(entry["type"], "stdio")
        hooks = self.config("hooks","--root",str(self.t.work))
        self.assertEqual(hooks.returncode, 0)
        self.assertIn("SessionStart", json.loads(hooks.stdout)["hooks"])
        self.assertEqual(fingerprint(self.t.home), before)

    def test_variable_paths_and_unsupported_formats_refused(self):
        # All paths are ordinary synthetic local directories; none are expanded.
        variable = self.root/"${synthetic}"/"vault"
        variable.parent.mkdir()
        Workspace.create(variable, default_config("sample"))
        before = fingerprint(variable)
        for name in (*RENDERERS, "hooks"):
            extra = ["--root", str(self.t.work)] if name == "hooks" else []
            with self.subTest(name=name):
                result = self.config(name, "--home", str(variable), *extra)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(result.stdout)
        badroot = self.root/"${project}"
        badroot.mkdir()
        self.assertNotEqual(self.config("hooks", "--root", str(badroot)).returncode, 0)
        self.assertNotEqual(self.config("unsupported").returncode, 0)
        self.assertEqual(fingerprint(variable), before)
        self.assertEqual(list(badroot.iterdir()), [])

    def test_handoff_exact_versioned_and_explicit_write(self):
        self.begin()
        self.assertEqual(self.t.command("handoff", None, *FLAGS), {"status":"absent"})
        first = self.t.command("handoff", NOTE, *FLAGS, "--write")
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["content"], NOTE)
        self.assertEqual(self.t.command("handoff", None, *FLAGS), first)
        changed = {**NOTE, "next": "Continue the fixture independently"}
        second = self.t.command("handoff", changed, *FLAGS, "--write", "--previous",first["version"])
        self.assertEqual(second["status"], "ready")
        self.assertEqual(second["content"], changed)
        self.assertNotEqual(second["version"], first["version"])
        before = fingerprint(self.t.home)
        self.assertEqual(self.t.command("handoff", NOTE, *FLAGS, "--write", "--previous",first["version"]),
                         {"status":"denied"})
        self.assertEqual(self.t.command("handoff", None, "--task", "absent","--level","private"),
                         {"status":"denied"})
        self.t.command("handoff", None, *FLAGS, "--previous", second["version"], fails=True)
        malformed = sp.run(self.t.args("handoff")+FLAGS+["--write","--previous",second["version"]],
                           input=b"null",cwd=self.t.work,capture_output=True,timeout=60)
        self.assertNotEqual(malformed.returncode, 0)
        self.assertFalse(malformed.stdout)
        self.assertEqual(self.t.command("handoff", None, *FLAGS), second)
        self.assertEqual(fingerprint(self.t.home), before)
        self.t.publish(event("finish", "completed", "begin", confirm=True))
        self.assertEqual(self.t.command("handoff", None, *FLAGS), {"status":"denied"})

    def test_revalidate_reload_is_not_old_session_refresh(self):
        self.begin()
        self.t.publish({"id":"neighbor", "op":"task","data":{"task":"other-task","phase":"active",
                        "reason":"Independent synthetic task","previous":None,"goal":"Compare other tile",
                        "requirements":{}}})
        before = fingerprint(self.t.home)
        with session(self.t.args("mcp"), self.t.work, "ordinary-fixture") as client:
            first = client("start", day=LATE, task=TASK["task"], task_mode="exact")
            self.assertEqual(first["status"],"selected")
            self.assertEqual(client("refresh", day=LATE, snapshot=first["snapshot"]),{"status":"ready"})
            self.assertEqual(self.t.command("revalidate",None,"--day",LATE,"--snapshot",first["snapshot"]),
                             {"status":"pending"})
            result = self.t.command("revalidate",None,"--day",LATE,"--task",TASK["task"])
            self.assertEqual(result["status"],"reloaded")
            self.assertEqual([row["task"] for row in result["tasks"]],[TASK["task"]])
            self.assertNotIn("snapshot",result)
            self.assertNotIn("pin",result)
            self.assertEqual(self.t.command("revalidate",None,"--day",LATE,"--task","unknown"),{"status":"pending"})
            self.assertEqual(fingerprint(self.t.home),before)
            self.assertEqual(self.t.command("handoff",NOTE,*FLAGS,"--write")["status"],"ready")
            self.assertEqual(client("refresh",day=LATE,snapshot=first["snapshot"]),{"status":"pending"})

    def test_mixed_public_private_refuses_short_read_write_and_refresh(self):
        # No sensitive materials are used. Two ordinary partitions are
        # sufficient to require a session that can retain its own boundary.
        cfg = default_config("sample")
        cfg["levels"] = ["public", "private"]
        cfg["scopes"]["sample"] = "public"
        mixed = self.root/"mixed-fixture"
        w = Workspace.create(mixed, cfg)
        task = event("public-begin", "active", goal="Compare ordinary tile", requirements={})
        w.owner("public", [{**task, "scope": "sample", "at": "2020-04-01T01:00:00Z"}], expected=0)
        args = ["--home", str(mixed)]
        public = ["--task", TASK["task"], "--level", "public"]
        before = fingerprint(mixed)
        # All new one-shot paths fail closed without reading or writing a
        # checkpoint or disclosing the navigation slice.
        for verb, request, options in (
                ("handoff", None, public),
                ("handoff", NOTE, [*public, "--write"]),
                ("revalidate", None, ["--day", LATE]),
                ("revalidate", None, ["--day", LATE, "--task", TASK["task"]]),
                ("revalidate", None, ["--day", LATE, "--snapshot", "unavailable"])):
            with self.subTest(verb=verb,options=options):
                self.t.command(verb, request, *args, *options, fails=True)
                self.assertEqual(fingerprint(mixed), before)
        # Existing stateful protocol still handles ordinary authorized reads;
        # it retains its own checks and is not replaced by a one-shot route.
        with session(self.t.args("mcp")+args, self.t.work, "mixed-ordinary") as client:
            start = client("start", day=LATE, task=TASK["task"],task_mode="exact")
            self.assertEqual(start["status"], "selected")
            self.assertEqual(client("refresh",day=LATE,snapshot=start["snapshot"]),
                             {"status":"ready"})
            self.assertEqual(client("handoff",task=TASK["task"],level="public"),{"status":"absent"})
        self.assertEqual(self.t.command("send", {"action":"handoff","task":TASK["task"],"level":"public"},
                                        *args),{"status":"absent"})
        self.assertEqual(fingerprint(mixed), before)

    def test_single_public_retains_ordinary_new_commands(self):
        cfg = default_config("sample")
        cfg["levels"] = ["public"]
        cfg["scopes"]["sample"] = "public"
        ordinary = self.root/"public-fixture"
        w = Workspace.create(ordinary, cfg)
        task = event("ordinary-begin", "active", goal="Compare ordinary tile", requirements={})
        w.owner("public", [{**task, "scope": "sample", "at": "2020-04-01T01:00:00Z"}], expected=0)
        args = ["--home", str(ordinary)]
        public = ["--task", TASK["task"], "--level", "public"]
        self.assertEqual(self.t.command("handoff", None, *args, *public), {"status":"absent"})
        created = self.t.command("handoff", NOTE, *args, *public,"--write")
        self.assertEqual(created["status"], "ready")
        before = fingerprint(ordinary)
        self.assertEqual(self.t.command("handoff", None, *args, *public), created)
        self.assertEqual(self.t.command("revalidate", None, *args,"--day",LATE,
                                        "--task",TASK["task"])["status"], "reloaded")
        self.assertEqual(fingerprint(ordinary), before)

    def test_protected_workspace_and_high_profile_refuse_new_one_shot_commands(self):
        # A synthetic inventory only: do not mount or read any protected content.
        from dataclasses import replace, asdict
        from memorystrata.access import Profile
        cfg = default_config("sample")
        cfg["levels"] += ["sensitive"]
        cfg["admitted"] = True
        cfg["profiles"]["high"] = asdict(replace(Profile("local","fixture","local",("sample",)),
            clearance="sensitive", model_limit="sensitive", environment_limit="sensitive"))
        cfg["profiles"]["high"]["scopes"] = ["sample"]
        protected = self.root/"protected-fixture"
        Workspace.create(protected, cfg)
        before = fingerprint(protected)
        for profile in ("local","high"):
            base = ["--home",str(protected),"--profile",profile]
            for verb, args in (("handoff",FLAGS),("revalidate",["--day",LATE])):
                with self.subTest(profile=profile,verb=verb):
                    self.t.command(verb,None,*args,*base,fails=True)
        self.assertEqual(fingerprint(protected),before)

        # Keep the profile-ceiling test independent from the mixed inventory.
        single = self.root/"ordinary-high-profile-fixture"
        cfg["levels"] = ["private"]
        Workspace.create(single, cfg)
        before = fingerprint(single)
        base = ["--home",str(single),"--profile","high"]
        self.t.command("handoff",None,*FLAGS,*base,fails=True)
        self.t.command("revalidate",None,"--day",LATE,*base,fails=True)
        self.assertEqual(fingerprint(single), before)


if __name__ == "__main__":
    unittest.main()
