"""Prepare independent, answer-blind extraction review from an actual private trial snapshot."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import SystemRandom
import sys

BANDS = ("random", "targeted", "correction")


def trial(w, scope):
    from memorystrata.wire import require
    require(w.active() and w.config["levels"] == ["private"] and w.config["scopes"] == {scope:"private"},
            "one ordinary active isolated scope required")


def population(book, scope):
    from memorystrata.extraction_evidence import review_projections
    projections=review_projections(book)
    return {i for i,r in book.raw.items() if book.events[i]["scope"]==scope
            and i not in projections and not book.owner_only_source(i)
            and not r.get("authority") and "attachment" not in r}


def inventory(w, scope):
    from memorystrata.wire import require
    from memorystrata.workspace import locked
    trial(w,scope)
    with locked(w.lockfile):
        books,stamp=w.broker._snapshot()
        book=books["private"]
        rows=[{"receipt":rid,"sha256":sha256(book.raw[rid]["text"].encode()).hexdigest(),
               "event":None,"processor":None,"evidence_type":None} for rid in sorted(population(book,scope))]
        require(0<len(rows)<=1000 and w.active() and w.broker._current(stamp), "empty, oversized or stale")
    return {"format":"selection-v1","snapshot":stamp["private"],"population":rows,
            "history":[],"known_processors":[],"known_types":[],
            "policy":dict.fromkeys(("random_budget","targeted_budget","min_judged","increase_pp"))}


def select(w, scope, spec, *, rng=None):
    from memorystrata.book import exact, name
    from memorystrata.wire import require
    from memorystrata.workspace import locked
    trial(w, scope)
    exact(spec, "format population history known_processors known_types policy", "snapshot")
    require(spec["format"] == "selection-v1", "unknown selection protocol")
    pop, past, policy = spec["population"], spec["history"], spec["policy"]
    require(type(pop) is list and 0 < len(pop) <= 1000 and type(past) is list and len(past) <= 10000,
            "invalid population or history")
    exact(policy, "random_budget targeted_budget min_judged increase_pp", "strata")
    for k, low, high in (("random_budget",1,1000),("targeted_budget",0,1000),
                         ("min_judged",1,10000),("increase_pp",1,100)):
        require(type(policy[k]) is int and low <= policy[k] <= high, "invalid trial policy")
    def ids(items):
        require(type(items) is list and len(items) <= 1000 and all(name(i) for i in items)
                and len(set(items)) == len(items), "invalid known versions or types")
        return set(items)
    known_readers, known_types = ids(spec["known_processors"]), ids(spec["known_types"])
    used, digests, rawids, traceids = set(), set(), set(), set()
    def identify(row):
        token, digest = row["event"], row["sha256"]
        require(name(token) and token not in used and type(digest) is str and len(digest)==64
                and all(c in "0123456789abcdef" for c in digest) and digest not in digests,
                "event or bytes missing or reused")
        used.add(token); digests.add(digest)
        key = row["processor"], row["evidence_type"]
        require(all(name(k) for k in key), "invalid group identifiers")
        return key
    counts=defaultdict(Counter)
    channels=Counter()
    breakdown=defaultdict(Counter)
    for row in past:
        exact(row, "event sha256 processor evidence_type window channel correct")
        key=identify(row)
        window, band, value=row["window"],row["channel"],row["correct"]
        require(window in ("baseline","recent") and band in BANDS
                and (value is None or type(value) is bool), "invalid independent history")
        channels[band]+=1
        cohort=breakdown[key,window,band]
        cohort["sampled"]+=1
        cohort["unknown" if value is None else ("correct" if value else "wrong")]+=1
        if band=="random" and value is not None:
            counts[key,window]["judged"]+=1
            counts[key,window]["wrong"]+=not value
    grouped={}
    with locked(w.lockfile):
        books, stamp=w.broker._snapshot()
        book=books["private"]
        require("snapshot" not in spec or spec["snapshot"]==stamp["private"], "inventory changed")
        available=population(book,scope)
        for row in pop:
            exact(row, "receipt sha256 event processor evidence_type")
            key=identify(row)
            rid=row["receipt"]
            require(name(rid) and rid in available and rid not in rawids, "unknown or duplicate receipt")
            rawids.add(rid)
            raw=book.raw[rid]
            require(sha256(raw["text"].encode()).hexdigest()==row["sha256"], "source bytes differ")
            trace=raw.get("trace",rid)
            require(trace not in traceids, "duplicate known trace")
            traceids.add(trace)
            grouped[rid]=(key,row["sha256"])
        require(rawids==available, "manifest must cover the whole ordinary trial population")
        require(w.active() and w.broker._current(stamp), "stale snapshot")
        snapshot=stamp["private"]
    def reasons(key):
        why=[]
        if key[0] not in known_readers: why.append("new_processor")
        if key[1] not in known_types: why.append("new_evidence_type")
        older,newer=(counts[key,k] for k in ("baseline","recent"))
        if min(older["judged"],newer["judged"])>=policy["min_judged"]:
            diff=Fraction(newer["wrong"],newer["judged"])-Fraction(older["wrong"],older["judged"])
            if 100*diff>=policy["increase_pp"]: why.append("random_error_increase")
        return why
    rng=SystemRandom() if rng is None else rng
    pools=defaultdict(list)
    for rid in sorted(grouped):
        pools[grouped[rid][0]].append(rid)
    quotas={}
    if "strata" not in policy:
        require(len(pools)==1,"declare budgets per processor and evidence type for a mixed population")
        quotas[next(iter(pools))]=(policy["random_budget"],policy["targeted_budget"])
    else:
        strata=policy["strata"]
        require(type(strata) is list and len(strata)==len(pools),"missing stratum")
        for row in strata:
            exact(row,"processor evidence_type random targeted")
            key=(row["processor"],row["evidence_type"])
            require(all(name(x) for x in key) and key in pools and key not in quotas
                    and type(row["random"]) is int and 1<=row["random"]<=1000
                    and type(row["targeted"]) is int and 0<=row["targeted"]<=1000,"invalid stratum")
            quotas[key]=(row["random"],row["targeted"])
        require(sum(x[0] for x in quotas.values())==policy["random_budget"]
                and sum(x[1] for x in quotas.values())==policy["targeted_budget"],"budgets differ")
    random,target,flags,strata_report=[],[],{},[]
    for key in sorted(pools):
        members=pools[key]
        normal_cap,extra_cap=quotas[key]
        drawn=rng.sample(members,min(len(members),normal_cap))
        taken=set(drawn)
        why=reasons(key)
        eligible=[rid for rid in members if why and rid not in taken]
        extra=rng.sample(eligible,min(len(eligible),extra_cap))
        random.extend(drawn);target.extend(extra)
        flags.update({rid:why for rid in extra})
        strata_report.append({"processor":key[0],"evidence_type":key[1],"population":len(members),
                             "random_draws":len(drawn),"targeted_eligible_after_random":len(eligible),
                             "targeted_draws":len(extra)})
    selected, cases=[],[]
    for band, picked in (("random",random),("targeted",target)):
        for rid in picked:
            key,digest=grouped[rid]
            cases.append({"receipt":rid,"sha256":digest,"expect":None})
            selected.append({"receipt":rid,"sha256":digest,"processor":key[0],"evidence_type":key[1],"channel":band,
                             "reasons":["uniform_within_group"] if band=="random" else flags[rid]})
    return ({"format":"selection-receipt-v1","snapshot":snapshot,"population":len(grouped),"strata":strata_report,
             "random_draws":len(random),"targeted_eligible_after_random":sum(r["targeted_eligible_after_random"] for r in strata_report),
             "targeted_draws":len(target),"history_counts":{k:channels[k] for k in BANDS},
             "history_groups":[{"processor":key[0],"evidence_type":key[1],"window":win,"channel":ch,
                                **{k:vals[k] for k in ("sampled","correct","wrong","unknown")}}
                               for (key,win,ch),vals in sorted(breakdown.items())],
             "policy":policy,"selected":selected},{"format":"blind-extraction-v1","snapshot":snapshot,
                                                  "cases":sorted(cases,key=lambda row:row["receipt"])})


def main():
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory",action="store_true",help="export a blank private manifest from the real source")
    mode.add_argument("--manifest",type=Path,help="reviewed local manifest with explicit budgets")
    for name_ in ("program","home","out"):
        p.add_argument("--"+name_,type=Path,required=True)
    p.add_argument("--scope",required=True)
    a=p.parse_args()
    try:
        sys.path.insert(0,str(a.program.resolve(strict=True)))
        from memorystrata.intake import _selected
        from memorystrata.journal import parse
        from memorystrata.workspace import Workspace
        root=a.home.resolve(strict=True)
        destination=a.out.resolve()
        if destination==root or root in destination.parents:
            raise ValueError("choose separate private inputs and outputs")
        w=Workspace(root)
        if a.inventory:
            blank=inventory(w,a.scope)
            files=[("manifest.json",blank)]
            summary={"population":len(blank["population"])}
        else:
            receipt,labels=select(w,a.scope,parse(_selected(a.manifest,w,4*1024*1024)))
            files=[("selection.json",receipt),("labels.json",labels)]
            summary={k:receipt[k] for k in ("population","random_draws","targeted_draws")}
        destination.mkdir(mode=0o700)
        for path,data in files:
            fd=os.open(destination/path,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600)
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                json.dump(data,f,ensure_ascii=False,indent=2);f.write("\n")
        print(json.dumps(summary))
    except Exception:
        p.exit(1,"Selection not verified. Check the isolated scope, complete manifest, independent events, budgets and new output directory.\n")


if __name__=="__main__":
    main()
