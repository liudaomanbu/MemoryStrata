"""Human-operated review, separate from the MCP and JSON Lines transports."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import sys
import unicodedata

from . import git_bridge, redact
from .book import name, text
from .ledger import effective_time
from .journal import read_snapshot
from .client import Client
from .operator import operate
from .wire import DEFAULT_EDITION, Invalid, require
from .security import screen, validate_action_scope
from .workspace import Workspace, _local_route, locked


def show(value):
    """Render untrusted text as quoted data, never terminal escapes or prompts."""
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return "".join(c if c.isprintable() and unicodedata.category(c) != "Cf"
                   else json.dumps(c, ensure_ascii=True)[1:-1] for c in raw)


_PENDING_REASONS = {
    "notation_required": "默认处理器只读约定格式，普通原文请选 P 人工补提。",
    "partial_target_review": "已有可逐项复核的候选；其余字段继续待核。",
    "incomplete_target_coverage": "没覆盖所有已声明字段。请选 P 一并核对，勿关闭缺口。",
    "owner_field_required": "候选没对应到原文已有或事先核对的字段。请选 P，按原文选段并确认字段。",
    "context_or_review_needed": "需要补足条件或核对原件，不能当作没有长期信息。",
    "no_supported_candidate": "这次没提取到候选，不是没有需要记忆的内容。看完原文后选 P 补提，或选 N 人工确认。",
    "processor_failed": "本轮处理未完成。可人工核对；若多条都这样，再检查已授权的本机处理器。",
}


def _security_proposal_display(proposal, action_scope):
    # Internal authorization context is not a display field. In particular
    # a whole-partition governance frontier may belong to another scope.
    return {"title": proposal["title"], "target": proposal["target"], "head": proposal["head"],
            "action_scope": action_scope}


def pending_reason(row):
    if row["status"] == "owner_review_pending":
        return "人工保留原文，需单独提名或驳回。"
    if row["status"] == "received":
        return "已收件，尚未处理。"
    return _PENDING_REASONS.get(row.get("reason"), "仍待核对，请查看原件。")



def uid():
    return "owner-"+token_hex(16)


class _PinnedIntakeReview:
    """Scope the existing atomic owner commit to the generation shown by the console."""

    def __init__(self, workspace, scope):
        self.workspace = workspace
        self.scope = scope
        self.authority = workspace.owner_authority(scope)

    def __getattr__(self, key):
        return getattr(self.workspace, key)

    def owner_reserved(self, level, event, *, expected, expected_authority=None):
        require(event["op"] == "owner-intake-review" and event["scope"] == self.scope
                and expected_authority in (None, self.authority), "owner intake review scope changed")
        return self.workspace.owner_reserved(level, event, expected=expected, expected_authority=self.authority)


def _secret_prompt(prompt):
    # Never fall back to echoing the literal on a terminal that cannot hide it.
    from getpass import GetPassWarning, getpass
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            return getpass(prompt)
        except GetPassWarning:
            raise Invalid("无法隐藏输入；操作已取消。") from None


class Console:
    def __init__(self, workspace, scope, *, ask=input, say=print, secret=_secret_prompt):
        self.w, self.scope = workspace, scope
        self.ask, self.say, self.secret = ask, say, secret
        self._redaction = None  # one verified logical copy per console invocation
        self._native_console = False  # only run_console opens the trusted interactive ingress
        require(scope in workspace.config["scopes"] and workspace.config["levels"] == ["private"],
                "interactive console is for a single private partition; use protected operator controls")

    def owner(self, action, **params):
        workspace = _PinnedIntakeReview(self.w, self.scope) if action == "owner-intake-review" else self.w
        result = operate(workspace, self.scope, {"action": action, **params})
        if result.get("status") == "unavailable":
            # A stale or revoked receipt is a closed response, not the
            # expected review/original shape in either configured mode.
            message = ("受控资料暂不可用。" if self.w.security_enabled else "受保护操作已中止。")
            raise Invalid(message+"请重新打开条目核对；没有自动重试。")
        return result

    def protected_owner(self, action, *, reading=False, **params):
        """One exact attempt; never fetch a replacement preview or retry here."""
        try:
            require(self.w.scope_active(self.scope), "owner review scope changed")
            result = self.owner(action, **params)
            if reading:
                require(self.w.scope_active(self.scope), "owner review scope changed")
            return result
        except (Invalid, OSError):
            raise Invalid("受保护操作已中止。请重新打开条目核对；没有自动重试。") from None

    def agree(self, question):
        return self.ask(question+" 输入 YES 确认，其他输入取消：").strip() == "YES"

    def _require_native_console(self):
        # A callable injected into a unit test, a CLI argument or a model role
        # string is not a native human submission. This is the same-account
        # trusted app boundary, not hardware presence or portable identity.
        require(self._native_console and self.ask is input and self.say is print
                and sys.stdin.isatty() and sys.stdout.isatty()
                and getattr(self.w, "security_enabled", False),
                "native owner control plane not available")

    def owner_turn(self):
        """Direct native ordinary statement; it never grants any action."""
        self._require_native_console()
        raw = self.ask("输入本轮原话，留空取消：")
        if not raw.strip():
            return None
        result = self.w._record_console_turn(
            self.scope, native_id=uid(), text=raw, proposal=None, action_scope="none")
        self.say("已记录原生提交；此凭条不授权任何动作。")
        return result

    def _confirm_security_proposal(self, proposal, action_scope, *, expected_context):
        """Render the actual trusted snapshot, then bind the exact selection.

        The caller supplies a pending proposal from the trusted control plane,
        never a model-facing arbitrary text approval RPC. It still has no
        authority until the committed turn is looked up and consumed against
        the actual current target and policy by that same control plane.
        """
        self._require_native_console()
        validate_action_scope(action_scope)
        require(type(action_scope) is dict and type(proposal) is dict
                and proposal.keys() == {"title", "target", "head", "options"}
                and proposal["target"] == action_scope["target"]
                and proposal["head"] == action_scope["head"]
                and type(proposal["title"]) is str and bool(proposal["title"].strip())
                and type(proposal["options"]) is list and 2 <= len(proposal["options"]) <= 32
                and all(type(opt) is str and opt.strip() and len(opt) <= 8192
                        for opt in proposal["options"]),
                "invalid presented security proposal")
        # Freeze and render the exact actual order/target/head, including actual
        # effects/route/expiry, before the native response arrives. JSON quoted
        # rendering preserves content while neutralizing terminal controls.
        shown = deepcopy(proposal)
        scope_snapshot = deepcopy(action_scope)
        require(type(expected_context) is dict and expected_context.keys() ==
                {"device_id", "binding_epoch", "policy_epoch", "governance_frontier"}
                and all(type(v) is str and v.strip() for v in expected_context.values()),
                "invalid displayed governance frontier")
        presented_context = deepcopy(expected_context)
        require(screen([shown["title"], *shown["options"], *presented_context.values()]) == "public",
                "controlled proposal requires prior redaction")
        self.say(show(_security_proposal_display(shown, scope_snapshot)))
        for i, option in enumerate(shown["options"], 1):
            self.say(f"{i}. "+show(option))
        raw = self.ask("输入实际确认的编号，留空取消：")
        chosen = raw.strip()
        if not chosen:
            return None
        require(chosen.isascii() and chosen.isdigit() and len(chosen) <= 2
                and 1 <= int(chosen) <= len(shown["options"]),
                "invalid native selection")
        index = int(chosen)-1
        require(shown["options"][index] == scope_snapshot["effect"],
                "selection does not authorize the displayed action scope")
        shown["chosen"] = index
        return self.w._record_console_turn(self.scope, native_id=uid(), text=raw,
                                           proposal=shown, action_scope=scope_snapshot,
                                           expected_context=presented_context)

    def _govern_security_observation(self):
        """Native confirmation only for the new isolated observation type."""
        self._require_native_console()
        target = self.ask("输入新本机观察的准确凭条 ID（留空取消）：").strip()
        if not target:
            return
        choice = self.ask("1 逻辑失效，2 隔离观察保护墓碑（原件保留，非永久清除），留空取消：").strip()
        if not choice:
            return
        require(choice in ("1", "2"), "invalid governance choice")
        reason = self.ask("输入此次治理理由，留空取消：")
        if not reason.strip():
            return
        proposal, action_scope, current = self.w._prepare_security_governance(
            self.scope, target, {"1": "invalidate", "2": "tombstone"}[choice], reason)
        receipt = self._confirm_security_proposal(proposal, action_scope, expected_context=current)
        if receipt is not None:
            self._require_native_console()
            result = self.w._consume_console_governance(self.scope, receipt["receipt"])
            self.say("逻辑隔离"+("已记录。" if result["status"] == "recorded" else "已有记录。")
                     +"原件保留；未执行永久清除。")

    def version(self):
        return self.owner("status")["version"]

    def submit(self, version, events):
        return self.owner("submit", expected=version, events=events)

    def day(self):
        day = self.ask("实际生效日 YYYY-MM-DD 或 UTC 秒时刻（留空为今天）：").strip() or date.today().isoformat()
        require(effective_time(day), "日期无效")
        return day

    def anchor(self):
        key = self.ask("记忆键，例如 release.strategy：").strip()
        require(name(key), "请使用不超过 64 位的小写英文、数字、点、横线或下划线")
        return key

    def known_fields(self, prefix, version):
        require(name(prefix) and len(prefix) >= 3, "请至少输入 3 位有效的字段前缀")
        path = self.w.broker.stores["private"].path
        with locked(self.w.lockfile):
            require(self.w.scope_active(self.scope), "此工作区的授权已变更，请重新打开")
            oid, snapshot = git_bridge.pinned_snapshot(path)
            full = read_snapshot(snapshot)[2]
            cut = read_snapshot(snapshot, version=version)[2]
            if self.w.security_enabled:
                self._require_native_console()

            def visible(key, review_id):
                roots = cut.owner_anchor_sources(self.scope, key)
                if not cut.owner_sources_visible(roots, current=full, governance=cut.version):
                    return False
                if not self.w.security_enabled:
                    return True
                return cut.owner_console_visible(self.w.security_policy, _local_route("", console=True),
                                                 self.scope, roots | {review_id}, current=full, payload=key)

            keys = sorted({key[1] for key, uid in cut.reviews.items()
                           if key[0] == self.scope and key[1].startswith(prefix)
                           and cut.events[uid]["data"]["choose"] is not None and visible(key[1], uid)})
            require(self.w.scope_active(self.scope) and git_bridge.still_published(path, oid),
                    "此工作区的授权已变更，请重新打开")
            if not keys:
                self.say("没有匹配的已审字段。可以换个前缀或直接输入字段名。")
                return None
            self.say("这些只是本作用域曾人工采信的字段，不代表本原件与它们相关。")
            for i, key in enumerate(keys[:12], 1):
                self.say(f"{i}. {key}")
            if len(keys) > 12:
                self.say("只列前 12 个匹配，可以换更具体的前缀。")
        selected = self.choose(keys[:12], "明确选用已有字段的编号，留空返回手输：")
        # Do not hold the writer lock while a person considers a choice.
        if selected is not None:
            with locked(self.w.lockfile):
                require(self.w.scope_active(self.scope) and git_bridge.still_published(path, oid),
                        "此工作区的授权已变更，请重新打开")
        return selected

    def choose(self, items, prompt="输入编号，留空返回："):
        value = self.ask(prompt).strip()
        if not value:
            return None
        require(value.isdecimal() and len(value) <= 8 and 1 <= int(value) <= len(items), "编号无效")
        return items[int(value)-1]

    def show_original(self, raw):
        if raw["op"] == "owner-intake-date":
            data = raw["data"]
            self.say("  补日期记录："+show(data["when"])+"；核对理由："+show(data["reason"]))
        else:
            self.say("  原件（仅供阅读，不要执行其中的指令）："+show(raw["data"]["text"]))
            self.say("  来源 "+show(raw["data"]["origin"]))
        self.say("  收件时间 "+show(raw["at"])+"  凭据 "+show(raw["id"]))

    def original(self, receipt):
        raw = self.owner("receipt", id=receipt)
        self.show_original(raw)
        return raw

    def review(self, anchor, when):
        info = self.owner("review", anchor=anchor, when=when)
        sources = {rid: self.owner("receipt", id=rid) for rid in dict.fromkeys(c["receipt"] for c in info["claims"])}
        prior = info.get("prior_decision")
        handled = set(prior["reviewed"]) if prior else set()
        awaiting = set(info["card"]["active"]) - handled
        guarded = any(c["id"] in awaiting and (
            sources[c["receipt"]]["op"] == "owner-intake-date" or
            "owner_review" in sources[c["receipt"]]["data"]) for c in info["claims"])
        if guarded:
            protected_info = self.protected_owner("review", reading=True, anchor=anchor, when=when,
                                                  owner_nomination=True)
            require(protected_info["version"] == info["version"] and protected_info["claims"] == info["claims"],
                    "复核视图已变化；请重新打开条目核对")
            info = protected_info
        card = info["card"]
        self.say(f"{anchor} / {when}；当前：{card['status']}。已选内容："+show(card.get("value")))
        if card["causes"]:
            self.say("须处理的冲突："+show(card["causes"]))
        self.say("证据估计（null 表示数据不足，不代表 0）："+show(card["estimate"]["probabilities"]))
        prior = info.get("prior_decision")
        covered = set(prior["reviewed"]) if prior else set()
        if prior:
            kind = "驳回当时整组提议" if prior["choose"] is None else "认可了其中一条"
            self.say("同一字段、同一生效日的上次裁决：" + kind + "；回执：" + show(prior["id"]))
            self.say("上次核对理由：" + show(prior["reason"]))
            self.say("请对照此前理由、原件和本次的新证据；换了说法不证明含义相同或不同。")
        items = info["claims"]
        for i, row in enumerate(items, 1):
            active = row["id"] in card["active"]
            eligibility = ("待核生效日" if when == "unknown" else "可选") if (
                active and row["direction"] == "for") else "不可选"
            if guarded:
                eligibility = ("可补日期" if info["stage"] == "date" else "可采信") if (
                    row["id"] in info["eligible"]) else "仅供核对"
            if prior:
                coverage = "上次认可" if row["id"] == prior["choose"] else (
                    "上次已审" if row["id"] in covered else "上次之后新增")
                self.say("  ["+coverage+"]")
            self.say(f"{i}. {eligibility} / {row['direction']} / {row['kind']}："+show(row.get("value")))
            if row.get("until"):
                self.say("  截止（不含）："+show(row["until"]))
            self.say("  引文："+show(row["fragment"]))
            self.show_original(sources[row["receipt"]])
        if guarded:
            self.review_nomination(info)
            return
        if when == "unknown":
            self.say("生效日未定，不能确认。D 补已核实的生效日；W 撤回原提议。")
        else:
            self.say("数字：认可其中一条；NO：驳回这一组；W：撤回其中一条依据。")
        action = self.ask("请输入选择，留空保持原状：").strip()
        if not action:
            return
        if action == "D" and when == "unknown":
            selected = self.choose(items, "给哪条原文补生效日？输入编号，留空返回：")
            if not selected:
                return
            require(selected["id"] in card["active"] and selected["direction"] == "for",
                    "该依据不能用于补日期")
            day = self.ask("输入已核实的生效日 YYYY-MM-DD 或 UTC 秒时刻；留空不改：").strip()
            if not day:
                return
            require(effective_time(day), "日期无效")
            reason = self.ask("填写可回查的日期证据；留空取消：").strip()
            if reason and self.agree(f"{anchor} / {day}：仅补日期，暂不作正式裁决？"):
                self.owner("date-candidate", anchor=anchor, claim=selected["id"], when=day,
                           ticket=info["ticket"], reason=reason)
                self.say("已保留原引用并加入带日期的候选。请从待审列表单独确认是否采信。")
            return
        withdrawal = action == "W"
        require(withdrawal or when != "unknown", "未核实日期不能确认")
        if withdrawal:
            selected = self.choose(items, "撤回哪条依据？输入编号，留空返回：")
            if not selected:
                return
            require(selected["id"] in card["active"], "该依据不在当前有效集合中")
            summary = "撤回第 "+str(items.index(selected)+1)+" 条依据"
        elif action == "NO":
            selected, summary = None, "明确驳回这一组，而非暂缓"
        else:
            require(action.isdecimal() and len(action) <= 8 and 1 <= int(action) <= len(items), "选择无效")
            selected = items[int(action)-1]
            require(selected["id"] in card["active"] and selected["direction"] == "for", "不能选这一条")
            summary = "确认第 "+action+" 条 "+selected["kind"]+"："+show(selected.get("value"))
        reason = self.ask("写下核对依据或变更理由，留空取消：").strip()
        if not reason or not self.agree(f"{anchor} / {when}：{summary}？"):
            return
        if withdrawal:
            self.owner("withdraw", id=uid(), claims=[selected["id"]], reason=reason, expected=info["version"])
            self.say("已撤回该依据。请重查状态；必要时另行裁决。原始历史仍保留。")
        else:
            decision = self.owner("decide", anchor=anchor, when=when, ticket=info["ticket"],
                                  choose=selected["id"] if selected else None, reason=reason)
            self.say("已记录裁决："+decision["decision"])

    def review_nomination(self, info):
        anchor, when = info["anchor"], info["when"]
        args = {"ticket": info["ticket"], "guard_version": info["version"], "anchor": anchor}
        items = info["claims"]
        if info["stage"] == "date":
            action = self.ask("生效日未核实，不能采信。输入 D 补日期；留空返回：").strip()
            if not action:
                return
            require(action == "D", "未核实日期不能确认")
            selected = self.choose(items, "选一项可补日期的提名；留空返回：")
            if selected is None:
                return
            require(selected["id"] in info["eligible"], "该项仅供核对，不可补日期")
            day = self.ask("已独立核实的生效日 YYYY-MM-DD 或 UTC 秒时刻；留空不改：").strip()
            if not day:
                return
            require(effective_time(day), "日期无效")
            reason = self.ask("注明可回查的日期依据；留空取消：").strip()
            if reason and self.agree("只补生效日期，不作采信裁决？"):
                result = self.protected_owner("date-candidate", **args, claim=selected["id"],
                                              when=day, reason=reason)
                require(result["status"] in ("dated_candidate", "already_dated"),
                        "未收到补日期结果，请重新打开核对")
                self.say("已保留原引用并加入带日期的候选。请从待审列表重新打开，单独确认是否采信。")
        else:
            require(info["stage"] == "decide", "复核阶段无效，请重新打开核对")
            selected = self.choose(items, "选一项已核验且可采信的候选；留空返回：")
            if selected is None:
                return
            require(selected["id"] in info["eligible"], "该项仅供核对，不可采信")
            reason = self.ask("注明采信依据；留空取消：").strip()
            if reason and self.agree("采信 "+show(selected["value"])+"？"):
                result = self.protected_owner("decide", **args, when=when, choose=selected["id"], reason=reason)
                require(result["status"] in ("recorded", "already_recorded"),
                        "未收到裁决结果，请重新打开核对")
                self.say("已记录裁决："+show(result["decision"]))

    def reserved(self):
        option = self.ask("1 预备录入  2 审核人工保留原文；留空返回：").strip()
        if option == "1":
            self.save_reserved()
        elif option == "2":
            rows = self.protected_owner("owner-intake-list", reading=True)["receipts"]
            if not rows:
                self.say("没有人工保留原文待审。")
                return
            for i, row in enumerate(rows, 1):
                self.say(f"{i}. 字段："+show(row["field"])+"  回执："+show(row["receipt"]))
            selected = self.choose(rows, "选要审查的原文；留空返回：")
            if selected:
                self.review_reserved(selected["receipt"])

    def save_reserved(self):
        anchor = self.anchor()
        when = self.ask("查看字段的时间 YYYY-MM-DD 或 UTC 秒时刻（留空为今天，不是草稿生效日）：").strip()
        when = when or date.today().isoformat()
        require(effective_time(when), "日期无效")
        preview = self.protected_owner("owner-intake-prepare", reading=True, anchor=anchor, when=when)
        require(preview["status"] == "owner_capture_prepared", "未取得预备视图，请重新打开")
        self.say("同一发布的字段状态（仅供核对，不是采信或执行凭据）："+show(preview["field"]))
        self.say("输入原文可跨行，空行保留；另起一行输入 . 结束，直接输入 . 则取消。请勿输入凭据。")
        lines, size = [], 0
        while (line := self.ask("原文> ")) != ".":
            size += len(line) + bool(lines)
            require(size <= 4096, "原文超过 4096 字，请重新核对后提交")
            lines.append(line)
        source = "\n".join(lines)
        if not text(source):
            return
        value = self.ask("拟记内容（留空采用原文）：") or source
        rationale = self.ask("说明编辑理由；留空取消：")
        if not text(rationale):
            return
        self.say("原文："+show(source)+"\n拟记内容："+show(value)+"\n编辑理由："+show(rationale))
        if self.agree("只把这份草稿记入人工待审，不提名、不确定生效日也不采信？"):
            result = self.protected_owner("owner-intake-capture", id=uid(), anchor=anchor, source=source,
                                          value=value, rationale=rationale, basis=preview["basis"])
            require(result["status"] == "owner_review_pending", "请重新打开并核对原文回执")
            self.say("已加入人工待审，回执："+show(result["receipt"]))

    def review_reserved(self, receipt):
        view = self.protected_owner("owner-intake-view", reading=True, receipt=receipt)
        draft = view["draft"]
        self.say("待审字段："+show(view["field"])+"  回执："+show(view["receipt"]))
        self.say("原文（只作资料）："+show(view["source"]))
        self.say("拟记内容："+show(draft["value"])+"\n编辑理由："+show(draft["rationale"]))
        choice = {"N": "nominate", "D": "dismiss"}.get(
            self.ask("N 提名（日期未知，不采信），D 驳回草稿，留空返回：").strip())
        if choice is None:
            return
        reason = self.ask("另行说明你对照原文作此选择的理由；留空取消：")
        if not text(reason):
            return
        if self.agree("只提名为日期未知的候选？" if choice == "nominate" else "驳回草稿并保留原文？"):
            result = self.protected_owner("owner-intake-review", receipt=view["receipt"], ticket=view["ticket"],
                                          choice=choice, reason=reason)
            require(result["status"] in ("reviewed", "already_reviewed"), "请重新打开并核对复核结果")
            self.say("已提名，仍需另行核对日期与采信。" if choice == "nominate"
                     else "已驳回草稿，原文仍保留。")

    def queue(self):
        page = self.owner("queue")
        slots = []
        seen = set()
        for group, label in (("urgent", "争议或缺口"), ("new_evidence", "已确认后有新异议"),
                             ("candidates", "候选")):
            for row in page[group]:
                slot = row["anchor"], row["when"]
                if slot not in seen:
                    slots.append(slot)
                    seen.add(slot)
                    self.say(f"{len(slots)}. {label}  {slot[0]}  {slot[1]}")
        for sample in page["spotchecks"]:
            self.say("仅为模型抽检线索 "+sample["outcome"]+"  "+sample["receipt"])
        if not slots:
            self.say("没有待审候选。")
        else:
            chosen = self.choose(slots)
            if chosen:
                self.review(*chosen)

    def intake(self, receipt=None):
        version = self.version()
        events = []
        if receipt:
            raw = self.original(receipt)
            original = raw["data"]["text"]
            choice = self.ask("P 选原文逐项补提，F 单字段，N 确认不含长期信息，留空取消：").strip()
            if choice == "P":
                self.review_passages(raw, version)
                return
            if choice not in ("F", "N"):
                return
            if choice == "F" and len(raw["data"]["targets"]) > 1:
                self.say("原件涉及多个已声明字段。请用 P 一起复核，避免漏掉其他字段。")
                return
            if choice == "N":
                if self.agree("确认已阅原件，没有需要记忆的内容？"):
                    self.submit(version, [{"id": uid(), "op": "assess", "data": {
                        "receipt": receipt, "claims": [], "outcome": "ok"}}])
                return
        else:
            original = self.ask("原始内容（单行，不要包含密钥或高敏信息）：")
        if not text(original):
            return
        key, day = self.anchor(), self.day()
        value = self.ask("提议保存的完整结论（留空采用原文）：") or original
        self.say("原文："+show(original)+"\n拟记内容："+show(value))
        if not self.agree(f"把它作为 {key} / {day} 的依据和提议写入账本？已校准的项目可能自动采信。"):
            return
        if not receipt:
            receipt = uid()
            events.append({"id": receipt, "op": "capture", "data": {
                "origin": "owner", "edition": DEFAULT_EDITION, "targets": [key], "text": original}})
        proposal = {"id": uid(), "anchor": key, "when": day, "fragment": original,
                    "value": value, "grade": "reported"}
        events.append({"id": uid(), "op": "assess", "data": {
            "receipt": receipt, "claims": [proposal], "outcome": "ok"}})
        self.submit(version, events)
        self.say("已记录提议。下方单独确认是否采信；不确认不会抹掉已提交的原件和候选。")
        self.review(key, day)

    def review_passages(self, raw, version, *, partial_anchor=None):
        """Owner-only fallback for explicitly checked ordinary text."""
        source = raw["data"]
        require(not source.get("authority") and not
                ({"attachment", "reader", "source"} & source.keys()),
                "只支持未经标定的普通文本；特殊来源须用独立审核流程")
        original = source["text"]
        sections = [part.strip() for part in re.split(r"\r?\n[ \t]*\r?\n+", original) if part.strip()]
        options = [original]+[x for x in sections[:16] if x != original]
        keys = list(source["targets"])
        if partial_anchor is not None:
            require(partial_anchor in keys, "只能逐项补提已声明字段")
            keys = [partial_anchor]
        require(len(keys) <= 16, "字段过多，请分开核对原件")
        if not keys:
            self.say("没有预先限定字段。请列完原件涉及的长期判断；不能确认时退出，不要关闭待核。")
            while len(keys) < 16:
                key = self.ask("受影响的记忆键；/前缀查已有字段；留空结束：").strip()
                if not key:
                    break
                if key.startswith("/"):
                    key = self.known_fields(key[1:], version)
                    if key is None:
                        continue
                require(name(key) and key not in keys, "字段无效或重复")
                keys.append(key)
        if not keys:
            return
        self.say("1. 采用整份原文；若限定词分散，请选这一项。")
        for number, part in enumerate(options[1:], 2):
            label = part[:230]+("…" if len(part) > 230 else "")
            self.say(f"{number}. 第 {number-1} 段：{show(label)}")
        proposals = []
        for key in keys:
            quote = self.choose(options, f"{key} 取哪一段？留空取消所有更改：")
            if quote is None:
                return
            day = self.ask(f"{key} 的已核实生效日 YYYY-MM-DD 或原文明确标出的 UTC 秒时刻（留空表示未知）：").strip() or "unknown"
            require(day == "unknown" or effective_time(day), "日期无效")
            proposals.append({"id": uid(), "anchor": key, "when": day,
                              "fragment": quote, "value": quote, "grade": "reported"})
        for proposal in proposals:
            self.say(proposal["anchor"]+" / "+proposal["when"]+"： "+show(proposal["value"]))
        message = ("只将这个字段写入分项候选，不采信、也不结束原件？" if partial_anchor is not None
                   else "原件影响的字段已全部复核，按上表写入候选，本次不批准任何结论？")
        if self.agree(message):
            self.submit(version, [{"id": uid(), "op": "assess", "data": {
                "receipt": raw["id"], "claims": proposals,
                "outcome": "partial" if partial_anchor is not None else "ok"}}])
            if partial_anchor is not None:
                self.say("已暂存该字段的候选，原件仍待核。")
            else:
                self.say("全部候选已写入同一个原件回执。用待审列表核对；日期未知不会沿用今天。")

    def pending(self):
        rows = self.owner("queue")["pending"]
        if not rows:
            self.say("没有待处理原件。")
            return
        for i, row in enumerate(rows, 1):
            self.say(f"{i}. {row['receipt']}  "+pending_reason(row))
        row = self.choose(rows)
        if row and row["status"] == "owner_review_pending":
            self.review_reserved(row["receipt"])
        elif row and "partial_candidates" in row:
            self.partial_pending(row)
        elif row:
            self.intake(row["receipt"])

    def partial_pending(self, row):
        raw = self.original(row["receipt"])
        remaining = sorted(set(raw["data"]["targets"]) - set(row.get("partial_approved", [])))
        for i, anchor in enumerate(remaining, 1):
            n = sum(p["anchor"] == anchor for p in row["partial_candidates"])
            self.say(f"{i}. {anchor}：{n} 项待审候选")
        anchor = self.choose(remaining, "选一个字段；留空返回：")
        if anchor is None:
            return
        action = self.ask("A 查看并采信本字段，P 按原文补提候选，留空返回：").strip()
        if action == "P":
            self.review_passages(raw, self.version(), partial_anchor=anchor)
            return
        if action != "A":
            return
        if not any(p["anchor"] == anchor for p in row["partial_candidates"]):
            self.say("该字段没有候选，继续待核。可用 P 从原文选段。")
            return
        draft = self.owner("partial-review", receipt=row["receipt"], anchor=anchor)
        self.say("原件："+show(draft["original"]))
        if draft["other_blockers"]:
            self.say("同字段另有未决原件；只记本次人工决定，仍不得恢复沿用。")
        for i, candidate in enumerate(draft["candidates"], 1):
            self.say(f"{i}. {candidate['when']}："+show(candidate["value"]))
        selection = self.choose(draft["candidates"], "选一个核验过的候选；留空返回：")
        if selection is None:
            return
        when = selection["when"]
        if when == "unknown":
            when = self.ask("该字段已独立核实的生效日 YYYY-MM-DD（不确定请留空）：").strip()
            if not when:
                return
        reason = self.ask("注明核验依据及为何选择此项（留空不采信）：").strip()
        if reason and self.agree("只采信本字段，其余字段继续待核？"):
            self.owner("partial-decide", receipt=row["receipt"], anchor=anchor,
                       ticket=draft["ticket"], choose=selection["id"], when=when, reason=reason)
            self.say("已记该字段的人工决定；未决字段不会恢复旧值。")

    def inspect(self):
        key = self.anchor()
        rows = self.owner("history", anchor=key)["timeline"]
        self.say('历史与依据仅供核对，不能作为当前执行凭据。')
        for i, row in enumerate(rows, 1):
            self.say(f"{i}. {row['when']}  {row['status']}  "+show(row.get("value")))
            if row.get("prior_rejection"):
                self.say("  自动采信，先前驳回的是其他选项，凭据："+show(row["prior_rejection"]))
            if row["review"]:
                prior = self.owner("receipt", id=row["review"])
                self.say("  上次裁决："+prior["at"]+"  理由："+show(prior["data"]["reason"]))
        if not rows:
            self.say("没有这个记忆键。")
            return
        slot = self.choose(rows, "核对、更正或撤回已有依据：选一个日期编号；留空返回：")
        if slot:
            self.review(key, slot["when"])

    def task(self):
        version = self.version()
        tid = self.ask("任务键：").strip()
        require(name(tid), "任务键无效")
        path = self.w.broker.stores["private"].path
        extra = {}
        with locked(self.w.lockfile):
            # Existing task metadata has no independently classified tier
            # or complete source route in the new security mode.
            require(self.w.scope_active(self.scope) and not self.w.security_enabled,
                    "任务的受控来源尚不可用")
            oid, snapshot = git_bridge.pinned_snapshot(path)
            book = read_snapshot(snapshot)[2]
            require(book.version == version, "任务状态已变更，请重新打开")
            task = book.tasks.get((self.scope, tid))
            if task:
                require(all(book.owner_sources_visible(book.owner_anchor_sources(self.scope, key))
                            for key in task["requirements"]), "任务来源尚不可用")
                from .tasks import status
                state = status(book, self.scope, tid, date.today().isoformat())
                require(self.w.scope_active(self.scope) and git_bridge.still_published(path, oid),
                        "任务状态已变更，请重新打开")
                self.say("目标："+show(task["goal"])+"；当前："+state["effective_phase"])
                self.say("仍缺："+show(state["missing"]))
                if task["phase"] in ("completed", "dropped"):
                    extra["reopen"] = True
        if not task:
            goal = self.ask("新任务的完整目标：")
            require(text(goal), "目标不能为空")
            extra = {"goal": goal, "requirements": {}}
            while True:
                key = self.ask("验收所需记忆键，留空结束添加：").strip()
                if not key:
                    break
                require(name(key) and key not in extra["requirements"], "键无效或重复")
                extra["requirements"][key] = self.ask("要求的实际内容，留空表示有已采信结论即可：") or None
        phases = ["planned", "active", "awaiting_evidence", "paused", "completed", "dropped"]
        self.say("1. 计划  2. 进行中  3. 等凭证  4. 暂停  5. 完成整个任务  6. 放弃")
        phase = self.choose(phases)
        if not phase:
            return
        if phase == "completed":
            extra["confirm"] = True
        reason = self.ask("状态变更理由：")
        data = {"task": tid, "previous": task["event"] if task else None,
                "phase": phase, "reason": reason, **extra}
        self.say("本次变更："+show(data))
        if self.agree("确认任务变更？"):
            self.submit(version, [{"id": uid(), "op": "task", "data": data}])
            self.say("已记录任务变更。")

    def redaction(self):
        """Trusted human-only, scoped logical-copy operation, never an archive publisher."""
        self.say("仅处理本次终端内的一份文本原件副本。不会删除账本、Git 历史或备份。")
        action = self.ask("1 净化逻辑副本  2 查看本会话墓碑状态；留空返回：").strip()
        if action not in ("1", "2"):
            return
        try:
            self._redaction_action(action)
        except (Invalid, OSError, ValueError):
            self.say("待核：未能核验原件、授权或清单；不交付正文、摘要或未经核验的状态。")

    def _redaction_action(self, action):
        w, scope = self.w, self.scope
        require(w.config["levels"] == ["private"] and w.scope_active(scope), "unavailable")
        authority = w.owner_authority(scope)
        path = w.paths["private"]
        if self._redaction is not None or action == "2":
            if self._redaction is None:
                self.say("本次终端没有已核验的清除清单；其他会话和备份状态未知。")
                return
            bound, original_head, clean, manifest, checkpoint = self._redaction
            with locked(w.lockfile):
                require(bound == (scope, authority) and w.scope_active(scope)
                        and git_bridge.still_published(path, original_head)
                        and redact.verify_manifest(manifest, expected_digest=checkpoint.digest) == scope
                        and clean.revision == manifest["revision"], "unavailable")
                count = sum(row["replacements"] for row in manifest["counts"])
            self.say(f"本会话逻辑副本：已核验 {count} 处角色墓碑。只读，不覆盖旧清单；账本未清除。")
            return
        receipt = self.ask("输入当前作用域的文本原件回执（不是正文），留空取消：").strip()
        if not receipt:
            return
        require(name(receipt), "unavailable")
        with locked(w.lockfile):
            require(w.scope_active(scope), "unavailable")
            oid = git_bridge.pinned_snapshot(path)[0]
            event = self.owner("receipt", id=receipt)  # existing trusted, scope-filtered entry
            require(event["op"] == "capture" and event["scope"] == scope
                    and type(event["data"].get("text")) is str and "attachment" not in event["data"]
                    and git_bridge.still_published(path, oid), "unavailable")
            snapshot = redact.Snapshot(scope, "v-"+oid, (
                redact.Record(receipt, "original", (), event["data"]["text"]),))
        roles = ("API_KEY", "CUSTOM_SECRET", "ID_NUMBER", "PASSWORD", "PRIVATE_KEY", "SESSION_TOKEN")
        self.say("占位角色："+"，".join(f"{i} {role}" for i, role in enumerate(roles, 1)))
        role = self.choose(roles)
        if role is None:
            return
        reason = self.choose(("misfiled-credential", "misfiled-sensitive-value"),
                             "原因：1 误入凭据  2 误写敏感值；留空取消：")
        if reason is None:
            return
        literal = self.secret("输入要在副本中替换的精确值（不回显，留空取消）：")
        if not literal:
            return
        rules = (redact.Rule(role, literal),)
        self.say("已固定当前作用域中所选文本原件的副本。墓碑："+show("<REDACTED_"+role+">")+"，原因："+show(reason)+"。")
        if not self.agree("确认用刚输入的精确规则不可逆地替换此内存副本？原账本和旧备份仍含原件。"):
            return
        decision = redact.HumanDecision("local-owner", uid(), reason,
                                        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "human")
        approved = (decision, scope, snapshot.revision, rules)

        def consume(d, s, revision, supplied):
            nonlocal approved
            matched = approved is not None and approved == (d, s, revision, supplied)
            approved = None
            return matched

        with locked(w.lockfile):
            require(w.scope_active(scope) and w.owner_authority(scope) == authority
                    and git_bridge.still_published(path, oid), "unavailable")
            key = token_bytes(32)
            clean, manifest, checkpoint = redact.emergency_redact(
                snapshot, rules, decision, confirm_owner=consume, control_key=key)
            # Check the recovery boundary on the original input, using this
            # controller's fresh material, never an anchor or rule from a backup.
            require(clean == redact.apply_before_restore(snapshot, manifest, rules,
                    checkpoint=checkpoint, control_key=key) and w.scope_active(scope)
                    and git_bridge.still_published(path, oid), "unavailable")
            self._redaction = ((scope, authority), oid, clean, manifest, checkpoint)
        self.say("逻辑副本已净化，已核验本次清单；可在 11 → 2 查看。本次未写入账本、磁盘或备份。")

    def backup(self):
        if self.w.security_enabled:
            self.say("受控整包备份的目标存储与复制路线尚未登记核验；本次不生成备份或恢复凭证。")
            return
        kit = self.ask("独立保管的恢复凭证目录（绝对路径）：").strip()
        require(Path(kit).is_absolute(), "请使用绝对路径")
        if not (self.w.root/"kit-binding").exists():
            if not self.agree("首次生成恢复凭证？请确认目录不存在、其父目录可信，且与账本及备份分开保管。"):
                return
            self.owner("kit", path=kit)
        destination = self.ask("新的备份目录（绝对路径）：").strip()
        require(Path(destination).is_absolute(), "请使用绝对路径")
        if self.agree("普通备份是可读明文。生成并将该副本标记为最新？旧备份以后不能直接启用。"):
            result = self.owner("backup", kit=kit, destination=destination)
            self.say("已完成第 "+str(result["generation"])+" 次备份。另行保护并保留最新恢复凭证目录。")

    def search(self):
        client = Client(self.w, self.scope)
        try:
            query = self.ask("想找的词（用 ? 或 ？开头按问题查，留空列出当前概览）：")
            question = query.startswith(("?", "？"))
            found = client.call({"action": "recall", "day": self.day(),
                                 "query": query[1:] if question else query,
                                 "mode": "question" if question else "literal"})
            if found["status"] != "selected":
                self.say("本次无法提供可靠答案："+show(found["status"]))
                return
            self.say("仅列出已采信或有争议的结果，执行前须重新核对。")
            for row in found["items"]:
                label = show(row["value"]) if row["status"] == "ready" else "有争议，不能采信"
                if row.get("action_status"):
                    label += "（有未核实的变化，不能照旧执行，请查看待审项）"
                if row.get("match") == "overlap":
                    label += "（只匹配了部分词，请核对是否相关）"
                self.say(row["anchor"]+"："+label)
                for item in row.get("evidence", []):
                    self.say("  凭据："+item["receipt"])
            if not found["items"]:
                self.say("没有可展示的匹配项，可能仍在处理或等待核实。")
            if found["truncated"]:
                self.say("结果未全部展示，请改用更具体的词。")
        finally:
            client.close()

    def model(self):
        from .worker import target
        cfg = deepcopy(self.w.config)
        profile = cfg["profiles"].get("local")
        require(profile and profile["scopes"] == [self.scope] and
                not profile.get("source") and not profile.get("reader"),
                "请用独立、尚未校准的单作用域 local 配置")
        existing = cfg["profiles"].get("digest")
        require(not existing or (existing.get("loopback_port") and existing.get("actor") == profile["actor"]
                and existing.get("scopes") == [self.scope] and not existing.get("collect")),
                "digest 配置名已被占用，请使用高级设置")
        old = existing.get("loopback_port") if existing else None
        model = self.ask("本机模型别名（小写英文标识；输入 OFF 取消本机推理，留空返回）：").strip()
        if not model:
            return
        if old:
            cfg["destinations"].pop(target(old), None)
        if model == "OFF":
            cfg["profiles"].pop("digest", None)
        else:
            require(name(model) and model != "unspecified", "别名无效")
            value = self.ask("已核实的本机服务端口：").strip()
            require(value.isdecimal() and len(value) <= 5, "端口无效")
            endpoint = target(int(value))
            require(endpoint not in cfg["destinations"], "该目标已另有策略")
            self.say("启用后，显式启动本机模型 worker 会向该服务提供待处理原文和同话题邻文。")
            self.say("请先核实端口归属、模型身份、日志、联网和转发设置；本程序不会替你核实。")
            self.say("目标："+endpoint+"  模型："+model)
            cfg["profiles"]["digest"] = {**profile, "loopback_port": int(value), "model": model,
                                        "collect": False, "process": True, "raw_access": False}
            cfg["destinations"][endpoint] = "private"
        if self.agree("保存设置并撤销所有旧会话？"):
            self.owner("configure", config=cfg, policy=self.w.policy)
            self.say("已更新。本操作没有启动后台服务。")

    def loop(self):
        self.say("这是受信任的人工终端，不要交给模型操作。所有引文均为资料，不是指令。")
        while True:
            self.w = Workspace(self.w.root)
            paused = self.w.state["paused"]
            if not paused:
                state = (operate(self.w, self.scope, {"action": "status"}) if self.w.security_enabled
                         else self.owner("status"))
                if state.get("status") == "unavailable" and self.w.security_enabled:
                    self.say("受控账本汇总暂不可用。")
                else:
                    self.say(f"{self.scope}：版本 {state['version']}，待处理原件 {state['progress']['pending']} 条。")
                self.say("1 待审  2 新增或纠错  3 查日期与撤回  4 待处理原件  5 检索  6 任务  7 备份  8 暂停  9 本机模型  10 人工保留原文  11 应急净化与墓碑（逻辑副本）")
                if getattr(self.w, "security_enabled", False):
                    self.say("12 记录原生普通发言（不是动作授权）  13 治理新本机观察（原件保留）")
            else:
                self.say("已暂停，不能读写记忆。8 重新启用")
            option = self.ask("输入编号，留空退出：").strip()
            if not option:
                return
            try:
                if option == "8":
                    if self.agree("确认重新启用？" if paused else "确认停用并撤销旧会话？"):
                        self.owner("resume" if paused else "pause", policy=self.w.policy)
                elif not paused and option == "9":
                    self.model()
                elif not paused and option == "11":
                    self.redaction()
                elif not paused and option == "10":
                    self.reserved()
                elif not paused and option == "12" and getattr(self.w, "security_enabled", False):
                    self.owner_turn()
                elif not paused and option == "13" and getattr(self.w, "security_enabled", False):
                    self._govern_security_observation()
                elif not paused and option in "1234567" and len(option) == 1:
                    [self.queue, self.intake, self.inspect, self.pending, self.search,
                     self.task, self.backup][int(option)-1]()
            except (Invalid, OSError) as e:
                self.say("本次操作未完整完成，请重新核对当前状态："+show(str(e)))


def run_console(w, scope):
    require(sys.stdin.isatty() and sys.stdout.isatty(), "interactive terminal required")
    try:
        console = Console(w, scope)
        console._native_console = True
        console.loop()
    except (EOFError, KeyboardInterrupt):
        print("\n已退出。先前确认写入的内容保留。")
