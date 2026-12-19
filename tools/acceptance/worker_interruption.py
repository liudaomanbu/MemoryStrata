"""Synthetic local worker interruption around publication and caller acknowledgment."""

import json
import subprocess as sp
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
program = Path(sys.argv[1]).resolve()
root = Path(sys.argv[2]).resolve()
sys.path.insert(0, str(program))
from memorystrata.client import Client
from memorystrata.git_bridge import pinned_git
from memorystrata.intake import intake
from memorystrata.operator import operate
from memorystrata.workspace import Workspace,default_config
CHILD=r'''
import json
import sys
import time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from memorystrata.client import Client
from memorystrata.workspace import Workspace
from memorystrata.worker import Worker,structured
workspace=Workspace(sys.argv[2])
client=Client(workspace,"unit","local")
marker=Path(sys.argv[3]); phase=sys.argv[4]
def block_after_processing(item):
    got=structured(item)
    assert got["outcome"]=="ok"
    marker.write_text("analysis done, before assessed result is published",encoding="utf-8")
    time.sleep(60)
    return got
if phase=="before":
    Worker(client,block_after_processing).step(1)
else:
    answer=Worker(client).step(1)
    assert answer=={"ok":1}
    marker.write_text("verified publication done, before caller acknowledgement",encoding="utf-8")
    time.sleep(60)
    print(json.dumps(answer),flush=True)
'''
EARLY,MID,LATER="2020-01-01","2020-01-02","2020-01-03"
def check(x,m):
    if not x: raise RuntimeError(m)
def publish(w,k,day,choice):
    info=operate(w,"unit",{"action":"review","anchor":k,"when":day})
    got=operate(w,"unit",{"action":"decide","anchor":k,"when":day,"choose":choice,
                 "ticket":info["ticket"],"reason":"reviewed a fictitious original"})
    check(got["status"]=="recorded","fixture approval unavailable")
def known(c,k,day):
    return c.call({"action":"read","anchor":k,"day":day})
def main():
    with TemporaryDirectory(dir=root,prefix="ledger-") as raw:
        home=Path(raw).resolve();check(root in home.parents,"test escaped scope")
        worksp=Workspace.create(home/"ledger",default_config("unit"))
        vault=worksp.root
        store=worksp.broker.stores["private"]
        c=Client(worksp,"unit")
        for anchor,value in (("channel","Fictional prior A."),("help","Fictional unaffected verifier.")):
            r=c.call({"action":"suggest","id":anchor+"-start","day":EARLY,"anchor":anchor,"text":value,"value":value})
            publish(worksp,anchor,EARLY,r["claim"])
        prior=known(c,"channel",MID);check(prior.get("value")=="Fictional prior A.","baseline missing")
        child=home/"exact-worker-probe.py";child.write_text(CHILD,encoding="utf-8")
        def enqueue(tag,date,value):
            fp=home/(tag+".txt")
            fp.write_bytes(f"remember {date} channel: {value}".encode())
            opts=dict(path=fp,external=tag,targets=["channel"])
            draft=intake(worksp,"unit",**opts)
            r=intake(worksp,"unit",**opts,approve=draft["approve"])
            check(r.get("status")=="received","worker fixture not received")
            return r["receipt"]
        def launch_hold(phase):
            marker=home/(phase+".sentinel")
            proc=sp.Popen([sys.executable,"-I",str(child),str(program),str(vault),str(marker),phase],
                          cwd=home,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.PIPE)
            deadline=time.monotonic()+20
            while time.monotonic()<deadline and not marker.exists() and proc.poll() is None:time.sleep(.05)
            if not marker.is_file():
                if proc.poll() is None:proc.terminate()
                try:
                    _, err = proc.communicate(timeout=10)
                except sp.TimeoutExpired:
                    proc.kill()
                    _, err = proc.communicate()
                raise RuntimeError("local child did not reach held checkpoint: "+err.decode(errors="replace")[-600:])
            return proc
        def interrupt(p):
            check(p.poll() is None,"test child exited before interruption")
            p.terminate()
            try:
                stdout, _ = p.communicate(timeout=10)
            except sp.TimeoutExpired:
                p.kill()
                p.communicate()
                raise
            check(p.returncode is not None and not stdout,"child acknowledged before interrupted checkpoint")
        def step():
            p=sp.run([sys.executable,"-I",str(program),"project","worker","--home",str(vault),"--scope","unit","--once"],
                     cwd=home,capture_output=True,timeout=45)
            check(p.returncode==0,"installed worker restart failed")
            return json.loads(p.stdout)["results"]
        rid=enqueue("no-first-publish",MID,"Fictional updated B.")
        initial=pinned_git(store.path)
        started=launch_hold("before")
        try:
            state=store.read()
            check(rid in state.queue and not [x for x in state.claims.values() if x["receipt"]==rid],
                    "source disappeared or half an assessment was visible while background child held")
            blocked=known(c,"channel",MID)
            check(blocked.get("status")=="pending" and "value" not in blocked and "pin" not in blocked
                 and c.call({"action":"check","day":MID,"pin":prior["pin"]}).get("status")!="ready",
                 "old evidence still executable while work was pending")
            check(known(c,"help",MID).get("value")=="Fictional unaffected verifier.","unrelated data was blocked")
        finally: interrupt(started)
        check(pinned_git(store.path)==initial,"pre-publication interruption altered formal ref")
        check(step()=={"ok":1},"restart did not recover exactly the queued source")
        finished_first=pinned_git(store.path)
        check(step()=={} and pinned_git(store.path)==finished_first,"worker replayed a settled original")
        first=store.read()
        claims=[x for x in first.claims.values() if x["receipt"]==rid]
        check(len(claims)==1 and rid not in first.queue,"first receipt not settled exactly once")
        check(known(c,"channel",MID).get("value")!="Fictional updated B.","worker auto-confirmed a source")
        publish(worksp,"channel",MID,claims[0]["id"])
        check(known(c,"channel",MID).get("value")=="Fictional updated B.","synthetic approval did not restore ready state")
        rid2=enqueue("commit-but-lose-ack",LATER,"Fictional updated C.")
        before_second=pinned_git(store.path)
        second=launch_hold("after")
        try:
            saved=pinned_git(store.path)
            now=store.read()
            claims2=[x for x in now.claims.values() if x["receipt"]==rid2]
            check(saved[0]!=before_second[0] and len(claims2)==1 and rid2 not in now.queue,"complete publication absent after recorded checkpoint")
        finally: interrupt(second)
        check(step()=={} and pinned_git(store.path)==saved,"post-publication abrupt stop duplicated result")
        still=known(c,"channel",LATER)
        check(still.get("status")!="ready" and "pin" not in still and "value" not in still,
              "unreviewed post-publication source became executable")
        fresh=Client(Workspace(vault),"unit")
        try:
            publish(Workspace(vault),"channel",LATER,claims2[0]["id"])
            check(known(fresh,"channel",LATER).get("value")=="Fictional updated C.","new session cannot see separately approved value")
            check(known(fresh,"channel",MID).get("value")=="Fictional updated B.","restart changed earlier effective timeline")
        finally:
            fresh.close()
            c.close()
        result={"result":"passed","synthetic":True,"model_calls":0,"native_worker_children_actually_interrupted":2,
                "before_commit_no_half_write":True,"restart_drained_queue_without_notification":True,
                "after_commit_before_ack_did_not_duplicate_on_restart":True,
                "stale_value_and_capability_blocked_while_unreviewed":True,"unrelated_approved_value_unaffected":True,
                "manual_confirmation_required_after_restart":True,"earlier_effective_timeline_preserved":True,
                "not_an_integration_of_external_scheduler_or_desktop":True}
        print(json.dumps(result))


if __name__ == "__main__":
    main()
