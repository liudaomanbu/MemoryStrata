"""Synthetic opt-in project events; no host account, external model or live workspace."""
from copy import deepcopy
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata import git_bridge
from memorystrata.journal import Journal, reconstruct, stable
from memorystrata.ledger import package
from memorystrata.wire import Invalid


SCOPE = "sandbox"
AT = "2030-02-01T00:00:00Z"
DAY = "2030-02-01"
BODY = "Use the matte tile. Only when dry. Except after rain. Keep a second tile. Slow."
STATEMENT = {"receipt": "original", "fragment": "Use the matte tile."}
CONDITION = {"receipt": "original", "fragment": "Only when dry."}
EXCEPTION = {"receipt": "followup", "fragment": "Except after rain."}


def event(uid, op, data, scope=SCOPE, at=AT):
    return dict(id=uid, at=at, op=op, scope=scope, data=data)


def capture(rid, source, claims=(), scope=SCOPE):
    return [event(rid, "capture", dict(origin="sample", edition="one", text=source, targets=[]), scope),
            event("assess-"+rid, "assess", dict(receipt=rid, outcome="ok", claims=list(claims)), scope)]


def pattern(uid, pid, previous=None, *, patch=None, basis=STATEMENT, status="candidate", approved=None):
    data = dict(pattern=pid, previous=previous, patch={"statement": STATEMENT} if patch is None else patch,
                status=status, basis=basis)
    if approved is not None:
        data["decision"] = dict(actor="operator", reason="Checked complete synthetic evidence.",
                                snapshot=dict(pattern=pid, previous=previous, status=status,
                                              fields=approved, basis=basis))
    return event(uid, "pattern-revision", data)


def page(uid, name, *refs, previous=None, nav=()):
    return event(uid, "synthesis-revision", dict(page=name, previous=previous, upstream=list(refs),
                 body="Synthetic tile summary.", navigation=list(nav)))


def field(uid, kind):
    return dict(id=uid, anchor="tile-"+kind, when=DAY, fragment="Slow.", value="slow",
                grade="reported", kind=kind)


def legacy():
    claims = [field("claim-"+kind, kind) for kind in ("state", "event")]
    return capture("original", BODY, claims) + [
        event("verify-"+c["kind"], "review", dict(anchor=c["anchor"], when=DAY, reviewed=[c["id"]],
              choose=c["id"], actor="operator", reason="Verified synthetic field.")) for c in claims]


class PropositionContract(unittest.TestCase):
    def test_coexist_revision_and_original_only_full_reconstruction(self):
        from memorystrata.journal import attestation

        start = []
        for row in legacy():
            if row["op"] == "review":
                row["data"]["attestation"] = attestation(reconstruct("private", start)[2], row, "private")
            start.append(row)
        base, _, before = reconstruct("private", start)
        rows = start + [pattern("one-r1", "one"),
                        pattern("two-r1", "two", patch={"statement": {"receipt": "original",
                                                             "fragment": "Keep a second tile."}})]
        rows += capture("followup", "Except after rain.")
        rows += [pattern("one-r2", "one", "one-r1", patch={"conditions": [CONDITION]}),
                 pattern("one-r3", "one", "one-r2", patch={"exceptions": [EXCEPTION]}, basis=EXCEPTION)]
        fields = dict(statement=STATEMENT, conditions=[CONDITION], exceptions=[EXCEPTION])
        rows += [pattern("one-r4", "one", "one-r3", patch={}, basis=EXCEPTION,
                         status="accepted", approved=fields)]
        snap, _, book = reconstruct("private", rows)
        self.assertEqual([r["revision"] for r in book.patterns[SCOPE, "one"]],
                         ["one-r1", "one-r2", "one-r3", "one-r4"])
        self.assertEqual(book.patterns[SCOPE, "one"][-1]["fields"], fields)
        self.assertFalse(book.patterns[SCOPE, "one"][0]["fields"]["exceptions"])
        self.assertEqual(book.patterns[SCOPE, "two"][-1]["status"], "candidate")
        self.assertEqual(book.cards, before.cards)
        self.assertEqual(book.query(SCOPE, "tile-state", DAY)["value"], "slow")
        again, _, rebuilt = reconstruct("private", deepcopy(rows))
        self.assertEqual(package(snap), package(again))
        self.assertEqual(book.patterns, rebuilt.patterns)
        self.assertEqual(snap["history"][:len(start)], base["history"])
        for bad in (pattern("stale", "one", "one-r1", patch={}, status="retracted"),
                    pattern("unreviewed", "one", "one-r4", patch={}, status="candidate"),
                    pattern("partial", "one", "one-r4", patch={}, status="candidate", approved={}),
                    pattern("invented", "new", patch={"statement": {"receipt":"original","fragment":"not there"}})):
            with self.subTest(bad=bad["id"]), self.assertRaises(Invalid):
                reconstruct("private", rows+[bad])
        rows += [pattern("one-r5", "one", "one-r4", patch={}, status="candidate", approved=fields),
                 pattern("one-r6", "one", "one-r5", patch={}, status="retracted", approved=fields)]
        _, _, book = reconstruct("private", rows)
        self.assertEqual([r["status"] for r in book.patterns[SCOPE,"one"]][-3:],
                         ["accepted","candidate","retracted"])
        self.assertEqual(book.cards, before.cards)
        self.assertEqual(book.patterns[SCOPE, "two"][-1]["revision"], "two-r1")

    @unittest.skipUnless(which("git"), "requires Git authority")
    def test_anti_echo_and_atomic_denial_on_git_ref(self):
        with TemporaryDirectory() as tmp:
            j = Journal.create(Path(tmp)/"scope.git")
            fields = dict(statement=STATEMENT, conditions=[], exceptions=[])
            j.commit(legacy()+[pattern("first", "rule", status="accepted", approved=fields)])
            refs = [dict(kind="source", id="original"), dict(kind="event", id="claim-event"),
                    dict(kind="state", id="claim-state"), dict(kind="pattern", id="rule", revision="first")]
            j.commit([page("left-v1","left",*refs), page("right-v1","right",*refs,nav=["left"]),
                      page("left-v2","left",*refs,previous="left-v1",nav=["right"])])
            self.assertEqual(j.read().synthesis_view(SCOPE,"left")["page"]["navigation"], ["right"])
            prior, snapshot = git_bridge.pinned_snapshot(j.path)
            for ref in (dict(kind="composite",id="left"), dict(kind="source",id="left-v2"),
                        dict(kind="event",id="left-v2"), dict(kind="pattern",id="rule",revision="left-v2")):
                with self.subTest(ref=ref), self.assertRaises(Invalid):
                    j.commit([page("should-not-publish","other",*refs),
                              page("unsupported","new-page",ref)])
                self.assertEqual(git_bridge.pinned_snapshot(j.path), (prior,snapshot))
            j.commit([pattern("demoted","rule","first",status="candidate",patch={},approved=fields)])
            self.assertEqual(j.read().synthesis_view(SCOPE,"left"), {"status":"pending"})
            self.assertEqual(j.read(version=len(snapshot["history"])).synthesis_view(SCOPE,"left")["status"], "ready")
            fresh = Journal.rebuild(Path(tmp)/"recreated.git",j.inputs())
            self.assertEqual(fresh.read().patterns,j.read().patterns)
            self.assertEqual(fresh.read().synthesis_view(SCOPE,"left"),{"status":"pending"})
            self.assertEqual(git_bridge.pinned_snapshot(fresh.path)[1], git_bridge.pinned_snapshot(j.path)[1])

    def test_existing_rule_can_demote_without_revoking_a_human_decision(self):
        from test_journal import policy, receipt
        proof = {"receipt": "raw-item", "fragment": "A"}
        rows = policy() + receipt("item", "A", kind="pattern")
        rule = pattern("rule-r1", "first", patch={"statement": proof}, basis=proof, status="accepted")
        human = pattern("human-r1", "second", patch={"statement": proof}, basis=proof,
                        status="accepted", approved=dict(statement=proof, conditions=[], exceptions=[]))
        for row in (rule, human):
            row.update(scope="unit", at=rows[-1]["at"])
        rule["data"]["rule_claim"] = "item"
        upstream = dict(kind="pattern", id="first", revision="rule-r1")
        summary = page("page-v1","compiled",upstream)
        summary.update(scope="unit", at=rows[-1]["at"])
        rows += [rule,human,summary]
        _, _, before = reconstruct("private", rows)
        self.assertEqual(before.pattern_view("unit","first")["status"], "accepted")
        stricter = policy()[-1]
        stricter["id"] = "stricter"
        stricter["data"]["previous"] = "p"
        stricter["data"]["config"]["threshold"] = 1.0
        _, _, after = reconstruct("private", rows+[stricter])
        self.assertEqual(after.pattern_view("unit","first")["status"], "candidate")
        self.assertEqual(after.pattern_view("unit","second")["status"], "accepted")
        self.assertEqual(after.synthesis_view("unit","compiled"), {"status": "pending"})

    def test_pending_original_and_wrong_scope_are_not_sources(self):
        for rows in ([capture("original", BODY)[0]], capture("original", BODY, scope="elsewhere")):
            with self.subTest(rows=len(rows)), self.assertRaisesRegex(Invalid,"unavailable source"):
                reconstruct("private", rows+[pattern("one","sample")])

    @unittest.skipUnless(which("git"), "requires Git authority")
    def test_owner_cli_and_fresh_read(self):
        with TemporaryDirectory() as tmp:
            def call(command, request=None):
                args=[sys.executable,"-m","memorystrata","project",command,"--home",tmp+"/home","--scope",SCOPE]
                run=subprocess.run(args,capture_output=True, input=None if request is None else stable(request),
                                   timeout=90, check=True)
                return json.loads(run.stdout)
            call("init")
            events = capture("original", BODY) + [pattern("r-one","rule")]
            receipt=call("admin",dict(action="submit",expected=0,
                    events=[{k:e[k] for k in ("id","op","data")} for e in events]))
            self.assertEqual(len(receipt["receipts"]),3)
            self.assertEqual(call("admin",dict(action="receipt",id="r-one"))["data"],events[-1]["data"])
