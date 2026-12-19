"""Synthetic composition: partial review and historical reads fail closed together."""
import unittest
import test_partial_review
from memorystrata.client import Client
from memorystrata.workspace import Workspace
from memorystrata.wire import Invalid

class CurrentReadAndPartialReview(test_partial_review.PartialReview):
    earliest="2020-06-01"
    day="2020-06-12"
    def known(self):
        book = self.w.broker.stores["private"].read()
        return max(e["at"] for e in book.events.values())

    def history(self, client, key, cutoff, value):
        row = client.call({"action":"read","anchor":key,"day":self.day,"known_at":cutoff})
        self.assertEqual((row["status"],row["action_status"],row["value"]),
                         ("historical","historical_only",value))
        self.assertNotIn("pin", row)

    def blocked(self, client, key):
        r = self.state(client,key)
        self.assertEqual(r["status"],"pending")
        self.assertNotIn("value",r)
        self.assertNotIn("pin",r)
        for action in ("start","recall"):
            r=client.call({"action":action,"day":self.day,"required":[key]})
            self.assertEqual(r["status"],"pending")
            self.assertNotIn("value",r)
            self.assertNotIn("pin",r)

    def decide_partial(self, rid, key, cid):
        draft=self.owner("partial-review",receipt=rid,anchor=key)
        self.owner("partial-decide",receipt=rid,anchor=key,choose=cid,ticket=draft["ticket"],
                   when=self.day,reason="Independently reviewed only the fictional source")

    def test_composed_history_and_current_fail_closed(self):
        a,b="room.access","room.rollout"
        first_cutoff=self.known()
        original, competing=self.intake("first"),self.intake("second")
        self.submit(original,"assess-a",[self.claim("first-option",a,self.accepted)])
        self.submit(competing,"assess-b",[self.claim("second-option",a,self.alternative)])
        self.blocked(self.c,a); self.blocked(self.c,b)
        self.assertNotEqual(self.c.call({"action":"check","pin":self.pins[a],"day":self.day})["status"],"ready")
        self.history(self.c,a,first_cutoff,self.old[a])
        self.decide_partial(original,a,"first-option")

        second=Client(Workspace(self.w.root),self.scope)
        self.blocked(second,a); self.blocked(second,b)
        self.assertNotEqual(second.call({"action":"check","pin":self.pins[b],"day":self.day})["status"],"ready")
        self.history(second,a,first_cutoff,self.old[a])
        self.history(second,b,first_cutoff,self.old[b])
        self.decide_partial(competing,a,"second-option")
        def stage(uid,phase,previous=None,**kwargs):
            return self.owner("submit",expected=self.owner("status")["version"],events=[
                {"id":uid,"op":"task","data":{"task":"review-current","phase":phase,"previous":previous,
                "reason":"Fictional acceptance test","requirements":{a:None},"goal":"Verify current field"} if phase=="active"
                else {"task":"review-current","phase":phase,"previous":previous,
                      "reason":"Fictional acceptance test",**kwargs}}])
        stage("task-begin","active")
        def task(client):
            return client.call({"action":"tasks","task":"review-current","level":"private","day":self.day})["items"][0]
        self.assertEqual(task(second)["missing"],[])
        allowed=self.state(second,a)
        self.assertEqual(allowed["value"],self.alternative)
        self.assertEqual(second.call({"action":"check","pin":allowed["pin"],"day":self.day}),{"status":"ready"})
        self.blocked(second,b)
        approved_cutoff=self.known()

        # A later, independently proposed exact-field change is assessed, but
        # remains unapproved. Its prior usable value now belongs to history only.
        new="The master key now stays with the overnight reception."
        claim=second.call({"action":"suggest","anchor":a,"day":self.day,"id":"proposal-later","value":new,"text":new})
        self.assertEqual(claim["status"],"assessed")
        third=Client(Workspace(self.w.root),self.scope)
        self.assertEqual(self.state(third,a),{"status":"pending","reason":"verify_change","action_status":"verify_change"})
        self.blocked(third,a); self.blocked(third,b)
        self.assertNotEqual(second.call({"action":"check","pin":allowed["pin"],"day":self.day})["status"],"ready")
        self.history(third,a,approved_cutoff,self.alternative)
        self.history(third,a,first_cutoff,self.old[a])
        self.assertEqual(task(third)["missing"],[a])
        with self.assertRaisesRegex(Invalid,"acceptance criteria not met"):
            stage("task-guard","completed","task-begin",confirm=True)
        draft=self.owner("review",anchor=a,when=self.day)
        self.owner("decide",anchor=a,when=self.day,ticket=draft["ticket"],choose=claim["claim"],
                   reason="Independent check for a different hypothetical current rule")
        self.assertEqual(self.state(third,a)["value"],new)
        self.assertEqual(third.call({"action":"check","pin":self.state(third,a)["pin"],"day":self.day}),{"status":"ready"})
        self.blocked(third,b)
        self.assertEqual(task(third)["missing"],[])
        stage("task-finish","completed","task-begin",confirm=True)
        self.assertEqual(task(third)["effective_phase"],"completed")
        self.blocked(third,b)

    def test_exact_option_rejects_removed_exception_or_changed_effective_day(self):
        a,b="room.access","room.rollout"
        original=self.intake("qualified")
        cid="qualified-option"
        self.submit(original,"assess-option",[self.claim(cid,a,self.accepted)])
        row=self.owner("partial-review",receipt=original,anchor=a)
        self.assertEqual(row["candidates"][0]["value"],self.accepted)
        params=dict(receipt=original,anchor=a,ticket=row["ticket"],choose=cid,reason="Checked the same exact passage")
        with self.assertRaisesRegex(Invalid,"do not alter a dated option"):
            self.owner("partial-decide",**params,when="2020-06-13")
        short=self.accepted.split(". ")[0]+"."
        self.assertIn(short,self.accepted)
        source=self.w.broker.stores["private"].read().raw[original]
        # This truncated excerpt on its own is literally present. It may not
        # be substituted for the staged, separately reviewed exact option.
        capture={"id":"copy","op":"capture","data":{
            "origin":"owner-partial-review","edition":"v1","targets":[a],
            "text":source["text"],"trace":source.get("trace",original),"timezone":source.get("timezone","UTC")}}
        assess={"id":"different-excerpt","op":"assess","data":{
            "receipt":"copy","outcome":"ok","claims":[self.claim("clipped",a,short)]}}
        review={"id":"pretend-selected","op":"review","data":{
            "anchor":a,"when":self.day,"actor":"owner","reason":"Fictional integrity control",
            "reviewed":["clipped"],"choose":"clipped","partial_selection":{"receipt":original,"candidate":cid}}}
        prior=self.owner("status")["version"]
        with self.assertRaisesRegex(Invalid,"bind the exact source option"):
            self.owner("submit",expected=prior,events=[capture,assess,review])
        self.assertEqual(self.owner("status")["version"],prior)
        self.blocked(self.c,a); self.blocked(self.c,b)
        self.owner("partial-decide",**params,when=self.day)
        fresh=Client(Workspace(self.w.root),self.scope)
        self.assertEqual(self.state(fresh,a)["value"],self.accepted)
        self.blocked(fresh,b)


def load_tests(loader, tests, pattern):
    # The inherited helper has its own unit tests exercised by discovery in
    # test_partial_review; this module adds only the two composition controls.
    return unittest.TestSuite(
        CurrentReadAndPartialReview(name) for name in (
            "test_composed_history_and_current_fail_closed",
            "test_exact_option_rejects_removed_exception_or_changed_effective_day",
        )
    )
