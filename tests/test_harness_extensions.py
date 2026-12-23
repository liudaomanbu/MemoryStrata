"""Installed, synthetic configuration/stdio and public callback contracts, not live hosts."""
import json
from pathlib import Path
from shutil import which
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.adapters import render
from memorystrata.hook import NOTICES, claude_template, normalize_hook
from memorystrata.lifecycle import Kind
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace
from tools.accept_cross_harness import Trial, build, launch, session


class Formats(unittest.TestCase):
    def test_literal_config_and_shells_have_no_access_fields(self):
        entry = {"command": "synthetic interpreter", "args": ["-I", "trial 工作.pyz", "project",
                 "mcp", "--home", "synthetic vault", "--scope", "sample"]}
        for name in ("t3-code", "orca"):
            with self.subTest(name=name):
                self.assertEqual(render(name, entry), {"mcpServers": {"memorystrata": entry}})
                for key in ("command", "args"):
                    changed = {**entry, key: "${EXAMPLE}" if key == "command" else [*entry[key], "${EXAMPLE}"]}
                    with self.assertRaises(Invalid):
                        render(name, changed)

    def test_notifications_are_public_and_never_start_or_end_owned_compaction(self):
        for name, state in (("Stop","completed"), ("StopFailure","failed"), ("Interrupt","interrupted")):
            event = normalize_hook("claude-code", {"hook_event_name":name, "session_id":"sample"})
            self.assertEqual((event.kind, event.terminal, event.operation_id), (Kind.TURN_END, state, None))
        for name in ("PreCompact","PostCompact"):
            event = normalize_hook("claude-code", {"hook_event_name":name, "session_id":"sample"})
            self.assertEqual((event.kind, event.operation_id), (Kind.COMPACTION_REMINDER, None))


@unittest.skipUnless(which("git"), "requires Git")
class Portable(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.program = self.root/"memorystrata.pyz"
        build(self.program)
        self.t = Trial(self.root, self.program)
        self.t.command("init")

    def test_rendered_configs_launch_two_ordinary_stdio_processes(self):
        for name in ("t3-code", "orca"):
            with self.subTest(name=name):
                argv = launch(self.t, name)
                self.assertEqual(argv[1:], self.t.args("mcp")[1:])
                with session(argv, self.t.work, name) as client:
                    self.assertEqual(client("read", anchor="sample", day="2030-02-01")["status"],"absent")
                self.t.command("connect", None, "--format", name, "--scope", "unadmitted", fails=True)
        self.assertEqual(self.t.version(), 0)
        self.assertEqual(list(self.t.work.iterdir()), [])

    def helper(self, selection="startup"):
        # Import the installed portable program, not a source checkout or a
        # system package. The helper only prints the selected launch template.
        code = ("import sys,json;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                "from memorystrata.hook import claude_template;"
                "print(json.dumps(claude_template(Path(sys.argv[2]),'sample',Path(sys.argv[1]),"
                "Path(sys.argv[3]),selection=sys.argv[4])))")
        res=sp.run([sys.executable,"-I","-c",code,str(self.program),str(self.t.home),
                    str(self.t.work),selection],capture_output=True,cwd=self.t.work,check=True,timeout=30)
        return json.loads(res.stdout)["hooks"]

    def emit(self, command, kind, **fields):
        event = {"hook_event_name":kind,"cwd":str(self.t.work),"session_id":"sample",
                 "transcript_path":"unused-synthetic-transcript","prompt_id":"550e8400-e29b-41d4-a716-446655440000",
                 **fields}
        proc = sp.run(command, shell=True, cwd=self.t.work, input=json.dumps(event).encode(),
                      capture_output=True, check=True, timeout=30)
        return json.loads(proc.stdout)

    def test_reviewed_modes_bind_the_opt_in_and_preserve_private_scope(self):
        startup = self.helper()
        self.assertEqual(set(startup), {"SessionStart"})
        command = startup["SessionStart"][0]["hooks"][0]["command"]
        self.assertIn("memory_start", self.emit(command,"SessionStart",source="startup")
                      ["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.emit(command,"UserPromptSubmit",prompt="memory: sample tile"),{})
        self.assertEqual(self.t.version(),0)
        templates=self.helper("selected-notices")
        self.assertEqual(set(templates), {"SessionStart","UserPromptSubmit",*NOTICES})
        selected=templates["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertNotEqual(command,selected)
        self.assertEqual(self.emit(selected,"UserPromptSubmit",prompt="ordinary example"),{})
        self.assertIn("systemMessage", self.emit(selected,"UserPromptSubmit",prompt="memory: sample tile",prompt_id=None))
        result=self.emit(selected,"UserPromptSubmit",prompt="memory: sample tile")
        self.assertIn("Receipt:",result["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.emit(selected,"UserPromptSubmit",prompt="memory: sample tile"),result)
        only_input=self.helper("selected")["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertEqual(self.emit(only_input,"UserPromptSubmit",prompt="memory: sample tile"),result)
        epochs=Workspace(self.t.home).context_epochs
        for event in NOTICES:
            self.assertEqual(self.emit(selected,event),{})
        self.assertEqual(Workspace(self.t.home).context_epochs,epochs)
        self.assertEqual(self.t.version(),1)
        self.assertEqual(list(self.t.work.iterdir()),[])

    def test_template_requires_ordinary_scope_and_approved_project_root(self):
        with self.assertRaises(Invalid):
            claude_template(self.t.home,"sample",self.program,self.t.home)
        current=self.t.admin("config")
        current["config"]["profiles"]["local"]["raw_access"]=True
        self.t.admin("configure",policy=current["policy"],config=current["config"])
        with self.assertRaises(Invalid):
            claude_template(self.t.home,"sample",self.program,self.t.work)
        for name in ("t3-code","orca"):
            self.t.command("connect",None,"--format",name,fails=True)
