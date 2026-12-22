"""Synthetic mismatch guards with the built zipapp as the only fact authority.

This test adapter is not shipped or wired into production retrieval.
"""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import json
import math
import sys
from tempfile import TemporaryDirectory

program = Path(sys.argv[1]).resolve()
root = Path(sys.argv[2]).resolve()
tests = Path(sys.argv[3]).resolve()
sys.path[:0] = [str(program), str(tests)]
from memorystrata.client import Client
from memorystrata.git_bridge import pinned_git
from memorystrata.journal import stable
from memorystrata.wire import Invalid,sha
from memorystrata.workspace import Workspace,default_config
from test_access import record,DAY
from test_journal import event
def check(x,m):
    if not x: raise RuntimeError(m)
def scoped(rows,scope):return [{**e,"scope":scope} for e in rows]
def digest_answer(answer):
    return sha(stable({k:answer[k] for k in sorted(answer) if k in
                      ("anchor","value","status","from","until","evidence","review","sources")}))
def trim(o):
    if isinstance(o,dict):return {k:trim(v) for k,v in o.items() if k not in ("pin","snapshot")}
    if isinstance(o,list):return [trim(x) for x in o]
    return o
LABEL="synthetic lakeside official position"
STALE="synthetic former planning position"
SECRET="synthetic obsidian hidden"
FUTURE="synthetic lakeside explicit future rule"
DRAFT="synthetic lakeside unreviewed draft"
IRRELEVANT="synthetic mountain unrelated position"
NEW_PENDING="synthetic lakeside now requires independent review"
BASE_VISIBLE=frozenset({"private"})
BASE_SCOPE="unit"
ROUTES={
    "active-safe":("unit","private","lakeside.channel"),
    "wrong-match":("unit","private","mountain.channel"),
    "old-target-id":("unit","private","legacy.channel"),
    "future":("unit","private","future.release"),
    "draft":("unit","private","pending.option"),
    "high-disguised":("unit","private","appears.private"),
    "foreign":("another","sensitive","secret.outside"),
}
def read(client,anchor,day=DAY):
    return client.call({"action":"read","anchor":anchor,"day":day})
def recall(client,q,day=DAY):
    return trim(client.call({"action":"recall","query":q,"day":day}))
def mk_row(ref,digest,**ex):
    scope,level,_=ROUTES.get(ref,("unit","private","unmapped"))
    return {"ref":ref,"scope":scope,"level":level,"digest":digest,"score":1.0,**ex}
def marker(workspace):
    return {"ledger_ref":pinned_git(workspace.broker.stores["private"].path)[0],
            "scope":BASE_SCOPE,"levels":["private"],"policy":workspace.policy,
            "tokenizer":"synthetic-v1","embedding_model":"synthetic-fixture",
            "dimensions":4,"pooling":"synthetic-mean"}
def candidate_guard(workspace,client,index,query,*,explicit=None,event_hook=None):
    """Prototype outside production, all returned evidence originates in the built app."""
    reasons=Counter()
    if explicit is not None:
        # Exact named/date queries are never vector retrieval.
        return {"strategy":"exact","evidence":trim(read(client,explicit)), "reasons":{"exact_bypass":1}}
    fallback=lambda reason:{"strategy":"lexical","evidence":recall(client,query),
                              "vector_hits":[],"reasons":{**dict(reasons),reason:1}}
    expect=marker(workspace)
    if index is None:return fallback("missing_index")
    if set(index)!={"header","neighbors"} or index["header"]!=expect:
        return fallback("stale_or_incompatible_header")
    if type(index["neighbors"]) is not list or len(index["neighbors"])>256:
        return fallback("invalid_opaque_candidates")
    current=[];seen=set();validated=[]
    for row in index["neighbors"]:
        if (type(row) is not dict or set(row)!={"ref","scope","level","digest","score"}
            or type(row["ref"]) is not str or type(row["scope"]) is not str or type(row["level"]) is not str
            or type(row["digest"]) is not str or type(row["score"]) not in (int,float)
            or not math.isfinite(row["score"])):
            reasons["invalid_candidate_shape"]+=1;continue
        if row["ref"] not in ROUTES:
            reasons["missing_candidate"]+=1;continue
        scope,level,anchor=ROUTES[row["ref"]]
        if (scope,level)!=(row["scope"],row["level"]) or scope!=BASE_SCOPE or level not in BASE_VISIBLE:
            reasons["outside_authorized_catalogue"]+=1;continue
        answer=read(client,anchor)
        if answer.get("status")!="ready" or "pin" not in answer:
            reasons["not_currently_allowed_or_verified"]+=1;continue
        if row["digest"]!=digest_answer(answer):
            reasons["stale_or_mismatching_record_identity"]+=1;continue
        # Independent relevance check, never a vector score or a label from the index.
        # A narrow literal fixture predicate; not a semantic accuracy benchmark.
        if query.casefold() not in answer.get("value","").casefold():
            reasons["wrong_match_in_allowed_scope"]+=1;continue
        if anchor in seen:
            reasons["duplicate_candidate"]+=1;continue
        seen.add(anchor)
        validated.append((anchor,answer["pin"]))
        current.append({"anchor":anchor,"authoritative":trim(answer)})
    if event_hook is not None:event_hook()
    if marker(workspace)!=expect or any(client.call({"action":"check","day":DAY,"pin":pin})!={"status":"ready"}
                                        for _,pin in validated):
        return fallback("invalidated_before_provision")
    return {"strategy":"lexical_plus_guarded_candidates","evidence":recall(client,query),
            "vector_hits":current,"reasons":dict(reasons)}

def main():
    with TemporaryDirectory(dir=root,prefix="ledger-") as d:
        home=Path(d).resolve();check(root in home.parents,"fixture escaped")
        cfg=default_config(BASE_SCOPE)
        cfg.update(levels=["private","sensitive"],admitted=True,scopes={BASE_SCOPE:"private","another":"sensitive"})
        w=Workspace.create(home/"work",cfg)
        private=w.broker.stores["private"]
        rows=[*record("safe",LABEL,"2032-01-01",anchor="lakeside.channel"),
              *record("old",STALE,"2032-01-01",anchor="legacy.channel"),
              *record("wrong",IRRELEVANT,"2032-01-01",anchor="mountain.channel"),
              *record("future",FUTURE,"2032-01-19",anchor="future.release"),
              *record("false-open","synthetic formerly visible duplicate","2032-01-01",anchor="appears.private"),
              event("draft-original","capture",day=2,origin="fixture",edition="v1",text=DRAFT,targets=["pending.option"]),
              event("draft-assess","assess",day=2,receipt="draft-original",outcome="ok",
                    claims=[{"id":"draft-option","anchor":"pending.option","when":"2032-01-02",
                             "fragment":DRAFT,"value":DRAFT,"grade":"reported"}])]
        w.owner("private",rows,expected=0)
        w.owner("sensitive",[*record("protected-override",SECRET,"2032-01-02",anchor="appears.private"),
                             *scoped(record("foreign",SECRET,"2032-01-01",anchor="secret.outside"),"another")],expected=0)
        client=Client(Workspace(w.root),BASE_SCOPE)
        try:
            query="lakeside"
            ready=read(client,"lakeside.channel")
            check(ready.get("value")==LABEL,"authorized synthetic control not ready")
            check(read(client,"appears.private").get("status")=="permission_required","higher tier did not block old lower fallback")
            good=mk_row("active-safe",digest_answer(ready))
            wrong=mk_row("wrong-match",digest_answer(read(client,"mountain.channel")))
            dataset={"header":marker(w),"neighbors":[good]}
            base=recall(client,query)
            check(candidate_guard(w,client,None,query)["evidence"]==base,"absent vector index broke lexical fallback")
            for k,v in (("ledger_ref","wrong-tree"),("scope","another"),("levels",["sensitive"]),
                        ("embedding_model","other-synthetic-version"),("dimensions",8),("pooling","other"),
                        ("tokenizer","future-tokenizer")):
                incompatible=deepcopy(dataset);incompatible["header"][k]=v
                bad=candidate_guard(w,client,incompatible,query)
                check(bad["strategy"]=="lexical" and bad["evidence"]==base and not bad["vector_hits"],
                      "incompatible header did not get identical authoritative fallback")
            candidate_rows=[good,good,wrong,mk_row("missing","none"),mk_row("old-target-id","0"*64),
                            mk_row("future","0"*64),mk_row("draft","0"*64),mk_row("foreign","0"*64),
                            mk_row("foreign","0"*64,scope="unit",level="private"),
                            mk_row("high-disguised","0"*64),mk_row("active-safe","0"*64,details="synthetic forged memo")]
            envelope={"header":marker(w),"neighbors":candidate_rows}
            actual=candidate_guard(w,client,envelope,query)
            check(actual["strategy"]=="lexical_plus_guarded_candidates" and actual["evidence"]==base
                  and len(actual["vector_hits"])==1,"trusted candidate or lexical fallback mismatch")
            check(actual["vector_hits"][0]["authoritative"]==trim(ready),"vector-owned information escaped into verified answer")
            wanted={"duplicate_candidate":1,"wrong_match_in_allowed_scope":1,"missing_candidate":1,
                    "stale_or_mismatching_record_identity":1,"not_currently_allowed_or_verified":3,
                    "outside_authorized_catalogue":2,"invalid_candidate_shape":1}
            check(actual["reasons"]==wanted,"one negative detector did not exercise the intended branch")
            exact=candidate_guard(w,client,envelope,"not a match",explicit="lakeside.channel")
            check(exact["strategy"]=="exact" and exact["evidence"]==trim(ready),"exact lookup was influenced by the vector")
            def arriving():
                w.owner("private",[event("new-gap","capture",day=3,origin="fixture",edition="v1",
                                        text=NEW_PENDING,targets=["lakeside.channel"])],
                        expected=private.read().version)
            invalidated=candidate_guard(w,client,envelope,query,event_hook=arriving)
            check(invalidated["strategy"]=="lexical" and not invalidated["vector_hits"] and
                  all(v not in json.dumps(invalidated) for v in (LABEL,SECRET,FUTURE,DRAFT,IRRELEVANT,NEW_PENDING)),
                  "old result remained after authoritative input changed")
            check(read(client,"lakeside.channel")=={"status":"pending"},"current source not pending after new original")
            try:
                direct=client.call({"action":"recall","day":DAY,"query":query,"vector_results":candidate_rows})
                check(direct.get("status")=="denied","built app accepted unsupported vector payload")
            except Invalid:
                pass
        finally:
            client.close()

    result={"result":"passed","synthetic":True,"model_calls":0,"embeddings_computed":0,"vector_service_enabled":False,
            "injected_vectors_are_opaque_stub_rows_only":True,"authoritative_checks_from_built_app":True,
            "header_mismatch_variants":7,"negative_candidate_reasons":wanted,"checks":[
              "absent_index_same_lexical_fallback","stale_index_header_ignored","exact_lookup_bypasses_adapter",
              "wrong_match_and_missing_id_rejected","protected_and_falsely_retagged_candidates_rejected",
              "future_pending_and_other_scope_hidden","fresh_change_prevents_stale_issue",
              "installed_app_does_not_accept_vector_payload","only_authoritative_evidence_returned"
            ]}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
