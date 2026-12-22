"""用标准便携包与纯合成工作区验证不同宿主配置间的 stdio MCP 交接。"""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
from threading import Timer

if __package__:
    from .accept_project import EARLY, KEY, LATE, Trial, check, line
else:
    # python -I 不加入脚本目录；只引入同一受信检出中的既有夹具。
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from accept_project import EARLY, KEY, LATE, Trial, check, line


TASK = {"task": "adapter-handoff", "level": "private"}
REQUIRED = {"memory_start", "memory_suggest", "memory_read", "memory_check",
            "memory_handoff", "memory_tasks"}


def build(program):
    sp.run([sys.executable, "-I", str(Path(__file__).with_name("build_zipapp.py")), str(program)],
           capture_output=True, check=True, timeout=60)


def launch(trial, kind):
    config = trial.command("connect", None, "--format", kind)
    entry = config.get("mcpServers", {}).get("memorystrata", {})
    shape = {"command", "args"} | ({"type"} if kind == "claude-code" else set())
    expected = trial.args("mcp")
    check(set(config) == {"mcpServers"} and set(config["mcpServers"]) == {"memorystrata"}
          and set(entry) == shape and (kind != "claude-code" or entry["type"] == "stdio")
          and Path(entry["command"]).samefile(expected[0]) and entry["args"] == expected[1:],
          "生成的普通 stdio 进程配置不符")
    return [entry["command"], *entry["args"]]


@contextmanager
def session(argv, cwd, client):
    with sp.Popen(argv, cwd=cwd, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL) as proc:
        # 小型合成夹具仍设总时限，绝不在无法响应的宿主进程上无限等待。
        timer = Timer(180, proc.kill)
        timer.daemon = True
        timer.start()
        number = 0

        def rpc(method, *, notify=False, **params):
            nonlocal number
            frame = {"jsonrpc": "2.0", "method": method, "params": params}
            if not notify:
                number += 1
                frame["id"] = number
            proc.stdin.write(line(frame))
            proc.stdin.flush()
            if notify:
                return None
            data = proc.stdout.readline()
            check(data, "stdio MCP 在响应前断开")
            result = json.loads(data)
            check(result.get("jsonrpc") == "2.0" and result.get("id") == number
                  and "result" in result and "error" not in result, "stdio MCP 响应不符")
            return result["result"]

        def call(tool, **args):
            result = rpc("tools/call", name=f"memory_{tool}", arguments=args)
            payload = json.loads(result["content"][0]["text"])
            check(result.get("isError") is (payload.get("status") in ("denied", "budget_exceeded")),
                  "正文业务状态与 MCP 工具错误标志不一致")
            return payload

        try:
            hello = rpc("initialize", protocolVersion="2025-11-25", capabilities={},
                        clientInfo={"name": client, "version": "1"})
            check(hello["protocolVersion"] == "2025-11-25", "协商的协议版本不符")
            rpc("notifications/initialized", notify=True)
            names = {item["name"] for item in rpc("tools/list")["tools"]}
            check(REQUIRED <= names and names.isdisjoint(
                {"memory_decide", "memory_submit", "memory_pause", "memory_configure"}),
                "工具清单越过普通权限或缺少必要工具")
            yield call
            proc.stdin.close()
            check(proc.wait(timeout=10) == 0, "stdio MCP 未正常退出")
        finally:
            # 先回收再取消计时器；进程异常也不会保留子进程。
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            timer.cancel()


def event(uid, phase, previous=None, **extra):
    return {"id": uid, "op": "task", "data":
            {"task": TASK["task"], "phase": phase, "reason": "合成交接夹具",
             "previous": previous, **extra}}


def verified(call, value, day=LATE):
    result = call("read", anchor=KEY, day=day)
    check(result.get("status") == "ready" and result.get("value") == value
          and call("check", day=day, pin=result["pin"]) == {"status": "ready"},
          "本会话未独立核验已采信事实")
    return result["pin"]


def scenario(trial):
    initial = trial.command("init")
    check(initial["authority"] == "markdown-git", "合成夹具未使用 Git 权威")
    a_argv, b_argv = launch(trial, "claude-code"), launch(trial, "antigravity")
    trial.publish(event("begin", "active", goal="从另一个宿主续接", requirements={KEY: "green"}))
    first = {"id": "choose-blue", "anchor": KEY, "day": EARLY, "value": "blue",
             "text": "从四月一日开始采用 blue。"}
    note = {"goal": "验证双进程交接", "next": "复核本次使用的事实",
            "ruled_out": "不复用旧会话凭据", "constraints": "离线合成数据",
            "pointers": "合成夹具第一阶段通过，下一阶段回放变更"}
    updated = {**note, "next": "等待新变更采信再完成"}
    completed = event("finish", "completed", "begin", confirm=True)

    with session(a_argv, trial.work, "claude-code-fixture") as a:
        check(a("start", day=LATE)["status"] == "selected", "宿主 A 启动未取得上下文")
        proposal = a("suggest", **first)
        check(proposal.get("status") == "assessed"
              and a("read", day=LATE, anchor=KEY) == {"status": "absent"}, "未确权候选进入正式读")
        trial.decide(EARLY, proposal["claim"])
        pin_a = verified(a, "blue")
        handoff = a("handoff", **TASK, content=note)
        check(handoff.get("status") == "ready" and handoff.get("content") == note,
              "宿主 A 未写入五字段交接")
        with session(b_argv, trial.work, "antigravity-fixture") as b:
            check(b("start", day=LATE, task=TASK["task"])["status"] == "selected",
                  "宿主 B 独立启动失败")
            pin_b = verified(b, "blue")
            check(pin_a != pin_b and b("check", day=LATE, pin=pin_a)["status"] != "ready",
                  "会话凭据被错误继承")
            read = b("handoff", **TASK)
            check(read == handoff, "宿主 B 未获得同一工作记忆")
            write = b("handoff", **TASK, previous=read["version"], content=updated)
            check(write.get("status") == "ready" and write.get("content") == updated
                  and write["version"] != read["version"] and a("handoff", **TASK) == write,
                  "宿主 B 未按版本更新下一步")
            check(a("handoff", **TASK, previous=read["version"], content=note)["status"] == "denied",
                  "旧交接版本覆盖了较新的下一步")

            change = b("suggest", id="choose-green", anchor=KEY, day=LATE, value="green",
                       text="从四月二日开始改用 green。")
            check(change.get("status") == "assessed", "未提交合成变更")
            for call, old_pin in ((a, pin_a), (b, pin_b)):
                check(call("read", day=LATE, anchor=KEY) ==
                      {"status": "pending", "reason": "verify_change", "action_status": "verify_change"}
                      and call("check", day=LATE, pin=old_pin)["status"] == "pending",
                      "待核变更没有撤回旧值或许可")
            trial.publish(completed, fails=True)
            trial.decide(LATE, change["claim"])
            pin_a, pin_b = verified(a, "green"), verified(b, "green")
            verified(b, "blue", day=EARLY)
            history = trial.admin("history", anchor=KEY)["timeline"]
            check([item["value"] for item in history] == ["blue", "green"], "持久双时序未保留")

            policy = trial.admin("config")["policy"]
            paused = trial.admin("pause", policy=policy)
            check(paused.get("paused") is True, "合成工作区未停用")
            for call, pin in ((a, pin_a), (b, pin_b)):
                check(call("check", day=LATE, pin=pin) == {"status": "denied"}
                      and call("handoff", **TASK) == {"status": "denied"}, "旧会话仍可访问")
            resumed = trial.admin("resume", policy=paused["policy"])
            check(resumed.get("paused") is False
                  and a("read", day=LATE, anchor=KEY) == {"status": "denied"}
                  and b("read", day=LATE, anchor=KEY) == {"status": "denied"},
                  "恢复后旧会话意外复活")

    with session(b_argv, trial.work, "fresh-antigravity-fixture") as fresh:
        verified(fresh, "green")
        check(fresh("handoff", **TASK) == write, "恢复后的新会话未收到原交接")
        trial.publish(completed)
        check(fresh("tasks", **TASK, day=LATE)["items"][0]["effective_phase"] == "completed"
              and fresh("handoff", **TASK) == {"status": "denied"}
              and not any((trial.home/"work").iterdir()), "任务终止未清理工作记忆")
        check(trial.admin("history", anchor=KEY)["timeline"] == history, "任务结束破坏持久事实历史")
    check(not any(trial.work.iterdir()), "合成项目目录被修改")
    return {
        "result": "passed", "synthetic": True, "protocol": "stdio MCP",
        "fixture_configurations": ["claude-code", "antigravity"], "real_harnesses": [],
        "model_calls": 0, "manual_decisions": trial.decisions,
        "checks": ["portable_launches", "operator_confirmation", "five_field_handoff",
                   "separate_session_verification", "versioned_handoff_replacement",
                   "pending_change_withholds_old_value", "revoked_sessions_stay_denied",
                   "cleanup_preserves_fact_history", "project_directory_unchanged"],
    }


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Unknown arguments can be private paths; do not echo them to CI logs.
        self.exit(2, "参数错误；仅接受可选的 --program 和可信本地 .pyz。\n")


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--program", type=Path,
                        help="复用可信本地构建的 .pyz；省略时从当前检出构建。工作区总是新建的合成夹具。")
    supplied = parser.parse_args(argv).program
    try:
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            if supplied is None:
                program = root/"memorystrata.pyz"
                build(program)
            else:
                # A UNC path can try remote authentication just by resolving it.
                check(not str(supplied).replace(chr(92), "/").startswith("//"), "只接受本地程序")
                program = supplied.resolve(strict=True)
                check(program.is_file() and program.suffix == ".pyz", "需要可信的本地便携包")
            result = scenario(Trial(root, program))
    except (RuntimeError, OSError, ValueError, KeyError, IndexError, sp.SubprocessError):
        print("合成双进程验收失败；未输出工作区内容、路径或回执。", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
