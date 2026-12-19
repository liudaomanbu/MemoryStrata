"""Exercise the installed Codex app-server, not a replacement MCP client.

No API key, existing Codex account, user project or model turn is used.
This optional check depends on the host version supporting the methods below.
"""
import argparse
from contextlib import contextmanager
from errno import ENOTEMPTY, EEXIST
import json
import os
from pathlib import Path
from queue import Empty, Queue
from shutil import which
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep


def ensure(value, reason):
    if not value:
        raise RuntimeError(reason)


def command(args, env, cwd, data=None):
    r = sp.run(args, env=env, cwd=cwd, timeout=50, capture_output=True,
               input=None if data is None else json.dumps(data).encode())
    ensure(r.returncode == 0, "local command failed: " + Path(str(args[0])).name)
    return r.stdout


def receive(stream, q):
    try:
        for line in stream:
            q.put(line)
    finally:
        q.put(None)


class Host:
    def __init__(self, proc):
        self.p = proc
        self.q = Queue()
        self.n = 0
        Thread(target=receive, args=(proc.stdout, self.q), daemon=True).start()

    def request(self, method, params, *, notify=False):
        self.n += 1
        msg = {"method":method, "params":params}
        if not notify:
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg).encode()+b"\n")
        self.p.stdin.flush()
        if notify:
            return None
        deadline = monotonic()+45
        while monotonic() < deadline:
            try:
                line = self.q.get(timeout=max(.01,deadline-monotonic()))
            except Empty:
                break
            ensure(line is not None, "Codex stopped at "+method)
            reply = json.loads(line)
            if reply.get("id") != self.n:
                continue
            error = reply.get("error")
            if error:
                # Only a temporary synthetic workspace; cap errors for CI.
                raise RuntimeError(f"{method}: {str(error.get('message','host error'))[:350]}")
            return reply["result"]
        raise RuntimeError("Codex timed out at "+method)

    def initialize(self):
        self.request("initialize", {"clientInfo":{"name":"strata_trial","version":"1"},
                                    "capabilities":{"experimentalApi":True}})
        self.request("initialized", {}, notify=True)

    def check_untrusted_hooks(self, project):
        entries = self.request("hooks/list", {"cwds": [str(project)]})["data"]
        ensure(len(entries)==1 and not entries[0].get("errors"), "hook inventory unavailable")
        hooks = entries[0]["hooks"]
        ensure(len(hooks)==2 and {h.get("eventName") for h in hooks}=={"sessionStart","userPromptSubmit"}
               and all(h.get("source")=="project" and h.get("handlerType")=="command"
                       and h.get("enabled") is True and h.get("isManaged") is False
                       and h.get("trustStatus")=="untrusted" for h in hooks),
               "generated hooks were not discovered as exact untrusted project commands")

    def start(self, project, probe_hooks=False):
        self.initialize()
        if probe_hooks:
            self.check_untrusted_hooks(project)
        self.thread = self.request("thread/start", {"cwd":str(project),"ephemeral":True,
                   "approvalPolicy":"never","sandbox":"read-only","allowProviderModelFallback":False})["thread"]["id"]
        result=self.request("mcpServerStatus/list", {"threadId":self.thread,"serverName":"memorystrata"})
        matches=[r for r in result["data"] if r.get("name")=="memorystrata"]
        ensure(len(matches)==1 and {"memory_read","memory_suggest","memory_start","memory_check"}
               <= set(matches[0]["tools"]), "required tools not discovered by Codex")

    def call(self, name, *, expect_denied=False, **args):
        result=self.request("mcpServer/tool/call", {"threadId":self.thread,"server":"memorystrata",
                                                  "tool":"memory_"+name,"arguments":args})
        payload=json.loads(result["content"][0]["text"])
        if expect_denied:
            ensure(result.get("isError") is True and payload=={"status":"denied"},
                   "expected explicit protocol denial at "+name)
        else:
            ensure(not result.get("isError"), "Codex tool failed: "+name)
        return payload


@contextmanager
def connected(codex, env, project, probe_hooks=False):
    proc = sp.Popen([*codex,"app-server","--stdio"],cwd=project,env=env,
                    stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.DEVNULL)
    try:
        host=Host(proc)
        host.start(project, probe_hooks=probe_hooks)
        yield host
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except sp.TimeoutExpired:
            proc.terminate()
            try: proc.wait(timeout=5)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        proc.stdout.close()


def run(root, program, codex):
    project=root/"project"
    private=root/"private"
    home=root/"home"
    conf=home/".codex"
    temp=root/"tmp"
    for p in (project, private, home, conf, temp, project/".codex"):
        p.mkdir(mode=0o700)
    vault=private/"vault"
    env={k:v for k in ("PATH","SYSTEMROOT","SystemRoot","WINDIR","COMSPEC","PATHEXT","LANG","LC_ALL")
         if (v:=os.environ.get(k))}
    env.update(HOME=str(home),USERPROFILE=str(home),CODEX_HOME=str(conf),TMPDIR=str(temp),
               TEMP=str(temp),TMP=str(temp),XDG_RUNTIME_DIR=str(private))
    if os.name=="nt":
        for k in ("APPDATA","LOCALAPPDATA"):
            folder=home/k
            folder.mkdir()
            env[k]=str(folder)
    command(["git","init","--quiet"],env,project)
    (conf/"config.toml").write_text("[projects."+json.dumps(str(project),ensure_ascii=False)+
            ']\ntrust_level = "trusted"\n[analytics]\nenabled = false\n',encoding="utf-8")

    def project_cmd(verb,*rest,data=None):
        return command([sys.executable,"-I",str(program),"project",verb,"--home",str(vault),
                        "--scope","sample",*rest],env,project,data)
    def admin(**args):
        return json.loads(project_cmd("admin",data=args))

    def stage(uid,phase,previous=None,*,rejected=False,**opts):
        entry={"id":uid,"op":"task","data":{"task":"hall","phase":phase,
               "previous":previous,"reason":"synthetic host trial",**opts}}
        base=admin(action="status")["version"]
        payload={"action":"submit","expected":base,"events":[entry]}
        if rejected:
            res=sp.run([sys.executable,"-I",str(program),"project","admin","--home",str(vault),
                        "--scope","sample"],env=env,cwd=project,timeout=50,capture_output=True,
                       input=json.dumps(payload).encode())
            ensure(res.returncode==1 and b"acceptance criteria not met" in res.stderr
                   and not res.stdout and admin(action="status")["version"]==base,
                   "unverified value did not block task acceptance atomically")
        else:
            admin(**payload)

    app_version=command([sys.executable,"-I",str(program),"--version"],env,project).decode().strip()
    print("Testing installed memorystrata.pyz "+app_version,flush=True)
    project_cmd("init")
    control=admin(action="config")
    control["config"]["rules"]["sample"]={"verification":"check current evidence before use"}
    admin(action="configure",policy=control["policy"],config=control["config"])
    target=project/".codex"/"config.toml"
    config=project_cmd("connect","--format","codex")
    target.write_bytes(config)
    hookfile=project/".codex"/"hooks.json"
    base=[sys.executable,"-I",str(program),"project","connect","--home",str(vault),
          "--scope","sample","--format","hooks","--root",str(project)]
    generated=sp.run(base,env=env,cwd=project,capture_output=True,timeout=50)
    hook_compatible=generated.returncode==0
    if hook_compatible:
        entry=json.loads(generated.stdout)
        ensure(set(entry["hooks"])=={"SessionStart","UserPromptSubmit"}, "unexpected hooks")
        hookfile.write_bytes(generated.stdout)
    else:
        ensure(os.name=="nt" and b"use the MCP argument array instead of a shell command" in generated.stderr,
               "valid synthetic project failed to generate hooks")
    setting=json.loads(command([*codex,"mcp","get","memorystrata","--json"],env,project))
    ensure(setting.get("enabled") and setting["transport"]["type"]=="stdio", "project config not loaded")
    print("Codex loaded the project-local stdio service",flush=True)
    day="2025-06-01"
    key="hall.color"
    opts={"day":day,"anchor":key}
    task={"level":"private","task":"hall"}
    note={"goal":"verify hall color","next":"verify the next receipt","ruled_out":"stale output",
          "constraints":"don't touch project files","pointers":"original reviewed fictional receipt"}
    stage("begin","active",goal="verify hall color",requirements={key:"blue"})
    with connected(codex,env,project,probe_hooks=hook_compatible) as first:
        startup=first.call("start",day=day,task="hall")
        ensure(startup["guidance"]["rules"]["verification"]=="check current evidence before use"
               and startup["tasks"][0]["missing"]==[key],"startup rules or task missing")
        s=first.call("suggest",id="blue",text="Use blue for the hall.",value="blue",**opts)
        ensure(s["status"]=="assessed" and first.call("read",**opts)["status"]=="absent",
               "missing proposal or an unreviewed claim was used")
        review=admin(action="review",anchor=key,when=day)
        admin(action="decide",anchor=key,when=day,ticket=review["ticket"],
              choose=s["claim"],reason="compared synthetic original")
        out=first.call("read",**opts)
        ensure(out["value"]=="blue" and first.call("check",pin=out["pin"],day=day)["status"]=="ready",
               "first host could not confirm")
        old=out["pin"]
        ensure(first.call("handoff",**task,content=note)["status"]=="ready",
               "first host could not checkpoint")
    print("First Codex process proposed; separate operator confirmed",flush=True)
    with connected(codex,env,project) as second:
        ensure(second.call("check",pin=old,day=day,expect_denied=True)["status"]=="denied","prior process pin reused")
        ensure(second.call("start",day=day,required=[key])["items"][0]["value"]=="blue",
               "second Codex process did not see confirmed value")
        ensure(second.call("handoff",**task)["content"]==note,"other host lost checkpoint")
        r=second.call("read",**opts)
        ensure(r["value"]=="blue" and second.call("check",day=day,pin=r["pin"])["status"]=="ready",
               "second process did not revalidate")
        before_change=r["pin"]
        ensure(second.call("suggest",id="green",text="The hall now uses green.",value="green",**opts)
               ["status"]=="assessed","new proposal not saved")
        r=second.call("read",**opts)
        ensure(r=={"status":"pending","reason":"verify_change","action_status":"verify_change"}
               and second.call("check",pin=before_change,day=day)["status"]=="pending",
               "unverified change did not stop use or redaction")
        ensure(second.call("tasks",day=day,**task)["items"][0]["missing"]==[key],
               "task view used a challenged value")
        stage("finish","completed","begin",rejected=True,confirm=True)
        review=admin(action="review",anchor=key,when=day)
        admin(action="decide",anchor=key,when=day,ticket=review["ticket"],
              choose=s["claim"],reason="checked the new conflicting fictional material")
        ensure(second.call("tasks",day=day,**task)["items"][0]["missing"]==[],
               "verified value did not restore eligibility")
        stage("finish","completed","begin",confirm=True)
        ensure(second.call("tasks",day=day,**task)["items"][0]["effective_phase"]=="completed",
               "reviewed task did not complete")
        ensure(second.call("handoff",**task,expect_denied=True)["status"]=="denied",
               "terminal task retained its checkpoint")
        cfg=admin(action="config")
        admin(action="pause",policy=cfg["policy"])
        ensure(second.call("read",expect_denied=True,**opts)["status"]=="denied","paused workspace still in use")
    ensure(target.read_bytes()==config and (not hook_compatible or hookfile.read_bytes()==generated.stdout),
           "client config changed unexpectedly")
    return {"result":"passed","synthetic":True,
            "project_hook_discovery":"untrusted_as_expected" if hook_compatible else "unsupported_windows_command_path",
            "native_hook_executions":0,"new_codex_processes":2,"model_turns":0,
            "app_version":app_version,"project_configuration":True,"cross_session_read_write":True,"task_handoff_and_confirmation":True,"pause_checked":True}


def cleanup_host_trial(folder):
    """Allow subprocess teardown to finish a final write before deleting fixtures."""
    for attempt in range(5):
        try:
            folder.cleanup()
            return
        except OSError as exc:
            if exc.errno not in (ENOTEMPTY, EEXIST) or attempt == 4:
                raise
            sleep(.1 * (attempt+1))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program",type=Path,required=True,help="trusted installed memorystrata.pyz")
    parser.add_argument("--node-entry",type=Path,help="trusted official npm Codex bin/codex.js; otherwise use codex on PATH")
    args=parser.parse_args()
    try:
        app=args.program.resolve(strict=True)
        codex=[which("node"),str(args.node_entry.resolve(strict=True))] if args.node_entry else [which("codex")]
        ensure(codex[0] and which("git"),"Codex/Node or Git not installed")
        tmp=TemporaryDirectory()
        try:
            report=run(Path(tmp.name).resolve(),app,codex)
        finally:
            cleanup_host_trial(tmp)
        print(json.dumps(report,sort_keys=True))
    except (RuntimeError,OSError,ValueError,KeyError,sp.SubprocessError) as exc:
        parser.exit(1,f"Host trial NOT verified: {exc}\n")
