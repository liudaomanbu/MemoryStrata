"""Ordinary, explicitly selected fictional JSONL fixtures; never use real archives."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorystrata import history_intake as h


def line(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def event(event_kind, **p):
    return {"type": "event_msg", "timestamp": "2031-01-01T10:00:00Z",
            "payload": {"type": event_kind, **p}}


def response(kind, **p):
    return {"type": "response_item", "payload": {"type": kind, **p}}


def complete(kind, uid, **p):
    return event("item_completed", item={"type": kind, "id": uid, **p})


def header(**p):
    return {"type": "session_meta", "payload": {"id": "session-fixture", "source": "cli", **p}}


def claude(typ, uid, content, **p):
    msg = {"role": typ, "content": content}
    if typ == "assistant":
        msg.update(id=p.pop("message_id", "model-message-" + uid),
                   stop_reason=p.pop("stop_reason", "end_turn"), model="model-fixture")
    return {"type": typ, "uuid": uid, "sessionId": "session-fixture", "message": msg, **p}


def candidates(result):
    return [o for o in result["manifest"]["occurrences"] if o["state"] == "candidate"]


def body(record):
    return h.reassemble(record["parts"], record["representation_sha256"])


class HistoryIntake(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix="history-fixture-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.selection = {"sources": [], "tombstones": [], "known_occurrences": {},
                          "excluded_roots": [], "known_snapshots": {}}

    def source(self, name, frames, *, dialect="codex-rollout-legacy-v1", raw=None, ns="archive-fixture",
               session="session-fixture", kind="history_archive"):
        directory = self.root / name
        directory.mkdir()
        path = directory / "fiction.jsonl"
        path.write_bytes(b"".join(map(line, frames)) if raw is None else raw)
        self.selection["sources"].append({
            "root": str(directory), "path": path.name, "source_ns": ns,
            "session_stream_id": session, "dialect": dialect, "source_kind": kind})
        return path

    def preview(self):
        return h.preview(self.selection)

    def test_legacy_visible_and_exact_quote(self):
        quote = "# AGENTS.md\n<system-reminder>我在讨论这段文字</system-reminder>\r\n  原样保留\n"
        path = self.source("original", [header(), response("message", role="developer",
                                 content=[{"type": "input_text", "text": "隐藏指令"}]),
                    response("reasoning", content="私有思考"), event("user_message", id="u-1", message=quote),
                    event("agent_message", id="a-1", message="回复", model="test-model")],
                    kind="human_original_directory")
        before = path.read_bytes()
        result = self.preview()
        self.assertEqual(result, self.preview())
        self.assertEqual({body(x) for x in candidates(result)}, {quote, "回复"})
        self.assertNotIn("隐藏指令", str(result))
        self.assertNotIn("私有思考", str(result))
        self.assertEqual(len(result["manifest"]["stripped"]), 3)
        self.assertEqual(path.read_bytes(), before)
        record = next(x for x in candidates(result) if body(x) == quote)
        self.assertEqual(record["attribution"]["speaker_proof"], "unverified")
        self.assertEqual(record["attribution"]["historical_time"]["status"], "unverified")
        self.assertEqual(record["attribution"]["historical_time"]["value"], "2031-01-01T10:00:00Z")
        self.assertEqual(record["attribution"]["authorizer"], "unknown")
        self.assertEqual(record["action_scope"], "none")
        self.assertEqual(record["layer"], 3)
        self.assertEqual(record["level_floor"], "private")
        self.assertFalse(record["worker_eligible"])
        self.assertEqual(result["manifest"]["newborn_bytes"], 0)
        self.assertFalse(result["manifest"]["ledger_written"])

    def test_same_text_two_occurrences_with_native_ids_and_byte_spans(self):
        self.source("a", [header(), event("user_message", id="u1", message="同意"),
                          event("user_message", id="u2", message="同意"),
                          event("user_message", message="同意"), event("user_message", message="同意")])
        rows = candidates(self.preview())
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({r["occurrence_id"] for r in rows}), 4)
        self.assertEqual(len({r["original_content_sha256"] for r in rows}), 1)
        self.assertTrue(all(r["independent_evidence"] == "unverified" for r in rows))

    def test_same_native_id_mirror_and_two_real_occurrences(self):
        frame = complete("UserMessage", "u1", content=[{"type": "text", "text": "同意"}])
        mirror = response("message", id="u1", role="user",
                          content=[{"type": "input_text", "text": "同意"}])
        self.source("a", [header(), frame, mirror, complete("UserMessage", "u2",
                    content=[{"type": "text", "text": "同意"}])], dialect="codex-rollout-items-v1")
        rows = candidates(self.preview())
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(x["observation_count"] for x in rows), [1, 2])

    def test_unproven_context_not_human_and_unknown_role(self):
        self.source("a", [header(),
            response("message", role="user", content=[{"type": "input_text", "text": "模型上下文注入"}]),
            response("message", id="draft", role="assistant", content=[{"type": "output_text", "text": "草稿"}]),
            response("message", id="x", role="alien", content=[{"type": "input_text", "text": "不明"}]),
            event("user_message", message="真人可见事件")])
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["真人可见事件"])
        self.assertNotIn("模型上下文注入", str(result))
        self.assertNotIn("草稿", str(result))
        self.assertNotIn("不明", str(result))
        self.assertTrue({"unproven_context_mirror", "unproven_mirror", "unknown_role"} <=
                        {x["reason"] for x in result["manifest"]["isolations"]})

    def test_tool_footprints_not_outcome_or_raw_results(self):
        self.source("a", [header(), response("function_call", call_id="tool1", name="Read",
                    arguments=json.dumps({"path": "fiction-note.md"})),
                    response("function_call_output", call_id="tool1", output="Z" * 30000),
                    response("function_call", call_id="tool2", name="Write", arguments="{}")])
        result = self.preview()
        rows = candidates(result)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(x["representation_kind"] == "purified" for x in rows))
        self.assertTrue(all(x["attribution"]["actual_outcome"] == "unknown" for x in rows))
        self.assertTrue(any("Read" in body(x) for x in rows))
        self.assertNotIn("fiction-note.md", str(result))
        self.assertNotIn("Z" * 32, str(result))

    def test_known_credential_or_sensitive_not_emitted_even_in_mirror(self):
        # Construct a synthetic credential-shaped value without any real secret.
        secret = "fiction-" + "placeholder-credential"
        self.source("a", [header(), event("user_message", id="u1", message="安全正文"),
                    response("message", role="user", id="u1", content=[
                        {"type": "input_text", "text": "安全正文"}], authorization={"value": secret}),
                    event("user_message", id="u2", message="低风险正文"),
                    event("user_message", id="u3", message="文件在 /home/fiction/medical/record"),
                    response("function_call", call_id="tool1", name="Read",
                             arguments=json.dumps({"api_"+"key": secret}))])
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["低风险正文"])
        self.assertNotIn(secret, str(result))
        self.assertNotIn("文件在", str(result))
        self.assertNotIn("安全正文", str(result))
        self.assertIn("credential_blocked", {x["reason"] for x in result["manifest"]["isolations"]})
        self.assertIn("high_sensitive", {x["reason"] for x in result["manifest"]["isolations"]})

    def test_path_declassification_and_cross_block_screen(self):
        self.source("a", [header(),
                    event("user_message", id="u1", message="见 /home/fiction/notes/a.md"),
                    complete("UserMessage", "u2", content=[{"type": "text", "text": "api_"},
                        {"type": "text", "text": "key" + "=fiction-placeholder-only"}]),
                    complete("UserMessage", "u3", content=[{"type": "text", "text": "/home/fiction/"},
                        {"type": "text", "text": "medical/record"}])], dialect="codex-rollout-items-v1")
        # Legacy event is an unproven mirror in items mode. Add a canonical
        # record with the same body and id; no double occurrence.
        p = self.root / "a" / "fiction.jsonl"
        with p.open("ab") as f:
            f.write(line(complete("UserMessage", "u1", content=[
                {"type": "text", "text": "见 /home/fiction/notes/a.md"}])))
        result = self.preview()
        rows = candidates(result)
        self.assertEqual(len(rows), 1)
        self.assertEqual(body(rows[0]), "见 <HOME>/notes/a.md")
        self.assertEqual(rows[0]["representation_kind"], "purified")
        self.assertEqual(rows[0]["level_floor"], "private")

    def test_source_metadata_classifies_whole_stream(self):
        self.source("a", [header(cwd="/home/fiction/restricted/work"),
                          event("user_message", message="不得输出")])
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertIn("session_metadata_protected", str(result))
        self.assertNotIn("不得输出", str(result))

    def test_tombstone_precedes_same_and_conflicting_known(self):
        path = self.source("a", [header(), event("user_message", id="u1", message="待清除内容")])
        row = candidates(self.preview())[0]
        oid = row["occurrence_id"]
        self.selection["known_occurrences"][oid] = row["original_content_sha256"]
        self.assertEqual(self.preview()["manifest"]["occurrences"], [{"occurrence_id": oid, "state": "already_known"}])
        with path.open("wb") as f:
            f.write(line(header()) + line(event("user_message", id="u1", message="不同正文")))
        self.assertEqual(self.preview()["manifest"]["occurrences"][0]["reason"], "occurrence_conflict")
        self.selection["tombstones"].append(oid)
        result = self.preview()
        self.assertEqual(result["manifest"]["occurrences"], [{"occurrence_id": oid, "state": "cleared"}])
        self.assertNotIn("不同正文", str(result))
        self.assertNotIn("待清除内容", str(result))

    def test_native_id_conflict_even_role_or_bytes_differ(self):
        self.source("a", [header(), event("user_message", id="u1", message="甲"),
                          event("agent_message", id="u1", message="乙")])
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertEqual(result["manifest"]["occurrences"][0]["reason"], "occurrence_conflict")

    def test_exact_prefix_duplicate_and_divergent_streams(self):
        prefix = [header(), event("user_message", id="u0", message="共同前缀")]
        self.source("short", prefix)
        self.source("left", prefix+[event("user_message", id="u1", message="左")])
        self.source("duplicate", prefix+[event("user_message", id="u1", message="左")])
        self.source("right", prefix+[event("user_message", id="u2", message="右")])
        result = self.preview()
        self.assertEqual({body(x) for x in candidates(result)}, {"共同前缀", "左", "右"})
        self.assertEqual([x["status"] for x in result["manifest"]["sources"]],
                         ["verified_prefix", "divergent", "duplicate", "divergent"])
        self.assertEqual(len(candidates(result)), 3)

    def test_divergent_same_position_without_id_not_guessed(self):
        prefix = [header(), event("user_message", message="共同前缀")]
        self.source("left", prefix+[event("user_message", message="左")])
        self.source("right", prefix+[event("user_message", message="右")])
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["共同前缀"])
        self.assertIn("occurrence_conflict", str(result))

    def test_strict_duplicate_json_keys_nested_roles_content_identity(self):
        for i, frame in enumerate([
            b'{"type":"event_msg","type":"response_item","payload":{}}\n',
            b'{"type":"event_msg","payload":{"type":"user_message","id":"a","id":"b","message":"bad"}}\n',
            b'{"type":"response_item","payload":{"type":"message","role":"user","role":"assistant","content":[]}}\n',
            b'{"type":"event_msg","payload":{"type":"user_message","message":"a","message":"b"}}\n',
            b'{"type":"event_msg","payload":{"type":"user_message","message":"\\ud800"}}\n',
        ]):
            with self.subTest(i=i):
                self.selection["sources"].clear()
                self.source("bad"+str(i), [], raw=line(header())+frame)
                result = self.preview()
                self.assertFalse(candidates(result))
                self.assertIn("duplicate_json_key" if i < 4 else "invalid_unicode", str(result))

    def test_utf8_half_tail_then_full_snapshot(self):
        good = line(header()) + line(event("user_message", message="完整一"))
        final = line(event("user_message", message="末尾🙂"))
        cut = final.index("🙂".encode("utf-8"))+2
        path = self.source("tail", [], raw=good+final[:cut])
        partial = self.preview()
        self.assertFalse(candidates(partial))
        self.assertIn("unsealed_tail", str(partial))
        self.assertEqual(h.validate(self.selection, partial["sha256"])["status"], "verified_with_pending")
        with path.open("ab") as f:
            f.write(final[cut:])
        self.assertEqual(h.validate(self.selection, partial["sha256"]), {
            "status": "changed", "reason": "preview_snapshot_changed"})
        fresh = self.preview()
        self.assertEqual({body(x) for x in candidates(fresh)}, {"完整一", "末尾🙂"})
        self.assertEqual(h.validate(self.selection, fresh["sha256"])["status"], "verified")

    def test_append_preserves_exact_occurrence_and_existing_sealed_parts(self):
        path = self.source("a", [header(), event("user_message", message="已封口")])
        before = self.preview()
        old = candidates(before)[0]
        pinned = before["manifest"]["sources"][0]
        self.selection["known_snapshots"][pinned["selection_id"]] = {
            "bytes": pinned["bytes"], "sha256": pinned["sha256"]}
        with path.open("ab") as f:
            f.write(line(event("user_message", message="追加")))
        self.assertEqual(h.validate(self.selection, before["sha256"])["status"], "changed")
        new = self.preview()
        self.assertEqual(next(x for x in candidates(new) if body(x) == "已封口"), old)
        self.assertEqual(h.validate(self.selection, new["sha256"])["status"], "verified")
        path.write_bytes(line(header())+line(event("user_message", message="伪改前缀")))
        self.assertEqual(h.validate(self.selection, new["sha256"])["status"], "changed")
        self.assertFalse(candidates(self.preview()))
        self.assertIn("known_prefix_changed", str(self.preview()))

    def test_tombstone_or_known_index_change_invalidates_preview(self):
        self.source("a", [header(), event("user_message", id="u1", message="旧记录")])
        first = self.preview()
        self.selection["tombstones"].append(candidates(first)[0]["occurrence_id"])
        self.assertEqual(h.validate(self.selection, first["sha256"])["status"], "changed")
        self.assertFalse(candidates(self.preview()))

    def test_fragments_exact_utf8_byte_char_bounds_and_tamper(self):
        long = "中🙂a" * 9000
        path = self.source("a", [header(), event("user_message", id="u1", message=long)])
        row = candidates(self.preview())[0]
        self.assertGreater(len(row["parts"]), 1)
        self.assertEqual(body(row), long)
        raw = path.read_bytes()
        for p in row["parts"]:
            self.assertLessEqual(len(p["text"]), h.PART_CHARS)
            self.assertLessEqual(len(p["text"].encode()), h.PART_BYTES)
            a, b = p["raw_byte_span"]
            self.assertEqual(hashlib.sha256(raw[a:b]).hexdigest(), p["raw_sha256"])
        for parts in (row["parts"][1:], list(reversed(row["parts"])), [row["parts"][0]]*len(row["parts"])):
            with self.assertRaises(h.HistoryError):
                h.reassemble(parts, row["representation_sha256"])
        parts = deepcopy(row["parts"])
        parts[0]["text"] = "甲" + parts[0]["text"][1:]
        parts[0]["part_sha256"] = hashlib.sha256(parts[0]["text"].encode()).hexdigest()
        with self.assertRaises(h.HistoryError):
            h.reassemble(parts, row["representation_sha256"])

    def test_claude_structured_context_sidechain_and_tool_result(self):
        self.source("a", [claude("user", "u1", "# AGENTS.md\n真人引用"),
            claude("user", "inject", "注入内容", isMeta=True),
            claude("assistant", "side", [{"type":"text","text":"侧会话"}], isSidechain=True),
            claude("assistant", "a1", [{"type":"thinking","thinking":"私有思考"},
                                        {"type":"text","text":"响应"}]),
            claude("user", "t1", [{"type":"tool_result","tool_use_id":"t-1","content":"原始工具回显"}])],
            dialect="claude-code-jsonl-v1")
        result = self.preview()
        self.assertEqual(len(candidates(result)), 3)
        self.assertIn("# AGENTS.md\n真人引用", {body(x) for x in candidates(result)})
        for excluded in ["注入内容", "侧会话", "私有思考", "原始工具回显"]:
            self.assertNotIn(excluded, str(result))

    def test_claude_partial_assistant_not_joined_guessed(self):
        self.source("a", [claude("user", "u1", "前一轮"),
            claude("assistant", "part-a", [{"type":"text","text":"未展示草稿"}],
                   message_id="same-model-id", stop_reason=None),
            claude("assistant", "part-b", [{"type":"text","text":"末片"}], message_id="same-model-id")],
            dialect="claude-code-jsonl-v1")
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["前一轮"])
        self.assertIn("unsealed_assistant_message", str(result))
        self.assertNotIn("未展示草稿", str(result))
        self.assertNotIn("末片", str(result))

    def test_unknown_dialect_and_session_mismatch_not_read_as_other(self):
        self.source("unknown", [header(), event("user_message", message="未知")], dialect="unknown-v1")
        self.source("wrong", [header(), event("user_message", message="错会话")], session="wrong-session")
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertIn("unknown_dialect", str(result))
        self.assertIn("session_identity_mismatch", str(result))

    def test_forbidden_prefix_relative_escape_and_custom_exclusion(self):
        self.source("ordinary", [header(), event("user_message", message="不能读取的原文")])
        self.selection["excluded_roots"] = [str(self.root/"ordinary")]
        with self.assertRaisesRegex(h.HistoryError, "protected_source_path"):
            self.preview()
        self.selection["excluded_roots"] = []
        self.selection["sources"][0]["path"] = "../ordinary/fiction.jsonl"
        with self.assertRaisesRegex(h.HistoryError, "invalid_source_selection"):
            self.preview()
        self.selection["sources"].clear()
        for i, name in enumerate((".strata", "personas", ".git", "cache", "restricted")):
            with self.subTest(name=name):
                self.selection["sources"].clear()
                self.source(name, [header(), event("user_message", message="不读取")])
                result = self.preview()
                self.assertFalse(candidates(result))
                self.assertIn(result["manifest"]["isolations"][0]["reason"],
                              ("protected_source_path", "source_metadata_protected"))
                self.assertNotIn("不读取", str(result))

    def test_read_boundary_error_does_not_include_source_path(self):
        p = self.source("a", [header()])
        p.unlink()
        result = self.preview()
        self.assertIn("source_unavailable", str(result))
        self.assertNotIn(str(self.root), str(result))

    def test_source_mutation_detected_at_read_boundary(self):
        path = self.source("a", [header(), event("user_message", message="旧字节")])
        original = h._stamp
        stamps = [0]
        def mismatch(info):
            stamps[0] += 1
            # Normal stat values deliberately differed via a pure mock. No
            # actual concurrent filesystem manipulation or special files.
            return (*original(info), stamps[0])
        with patch.object(h, "_stamp", mismatch):
            result = self.preview()
        self.assertFalse(candidates(result))
        self.assertIn("source_changed", str(result))

    def _stat_views(self):
        path = self.source("stat-fixture", [header(), event("user_message", message="普通合成快照")])
        raw = path.read_bytes()
        info = path.stat()
        shared = dict(st_dev=info.st_dev, st_ino=info.st_ino, st_size=len(raw),
                      st_mtime_ns=101, st_birthtime_ns=50)
        path_stat = dict(shared, st_ctime_ns=50)
        fd_stat = dict(shared, st_ctime_ns=99)
        return path, raw, path_stat, fd_stat

    def _read_with_stat_views(self, path, path_before, path_after, fd_before, fd_after, *, windows):
        # Only simulated stat results; the actual opened/read file is an
        # ordinary isolated fixture. No links, concurrent writes or real data.
        with patch.object(h, "_WINDOWS_STAT", windows), patch.object(
                h, "_checked_path", side_effect=[SimpleNamespace(**path_before), SimpleNamespace(**path_after)]
        ), patch.object(h.os, "fstat", side_effect=[SimpleNamespace(**fd_before), SimpleNamespace(**fd_after)]):
            return h._read(path, h.MAX_FILE)

    def test_windows_cross_api_ctime_semantics_and_old_birthtime_absence(self):
        path, raw, pstat, fdstat = self._stat_views()
        self.assertEqual(h._read(path, h.MAX_FILE), raw)  # real ordinary host fixture
        self.assertNotEqual(pstat["st_ctime_ns"], fdstat["st_ctime_ns"])
        self.assertEqual(self._read_with_stat_views(path, pstat, pstat, fdstat, fdstat, windows=True), raw)
        # Python 3.11 may not expose st_birthtime_ns on either view.
        old_path, old_fd = dict(pstat), dict(fdstat)
        del old_path["st_birthtime_ns"], old_fd["st_birthtime_ns"]
        self.assertEqual(self._read_with_stat_views(path, old_path, old_path, old_fd, old_fd, windows=True), raw)
        with self.assertRaisesRegex(h.HistoryError, "source_changed"):
            self._read_with_stat_views(path, pstat, pstat, fdstat, fdstat, windows=False)

    def test_windows_cross_api_shared_metadata_mismatch_still_refused(self):
        path, _, pstat, fdstat = self._stat_views()
        for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_birthtime_ns"):
            with self.subTest(field=field):
                wrong = dict(fdstat, **{field: fdstat[field]+1})
                with self.assertRaisesRegex(h.HistoryError, "source_changed"):
                    self._read_with_stat_views(path, pstat, pstat, wrong, wrong, windows=True)
        missing = dict(fdstat)
        del missing["st_birthtime_ns"]
        with self.assertRaisesRegex(h.HistoryError, "source_changed"):
            self._read_with_stat_views(path, pstat, pstat, missing, missing, windows=True)

    def test_windows_each_api_ctime_and_shared_fields_must_remain_stable(self):
        path, _, pstat, fdstat = self._stat_views()
        for field in ("st_ctime_ns", "st_dev", "st_ino", "st_size", "st_mtime_ns", "st_birthtime_ns"):
            with self.subTest(view="same_fd", field=field):
                changed = dict(fdstat, **{field: fdstat[field]+1})
                with self.assertRaisesRegex(h.HistoryError, "source_changed"):
                    self._read_with_stat_views(path, pstat, pstat, fdstat, changed, windows=True)
            with self.subTest(view="same_path", field=field):
                changed = dict(pstat, **{field: pstat[field]+1})
                with self.assertRaisesRegex(h.HistoryError, "source_changed"):
                    self._read_with_stat_views(path, pstat, changed, fdstat, fdstat, windows=True)

    def test_known_id_with_ambiguous_bad_mirror_quarantines_primary(self):
        self.source("a", [header(),
            event("user_message", id="u1", message="不能采信的正文"),
            response("message", id="u1", role="unknown", content=[])])
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertIn("unknown_role", str(result))
        self.assertNotIn("不能采信的正文", str(result))

    def test_explicit_draft_and_delegated_user_are_not_owner_receipts(self):
        self.source("a", [header(),
            event("agent_message", id="draft-u", message="未显示的正文", displayed=False),
            event("user_message", id="relay", message="自动委托", kind="delegation"),
            event("user_message", id="claim", message="普通声明")])
        result = self.preview()
        self.assertNotIn("未显示的正文", str(result))
        rows = {body(x): x for x in candidates(result)}
        self.assertEqual(rows["自动委托"]["attribution"]["origin_claim"], "unverified_owner_relay")
        self.assertEqual(rows["普通声明"]["attribution"]["origin_claim"], "user_submission_claim")
        for row in rows.values():
            self.assertEqual(row["attribution"]["authorization_proof"], "unknown")
            self.assertEqual(row["action_scope"], "none")

    def test_new_id_fork_with_unresolved_copied_origin_is_held(self):
        self.source("fork", [header(forked_from_id="old-fixture"),
                    event("user_message", id="old-event", message="潜在复制旧历史")])
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertIn("fork_origin_unverified", str(result))

    def test_codecs_common_client_identity_not_text_matching(self):
        self.source("a", [header(),
            event("user_message", client_id="client-1", message="实际同轮"),
            complete("UserMessage", "item-1", client_id="client-1",
                     content=[{"type": "text", "text": "实际同轮"}])], dialect="codex-rollout-items-v1")
        rows = candidates(self.preview())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["observation_count"], 2)

    def test_missing_tool_result_not_mislabeled_and_snapshot_reread(self):
        self.source("a", [header(), response("function_call", call_id="x", name="Read", arguments="{}"),
                          response("function_call_output", call_id="x")])
        initial = self.preview()
        self.assertEqual(len(candidates(initial)), 1)
        self.assertEqual(candidates(initial)[0]["attribution"]["actual_outcome"], "unknown")
        self.assertIn("missing_tool_payload", str(initial))
        self.assertEqual(h.validate(self.selection, initial["sha256"])["status"], "verified_with_pending")
        with patch.object(h, "preview", side_effect=[initial, {"sha256": "1"*64}]):
            self.assertEqual(h.validate(self.selection, initial["sha256"])["status"], "changed")

    def test_unknown_field_types_and_display_markers_isolated_without_crash(self):
        self.source("a", [header(),
            complete("UserMessage", "bad-shape", content=[{"type": ["text"], "text": "未知类型"}]),
            complete("AgentMessage", "bad-display", content=[{"type": "text", "text": "未知显示"}],
                     displayed="false"),
            complete("UserMessage", "clean", content=[{"type": "text", "text": "正常"}])],
            dialect="codex-rollout-items-v1")
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["正常"])
        self.assertIn("unknown_content_shape", str(result))
        self.assertIn("unknown_display_marker", str(result))

    def test_decoded_tool_json_paths_array_keys_output_and_cross_blocks(self):
        fictional = "fiction-" + "credential-placeholder"
        # Each escaped spelling is only present in a synthetic JSON tool
        # payload; its decoded structure must be screened before folding.
        high_path = r'{"path":"/home/fiction/\u006dedical/record"}'
        array_key = r'[{"\u0061pi_key":"' + fictional + '"}]'
        output_key = r'{"\u0061pi_key":"' + fictional + '"}'
        split = [{"type": "text", "text": r'[{"\u0061pi_'},
                 {"type": "text", "text": 'key":"' + fictional + '"}]'}]
        ordinary = r'{"path":"/home/fiction/notes/a.md"}'
        self.source("a", [header(),
            response("function_call", call_id="high-path", name="Read", arguments=high_path),
            response("function_call", call_id="array-key", name="Read", arguments=array_key),
            response("function_call_output", call_id="output-key", output=output_key),
            response("function_call_output", call_id="split-output", output=split),
            response("function_call", call_id="ordinary", name="Read", arguments=ordinary),
            response("function_call_output", call_id="ordinary", output="[INFO] fictional text")])
        result = self.preview()
        rows = candidates(result)
        self.assertEqual(len(rows), 2)
        self.assertNotIn(fictional, str(result))
        self.assertNotIn("medical", str(result))
        states = result["manifest"]["occurrences"]
        self.assertEqual(sum(x.get("reason") == "credential_blocked" for x in states), 3)
        self.assertEqual(sum(x.get("reason") == "high_sensitive" for x in states), 1)
        self.assertTrue(all(x["attribution"]["actual_outcome"] == "unknown" for x in rows))

    def test_tool_nested_decoded_fields_and_human_literal_not_guessed(self):
        fictional = "fiction-" + "credential-placeholder"
        nested = json.dumps({"output": r'[{"\u0061pi_key":"' + fictional + '"}]'})
        quote = r'讨论编码文本：{"\u0061pi_key":"synthetic-only-placeholder"}'
        self.source("a", [header(),
            response("function_call", call_id="nested", name="Read", arguments=nested),
            response("function_call_output", call_id="combined-path", output=[
                {"type":"text","text": "/home/fiction/med"},
                {"type":"text","text": "ical/record"}]),
            event("user_message", id="quote", message=quote)])
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], [quote])
        self.assertNotIn(fictional, str(result))
        self.assertIn("credential_blocked", str(result))
        self.assertIn("high_sensitive", str(result))

    def test_typed_native_and_client_id_domains_do_not_merge(self):
        self.source("a", [header(),
            complete("UserMessage", "client:u1", content=[{"type":"text","text":"同文"}]),
            complete("UserMessage", "u2", client_id="u1", content=[{"type":"text","text":"同文"}])],
            dialect="codex-rollout-items-v1")
        rows = candidates(self.preview())
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r["occurrence_id"] for r in rows}), 2)
        self.assertEqual(len({r["original_content_sha256"] for r in rows}), 1)
        self.assertEqual(sorted(len(r["identity_aliases"]) for r in rows), [1,2])

    def test_native_client_alias_coalesces_raw_mirror_and_legacy(self):
        self.source("a", [header(),
            complete("UserMessage", "item-1", client_id="client-1", content=[{"type":"text","text":"原话"}]),
            response("message", role="user", id="item-1", content=[{"type":"input_text","text":"原话"}]),
            event("user_message", client_id="client-1", message="原话")], dialect="codex-rollout-items-v1")
        result = self.preview()
        rows = candidates(result)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["observation_count"], 3)
        self.assertEqual({x["identity"][3][1] for x in rows[0]["identity_aliases"]},
                         {"native_id", "client_id"})
        self.assertFalse(result["manifest"]["isolations"])

    def test_alias_conflicting_raw_mirror_quarantines_entire_occurrence(self):
        self.source("a", [header(),
            complete("UserMessage", "item-1", client_id="client-1", content=[{"type":"text","text":"甲"}]),
            response("message", role="user", id="item-1", content=[{"type":"input_text","text":"乙"}]),
            event("user_message", client_id="client-1", message="甲")], dialect="codex-rollout-items-v1")
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertEqual(result["manifest"]["occurrences"][0]["reason"], "occurrence_conflict")

    def test_alias_known_and_tombstone_precedence_each_domain(self):
        path = self.source("a", [header(), complete("UserMessage", "n1", client_id="c1",
                    content=[{"type":"text","text":"待清正文"}])], dialect="codex-rollout-items-v1")
        row = candidates(self.preview())[0]
        alias = {x["identity"][3][1]: x["occurrence_id"] for x in row["identity_aliases"]}
        self.selection["known_occurrences"][alias["native_id"]] = row["original_content_sha256"]
        known = self.preview()["manifest"]["occurrences"]
        self.assertEqual(known, [{"occurrence_id": alias["native_id"], "state": "already_known"}])
        # Any known alias disagreement blocks.
        self.selection["known_occurrences"][alias["client_id"]] = "0" * 64
        self.assertEqual(self.preview()["manifest"]["occurrences"][0]["reason"], "occurrence_conflict")
        path.write_bytes(line(header())+line(complete("UserMessage","n1",client_id="c1",
                             content=[{"type":"text","text":"已异文"}])))
        for identity in alias.values():
            self.selection["tombstones"] = [identity]
            result = self.preview()
            self.assertEqual(result["manifest"]["occurrences"],
                             [{"occurrence_id":identity, "state":"cleared"}])
            self.assertNotIn("已异文", str(result))

    def test_alias_ambiguous_many_to_one_quarantines_not_merges(self):
        self.source("a", [header(),
            complete("UserMessage", "native-a", client_id="same-client", content=[{"type":"text","text":"同文"}]),
            complete("UserMessage", "native-b", client_id="same-client", content=[{"type":"text","text":"同文"}])],
            dialect="codex-rollout-items-v1")
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertEqual({x["reason"] for x in result["manifest"]["occurrences"]},
                         {"ambiguous_occurrence_alias"})

    def test_protected_header_exact_mirror_and_unrelated_source(self):
        self.source("clean", [header(), event("user_message", id="u1", message="共用正文"),
            event("user_message", id="u2", message="独立真实轮次")])
        self.source("protected-copy", [header(cwd="/home/fiction/restricted/work"),
            event("user_message", id="u1", message="共用正文")])
        self.source("separate", [header(), event("user_message", id="u1", message="另一独立来源")],
                    ns="separate-archive")
        result = self.preview()
        self.assertEqual({body(x) for x in candidates(result)}, {"独立真实轮次", "另一独立来源"})
        self.assertNotIn("共用正文", str(result))
        self.assertIn("session_metadata_protected", str(result))
        self.assertIn("high_sensitive", {x.get("reason") for x in result["manifest"]["occurrences"]})

    def test_protected_header_shared_alias_blocks_raw_clean_mirror(self):
        self.source("a", [header(), complete("UserMessage", "item-1", client_id="client-1",
                    content=[{"type":"text","text":"共用正文"}])], dialect="codex-rollout-items-v1")
        self.source("b", [header(cwd="/home/fiction/restricted/work"),
            response("message", id="item-1", role="user",
                     content=[{"type":"input_text","text":"共用正文"}])], dialect="codex-rollout-items-v1")
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertNotIn("共用正文", str(result))

    def test_protected_header_no_native_identity_holds_ambiguous_stream_only(self):
        self.source("a", [header(), event("user_message", message="字节定位歧义")])
        self.source("b", [header(cwd="/home/fiction/restricted/work"),
                    event("user_message", message="字节定位歧义")])
        self.source("separate", [header(), event("user_message", message="别源正常")],
                    ns="separate-archive")
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["别源正常"])
        self.assertIn("ambiguous_protected_mirror", str(result))
        self.assertNotIn("字节定位歧义", str(result))

    def test_shared_raw_mirror_retains_explicit_relay_claim(self):
        self.source("a", [header(),
            complete("UserMessage","n1",client_id="c1",content=[{"type":"text","text":"委托"}]),
            response("message",role="user",id="n1",parent_agent_id="other-agent",
                     content=[{"type":"input_text","text":"委托"}])], dialect="codex-rollout-items-v1")
        rows = candidates(self.preview())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["attribution"]["origin_claim"], "unverified_owner_relay")
        self.assertEqual(rows[0]["attribution"]["speaker_proof"], "unverified")
        self.assertEqual(rows[0]["attribution"]["authorization_proof"], "unknown")
        self.assertEqual(rows[0]["action_scope"], "none")

    def test_encoded_tool_block_array_requires_full_decode(self):
        fictional = "fiction-" + "credential-placeholder"
        output = json.dumps([{"type": "text", "text": r'{"\u0061pi_'},
                             {"type": "text", "text": 'key":"' + fictional + '"}'}])
        self.source("a", [header(),
            response("function_call_output", call_id="json-blocks", output=output),
            response("function_call_output", call_id="ordinary",
                output=json.dumps([{"type":"text","text":"普通输出"}]))])
        result = self.preview()
        self.assertEqual(len(candidates(result)), 1)
        self.assertIn("credential_blocked", str(result))
        self.assertNotIn(fictional, str(result))

    def test_protected_unidentified_context_does_not_promote_clear_copy(self):
        self.source("a", [header(), event("user_message", id="u1", message="会话内歧义")])
        self.source("b", [header(cwd="/home/fiction/restricted/work"),
            response("message", role="user", content=[{"type":"input_text","text":"会话内歧义"}])])
        self.source("separate", [header(), event("user_message", id="u1", message="别源可核")],
                    ns="separate-archive")
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["别源可核"])
        self.assertIn("ambiguous_protected_mirror", str(result))
        self.assertNotIn("会话内歧义", str(result))

    def test_ambiguous_alias_with_tombstone_does_not_recreate_text(self):
        path = self.source("a", [header(),
            complete("UserMessage","n1",client_id="c1",content=[{"type":"text","text":"已清原话"}])],
            dialect="codex-rollout-items-v1")
        row = candidates(self.preview())[0]
        client = next(x["occurrence_id"] for x in row["identity_aliases"] if x["identity"][3][1]=="client_id")
        self.selection["tombstones"] = [client]
        with path.open("ab") as f:
            f.write(line(complete("UserMessage","n2",client_id="c1",content=[{"type":"text","text":"另一声明"}])))
        result = self.preview()
        self.assertFalse(candidates(result))
        self.assertIn({"occurrence_id":client,"state":"cleared"}, result["manifest"]["occurrences"])
        self.assertNotIn("已清原话", str(result))
        self.assertNotIn("另一声明", str(result))

    def test_protected_stream_unsealed_tail_holds_clean_replica_only(self):
        self.source("clean", [header(), event("user_message", id="u1", message="洁净复制正文")])
        tail = line(event("user_message", id="u1", message="未封口🙂"))
        raw = line(header(cwd="/home/fiction/restricted/work")) + tail[:tail.index("🙂".encode())+2]
        self.source("protected-copy", [], raw=raw)
        self.source("other", [header(), event("user_message", id="u1", message="别源独立正文")],
                    ns="independent-archive")
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["别源独立正文"])
        self.assertNotIn("洁净复制正文", str(result))
        self.assertIn("unsealed_tail", str(result))
        self.assertIn("ambiguous_protected_mirror", str(result))

    def test_protected_stream_malformed_known_message_without_id_holds_replica_only(self):
        self.source("clean", [header(), event("user_message", id="u1", message="洁净复制正文")])
        self.source("protected-copy", [header(cwd="/home/fiction/restricted/work"),
                     event("user_message", message=["无法辨识的结构"])])
        self.source("other", [header(), event("user_message", id="u1", message="别源独立正文")],
                    ns="independent-archive")
        result = self.preview()
        self.assertEqual([body(x) for x in candidates(result)], ["别源独立正文"])
        self.assertNotIn("洁净复制正文", str(result))
        self.assertIn("ambiguous_protected_mirror", str(result))
        self.assertIn("session_metadata_protected", str(result))

    def test_actual_source_cli_no_output_after_stale_snapshot(self):
        path = self.source("a", [header(), event("user_message", message="测试")])
        sel = self.root/"selection.json"
        sel.write_text(json.dumps(self.selection), encoding="utf-8")
        run = lambda *args: subprocess.run([sys.executable, "-B", "-m", "memorystrata.history_intake", *args],
                                          capture_output=True, check=False)
        preview = run("preview", "--selection", str(sel))
        self.assertEqual(preview.returncode, 0, preview.stderr)
        r = json.loads(preview.stdout)
        self.assertEqual(r, self.preview())
        verified = run("validate", "--selection", str(sel), "--expect", r["sha256"])
        self.assertEqual(json.loads(verified.stdout)["status"], "verified")
        with path.open("ab") as f:
            f.write(line(event("user_message", message="追加")))
        stale = run("validate", "--selection", str(sel), "--expect", r["sha256"])
        self.assertEqual(stale.returncode, 1)
        self.assertEqual(json.loads(stale.stdout), {"status":"changed","reason":"preview_snapshot_changed"})


if __name__ == "__main__":
    unittest.main()
