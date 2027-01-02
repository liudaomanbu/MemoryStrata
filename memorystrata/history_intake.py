"""Explicit, offline history purification. It never admits anything to a ledger.

The caller supplies an already reviewed local source selection and current
tombstone/occurrence snapshots. This module does not issue or check grants.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata

from .security import screen
from .wire import Invalid

PURIFIER_VERSION = "history-intake-1"
DIALECTS = {"codex-rollout-legacy-v1", "codex-rollout-items-v1", "claude-code-jsonl-v1"}
MAX_FILE = 16 * 1024 * 1024
MAX_SELECTION = 64 * 1024 * 1024
MAX_FRAMES = 100_000
PART_CHARS = 8192
PART_BYTES = 16384
_WINDOWS_STAT = os.name == "nt"
ID = re.compile(r"[A-Za-z0-9_.:-]{1,160}\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")
FORBIDDEN = frozenset({
    ".strata", ".git", "personas", "cache", "caches", ".cache", "derived", "derived-cache",
    "sensitive", "restricted", "protected", "high-sensitive", "high_sensitive", "quarantine",
    "高敏", "敏感", "受限", "隔离区", "派生缓存", "subagents", "tool-results",
})
HIGH_PATH = re.compile(
    r"(?i)(?:^|[/\\])(?:sensitive|restricted|protected|high[-_]sensitive|"
    r"高敏|敏感|受限|隔离区|medical|health|financial|病历|医疗|财务)(?=$|[/\\])"
)
# Only redact recognizable user-home prefixes, not arbitrary language or markup.
HOME = re.compile(r"(?i)(?<![\w])(?:[A-Z]:[/\\]Users[/\\]|/(?:home|Users)/)[^/\\\s\"'<>]+")
SECRET_KEY = re.compile(
    r"(?i)^(?:password|passphrase|client[_-]?secret|api[_-]?key|access[_-]?token|"
    r"authorization|private[_-]?key|refresh[_-]?token|cookie|密码|密钥)$"
)


class HistoryError(ValueError):
    """Fixed diagnostic codes only; never include raw inputs in exceptions."""


def _need(condition, reason):
    if not condition:
        raise HistoryError(reason)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _stable(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _unique(items):
    value = {}
    for key, item in items:
        _need(key not in value, "duplicate_json_key")
        value[key] = item
    return value


def _constant(_):
    raise HistoryError("invalid_json")


def _decode_value(data):
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
        # Python JSON accepts an escaped unpaired surrogate; it is not UTF-8 text.
        _need(all(not any(0xD800 <= ord(c) <= 0xDFFF for c in s)
                  for s in _strings(obj)), "invalid_unicode")
        _stable(obj)  # also reject numeric overflow (1e999) and unbounded recursion
        return obj
    except HistoryError:
        raise
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        raise HistoryError("invalid_json_or_utf8") from None


def _decode(data):
    obj = _decode_value(data)
    _need(type(obj) is dict, "invalid_json_object")
    return obj


def _strings(obj):
    if type(obj) is str:
        yield obj
    elif type(obj) is dict:
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif type(obj) is list:
        for v in obj:
            yield from _strings(v)


TOOL_ENVELOPES = (
    "function_call", "function_call_output", "tool_use", "tool_result",
    "CommandExecution", "McpToolCall", "DynamicToolCall", "FunctionCallOutput",
)
TOOL_PAYLOAD_FIELDS = (
    "arguments", "input", "output", "result", "aggregated_output",
    "tool_input", "tool_response", "content",
)


def _combined_text(items):
    # Only join actual text values / structured text blocks, not arbitrary
    # keys or metadata from an object.
    return "".join(v if type(v) is str else v.get("text", "")
                   if type(v) is dict and type(v.get("text")) is str else "" for v in items)


def _classify(obj):
    """Same pre-fold screen and path categories on raw AND decoded tool structure."""
    high = False

    def shape(value):
        nonlocal high
        if screen(value) == "sensitive":
            high = True
        if any(HIGH_PATH.search(unicodedata.normalize("NFKC", text)) for text in _strings(value)):
            high = True

    def tool_json(value, field, depth):
        # Only enter here from an identified tool envelope/payload. Do not
        # interpret ordinary human/model free text as JSON.
        text = value if type(value) is str else _combined_text(value) if type(value) is list else None
        if not text or not text.lstrip().startswith(("{", "[")):
            return
        _need(depth < 16, "unverified_tool_payload")
        try:
            decoded = _decode_value(text.encode("utf-8"))
        except HistoryError as exc:
            # Output may be plain prose/logs beginning with a bracket. Only a
            # complete structured JSON value is decoded. Malformed expected
            # structured arguments or ambiguous duplicate fields fail closed.
            if str(exc) != "invalid_json_or_utf8" or field in ("arguments", "input", "tool_input"):
                raise HistoryError("unverified_tool_payload") from None
            return
        if type(decoded) in (dict, list):
            shape(decoded)
            nested(decoded, True, depth + 1, field)

    def nested(value, in_tool=False, depth=0, payload_field=None):
        nonlocal high
        if type(value) is dict:
            tool = in_tool or value.get("type") in TOOL_ENVELOPES
            for k, v in value.items():
                key = "".join(c for c in unicodedata.normalize("NFKC", k)
                              if unicodedata.category(c) != "Cf")
                if SECRET_KEY.fullmatch(key) and v not in (None, "", [], {}):
                    raise HistoryError("credential_blocked")
                if key in ("level", "classification", "sensitivity", "tier"):
                    if type(v) is not str or v.casefold() not in ("public", "private", "mentionable"):
                        high = True
                field = key if tool and key in TOOL_PAYLOAD_FIELDS else None
                if field and type(v) is str:
                    tool_json(v, field, depth)
                nested(v, tool, depth, field)
        elif type(value) is list:
            joined = _combined_text(value)
            if joined:
                shape(joined)
                if in_tool:
                    tool_json(value, payload_field or "content", depth)
            for v in value:
                nested(v, in_tool, depth)

    try:
        shape(obj)
        nested(obj)
        return "high_sensitive" if high else None
    except Invalid:
        return "credential_blocked"
    except HistoryError as exc:
        return str(exc)


def _id(value):
    return type(value) is str and ID.fullmatch(value) is not None


def _hex(value):
    return type(value) is str and HEX.fullmatch(value) is not None


def _path_component(part):
    # Windows aliases, ADS and trailing dot/space must not bypass forbidden names.
    return unicodedata.normalize("NFKC", part).casefold().rstrip(" .")


def _reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _checked_path(path, directory):
    _need(path.is_absolute() and ".." not in path.parts
          and not str(path).startswith(("\\\\", "//"))
          and not any(ord(c) < 32 for c in str(path)), "absolute_selected_path_required")
    _need(all(_path_component(p) not in FORBIDDEN and ":" not in p
              for p in path.parts[1:]), "protected_source_path")
    # No directory walk/discovery. Each ancestor is checked before reading.
    for i in range(1, len(path.parts) + 1):
        p = Path(*path.parts[:i])
        info = p.lstat()
        _need(not _reparse(info), "linked_source_refused")
        _need(stat.S_ISDIR(info.st_mode) if i < len(path.parts) or directory
              else stat.S_ISREG(info.st_mode), "non_regular_source")
    _need(path.resolve(strict=True) == path, "source_path_alias")
    return info


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _cross_stamp(info):
    if not _WINDOWS_STAT:
        return _stamp(info)
    # CPython on Windows may expose BirthTime as path lstat ctime and
    # ChangeTime as fstat ctime (CPython issue #157671). Compare only shared
    # semantics across APIs, including birthtime when exposed. An available
    # birthtime cannot silently match a missing one.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            getattr(info, "st_birthtime_ns", None))


def _read(path, limit):
    try:
        before = _checked_path(path, False)
        _need(0 < before.st_size <= limit, "source_size_limit")
        shared = _cross_stamp(before)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as f:
            opened = os.fstat(f.fileno())
            _need(_cross_stamp(opened) == shared, "source_changed")
            data = f.read(limit + 1)
            after_fd = os.fstat(f.fileno())
            # Within each API, ctime retains its own meaning and must remain
            # strictly unchanged. Do not replace that check with tolerance.
            _need(len(data) == before.st_size and _stamp(after_fd) == _stamp(opened)
                  and _cross_stamp(after_fd) == shared, "source_changed")
        after_path = _checked_path(path, False)
        _need(_stamp(after_path) == _stamp(before) and _cross_stamp(after_path) == shared,
              "source_changed")
        return data
    except (OSError, UnicodeError):
        raise HistoryError("source_unavailable") from None


def _selection(doc):
    _need(type(doc) is dict and set(doc) == {"sources", "tombstones", "known_occurrences", "excluded_roots", "known_snapshots"},
          "invalid_selection")
    sources, tombstones, known, excluded, snapshots = (doc[x] for x in (
        "sources", "tombstones", "known_occurrences", "excluded_roots", "known_snapshots"))
    _need(type(sources) is list and 0 < len(sources) <= 128 and type(tombstones) is list
          and all(_hex(x) for x in tombstones) and len(set(tombstones)) == len(tombstones)
          and type(known) is dict and all(_hex(k) and _hex(v) for k, v in known.items())
          and type(excluded) is list and all(type(x) is str and Path(x).is_absolute()
                                               and ".." not in Path(x).parts for x in excluded),
          "invalid_selection")
    _need(type(snapshots) is dict and all(
        _hex(k) and type(v) is dict and set(v) == {"bytes", "sha256"}
        and type(v["bytes"]) is int and 0 < v["bytes"] <= MAX_FILE and _hex(v["sha256"])
        for k, v in snapshots.items()), "invalid_known_snapshots")
    _need(_classify(doc) != "credential_blocked", "credential_blocked")
    seen = set()
    for entry in sources:
        _need(type(entry) is dict and set(entry) == {
            "root", "path", "source_ns", "dialect", "session_stream_id", "source_kind"
        } and all(type(v) is str for v in entry.values())
              and _id(entry["source_ns"]) and _id(entry["session_stream_id"])
              and entry["source_kind"] in ("history_archive", "human_original_directory"),
              "invalid_source_selection")
        root, rel = Path(entry["root"]), Path(entry["path"])
        _need(root.is_absolute() and root != Path(root.anchor) and not rel.is_absolute()
              and rel.anchor == "" and ".." not in rel.parts and rel.suffix.lower() == ".jsonl",
              "invalid_source_selection")
        path = root / rel
        _need(all(not (path == Path(e) or Path(e) in path.parents) for e in excluded),
              "protected_source_path")
        _need(path not in seen, "duplicate_source_selection")
        seen.add(path)
    return sources, set(tombstones), known, snapshots


@dataclass(frozen=True)
class Frame:
    start: int
    end: int
    prefix: str
    raw_hash: str
    obj: dict | None
    problem: str | None


def _frames(data):
    result, offset = [], 0
    prefix = hashlib.sha256()
    lines = data.split(b"\n")
    if data.endswith(b"\n"):
        lines.pop()
    for line in lines:
        # Only LF seals a frame. A standalone CR must not split it.
        raw = line + b"\n" if offset + len(line) < len(data) else line
        start, offset = offset, offset + len(raw)
        obj, issue = None, None
        if not raw.endswith(b"\n"):
            issue = "unsealed_tail"
        else:
            try:
                obj = _decode(raw)
            except HistoryError as exc:
                issue = str(exc)
        result.append(Frame(start, offset, prefix.hexdigest(), _digest(raw), obj, issue))
        prefix.update(raw)
    return result


def _session(entry, frames):
    expected = entry["session_stream_id"]
    dialect = entry["dialect"]
    if dialect not in DIALECTS:
        return "unknown_dialect"
    if dialect.startswith("codex-"):
        first = frames[0].obj
        if not first or first.get("type") != "session_meta" or type(first.get("payload")) is not dict:
            return "missing_session_header"
        p = first["payload"]
        if p.get("id") != expected or p.get("session_id", expected) != expected:
            return "session_identity_mismatch"
        if p.get("forked_from_id") or p.get("forked_from_ordinal_exclusive") is not None:
            return "fork_origin_unverified"
        if p.get("parent_thread_id") or p.get("agent_path") not in (None, "", "/root"):
            return "subagent_stream"
        if type(p.get("source")) is dict or p.get("source") in ("subagent", "sub_agent") or p.get("thread_source") in ("subagent", "sub_agent", "agent"):
            # Unknown structured source could denote a sidechain.
            return "unverified_session_source"
        if any(f.obj and any(
                body.get(k, expected) != expected for body in (f.obj, f.obj.get("payload"))
                if type(body) is dict for k in ("session_id", "sessionId", "thread_id"))
               for f in frames[1:]):
            return "session_identity_mismatch"
        if any(f.obj and f.obj.get("type") == "session_meta" for f in frames[1:]):
            return "repeated_session_header"
    else:
        ids = [f.obj.get("sessionId") for f in frames if f.obj and "sessionId" in f.obj]
        if not ids or any(x != expected for x in ids):
            return "session_identity_mismatch"
    return None


@dataclass(frozen=True)
class Observation:
    part: str
    uid: str | None
    role: str
    text: str
    original: object
    timestamp: object
    model: object = None
    mirror: bool = False
    tool: str | None = None
    origin: str = "unverified_logged_role"
    client_uid: str | None = None


def _blocks(items, kind, *, reasoning=False):
    _need(type(items) is list and items, "unknown_content_shape")
    texts = []
    for item in items:
        _need(type(item) is dict, "unknown_content_shape")
        if reasoning and item.get("type") in ("thinking", "redacted_thinking"):
            continue
        _need(type(item.get("type")) is str and item["type"] in kind
              and type(item.get("text")) is str, "unknown_content_shape")
        texts.append(item["text"])
    _need(bool(texts), "no_visible_text")
    return texts


def _message(role, texts, uid, at, model=None, mirror=False, origin="unverified_logged_role",
             client_uid=None):
    _need(role in ("user", "assistant") and (uid is None or _id(uid))
          and (client_uid is None or (role == "user" and _id(client_uid))), "invalid_occurrence_identity")
    _need(all(type(x) is str for x in texts), "unknown_content_shape")
    _need(any(texts), "no_visible_text")
    # preserve original text code points byte-exactly for single and concatenated blocks
    return Observation("message", uid, role, "".join(texts), [role, "".join(texts)],
                       at, model, mirror, origin=origin, client_uid=client_uid)


def _tool(kind, uid, name, original, at):
    _need(_id(uid) and (name is None or type(name) is str), "invalid_tool_identity")
    # Never copy tool arguments or output into the representation. They are
    # nevertheless scanned and original-hashed for equality/conflict checks.
    label = "历史工具调用（结果未知）" if kind == "tool_call" else "历史工具结果记录（执行未独立核验）"
    if _id(name):
        label += "：" + name
    return Observation(kind, uid, "tool", label, [kind, name, original], at, tool=name)


def _claim_origin(data, role):
    # A host role is only a declaration. Explicit automation/relay metadata
    # keeps it distinct from a primary user submission; neither is authority.
    if (data.get("kind") in ("automation", "delegation", "relay")
            or data.get("source") in ("automation", "delegation", "relay")
            or data.get("parent_tool_use_id") or data.get("parent_agent_id")
            or data.get("delegated_by")):
        return "unverified_owner_relay"
    return "user_submission_claim" if role == "user" else "historical_model_reply_claim"


def _shown(data):
    _need(all(k not in data or type(data[k]) is bool for k in ("displayed", "is_draft", "isDraft")),
          "unknown_display_marker")
    return not (data.get("displayed") is False or data.get("is_draft") is True
                or data.get("isDraft") is True or data.get("phase") in ("draft", "reasoning")
                or data.get("status") in ("in_progress", "incomplete", "started"))


def _codex(frame, dialect):
    o = frame.obj
    t, p, at = o.get("type"), o.get("payload"), o.get("timestamp")
    _need(type(p) is dict, "unknown_frame_shape")
    if t in ("session_meta", "turn_context", "compacted"):
        return [], "context_metadata"
    if t == "event_msg":
        kind = p.get("type")
        if kind in ("token_count", "turn_started", "turn_complete", "task_started", "task_complete",
                    "item_started", "agent_reasoning", "agent_reasoning_raw_content",
                    "agent_message_content_delta", "agent_reasoning_delta"):
            return [], "transient_or_context"
        if kind == "item_completed":
            item = p.get("item")
            _need(type(item) is dict, "unknown_item_shape")
            typ, uid = item.get("type"), item.get("id")
            if typ in ("HookPrompt", "Reasoning", "SubAgentActivity", "CollabAgentToolCall",
                       "ContextCompaction"):
                return [], "injected_or_sidechain"
            _need(dialect == "codex-rollout-items-v1", "dialect_mismatch")
            if typ in ("UserMessage", "AgentMessage"):
                role = "user" if typ == "UserMessage" else "assistant"
                _need(item.get("role", role) == role and _id(uid), "ambiguous_message_identity")
                if not _shown(item):
                    return [], "undisplayed_draft"
                client_uid = item.get("client_id") if role == "user" else None
                _need(client_uid is None or _id(client_uid), "ambiguous_message_identity")
                # A rendered/moderated item may not be the displayed raw model text.
                _need(not item.get("moderation") and not item.get("format")
                      and not item.get("rendered"), "unverified_display")
                texts = _blocks(item.get("content"), {"text"})
                return [_message(role, texts, uid, at, item.get("model"),
                                 origin=_claim_origin(item, role), client_uid=client_uid)], None
            if typ in ("CommandExecution", "McpToolCall", "DynamicToolCall", "FunctionCallOutput"):
                if not _shown(item):
                    return [], "transient_tool"
                observed = any(item.get(k) is not None for k in ("output", "result", "aggregated_output"))
                kind = "tool_result" if observed else "tool_call"
                return [_tool(kind, uid, item.get("tool", item.get("name")), item, at)], None
            raise HistoryError("unknown_item_type")
        if kind in ("user_message", "agent_message"):
            _need(type(p.get("message")) is str, "unknown_content_shape")
            _need(not p.get("images") and not p.get("local_images") and not p.get("text_elements"),
                  "unresolved_attachment")
            # In items mode legacy messages can occur as mirrors, but only a
            # shared structured id can prove equivalence; never text-match.
            mirror = dialect == "codex-rollout-items-v1"
            uid = p.get("id")
            role = "user" if kind == "user_message" else "assistant"
            _need(p.get("role", role) == role, "ambiguous_message_identity")
            if not _shown(p):
                return [], "undisplayed_draft"
            client_uid = p.get("client_id") if role == "user" else None
            _need(client_uid is None or _id(client_uid), "ambiguous_message_identity")
            if mirror:
                _need(_id(uid) or _id(client_uid), "unproven_mirror")
            return [_message(role, [p["message"]], uid, at, p.get("model"), mirror,
                             _claim_origin(p, role), client_uid=client_uid)], None
        raise HistoryError("unknown_event_type")
    if t == "response_item":
        kind = p.get("type")
        if kind == "reasoning":
            return [], "private_reasoning"
        if kind == "message":
            role = p.get("role")
            if role in ("developer", "system"):
                return [], "injected_context"
            _need(role in ("user", "assistant"), "unknown_role")
            # Raw model-context messages alone cannot witness display or user
            # submission. Only an exact item identity may coalesce with a UI event.
            if not _shown(p):
                return [], "undisplayed_draft"
            texts = _blocks(p.get("content"), {"input_text"} if role == "user" else {"output_text"})
            _need(_id(p.get("id")), "unproven_context_mirror")
            origin = _claim_origin(p, role)
            if _claim_origin(o, role) == "unverified_owner_relay":
                origin = "unverified_owner_relay"
            return [_message(role, texts, p["id"], at, p.get("model"), True, origin)], None
        if kind in ("function_call", "function_call_output"):
            k = "tool_call" if kind == "function_call" else "tool_result"
            _need(_id(p.get("call_id")), "invalid_tool_identity")
            payload_key = "arguments" if k == "tool_call" else "output"
            _need(payload_key in p and p[payload_key] is not None, "missing_tool_payload")
            if dialect == "codex-rollout-items-v1" and k == "tool_result":
                # Item-completed and raw response output have different id
                # vocabularies. Do not promote an unpaired mirror as an event.
                raise HistoryError("unproven_tool_result_mirror")
            return [_tool(k, p.get("call_id"), p.get("name"),
                          p.get("arguments") if k == "tool_call" else p.get("output"), at)], None
        raise HistoryError("unknown_response_type")
    raise HistoryError("unknown_frame_type")


def _claude(frame):
    o = frame.obj
    typ, at = o.get("type"), o.get("timestamp")
    if o.get("isSidechain") is True:
        return [], "sidechain"
    if "isSidechain" in o:
        _need(type(o["isSidechain"]) is bool, "unknown_sidechain_marker")
    if typ in ("system", "summary", "file-history-snapshot", "queue-operation"):
        return [], "context_metadata"
    _need(typ in ("user", "assistant"), "unknown_frame_type")
    m, uid = o.get("message"), o.get("uuid")
    _need(type(m) is dict and m.get("role") == typ and _id(uid)
          and _id(o.get("sessionId")), "unknown_message_shape")
    # No natural-language prefix heuristics: these are explicit meta markers.
    if o.get("isMeta") is True or o.get("isCompactSummary") is True or not _shown(o):
        return [], "injected_context"
    _need(all(k not in o or type(o[k]) is bool for k in ("isMeta", "isCompactSummary")),
          "unknown_meta_marker")
    items = m.get("content")
    if typ == "user" and type(items) is str:
        return [_message(typ, [items], uid, at, origin=_claim_origin(o, typ))], None
    _need(type(items) is list and items, "unknown_content_shape")
    results, texts = [], []
    if typ == "assistant":
        _need(_id(m.get("id")) and m.get("stop_reason") in ("end_turn", "tool_use", "stop_sequence"),
              "unsealed_assistant_message")
    for item in items:
        _need(type(item) is dict, "unknown_content_shape")
        kind = item.get("type")
        if kind in ("thinking", "redacted_thinking") and typ == "assistant":
            continue
        if kind == "text" and type(item.get("text")) is str:
            texts.append(item["text"])
        elif kind == "tool_use" and typ == "assistant":
            results.append(_tool("tool_call", item.get("id"), item.get("name"), item.get("input"), at))
        elif kind == "tool_result" and typ == "user":
            _need("content" in item and item["content"] is not None, "missing_tool_payload")
            results.append(_tool("tool_result", item.get("tool_use_id"), None, item, at))
        else:
            raise HistoryError("unknown_content_shape")
    if texts:
        # Claude API message ids may represent multiple transcript rows. The
        # caller checks that the complete assistant message is a single row.
        results.append(_message(typ, texts, m.get("id") if typ == "assistant" else uid,
                                at, m.get("model"), origin=_claim_origin(o, typ)))
    return results, None if results else "private_reasoning"


def _parse_observations(entry, frame):
    try:
        if entry["dialect"].startswith("codex-"):
            return _codex(frame, entry["dialect"])
        return _claude(frame)
    except (TypeError, KeyError, UnicodeError):
        # A JSON object can still contain an incompatible field type.
        raise HistoryError("unknown_frame_shape") from None


def _stream_key(entry):
    family = "codex-rollout" if entry["dialect"].startswith("codex-") else "claude-code-jsonl"
    return entry["source_ns"], family, entry["session_stream_id"]


def _identities(entry, frame, obs):
    # The domain is part of the occurrence identity. A native string
    # "client:x" cannot collide with a client id "x".
    keys = []
    if obs.uid is not None:
        keys.append(["native_id", obs.uid])
    if obs.client_uid is not None:
        keys.append(["client_id", obs.client_uid])
    if not keys:
        keys.append(["byte_start", frame.start, frame.prefix])
    identities = [[*_stream_key(entry), [obs.part, *key]] for key in keys]
    return [(_digest(_stable(identity)), identity) for identity in identities]


def _block(*reasons):
    return "credential_blocked" if "credential_blocked" in reasons else next(
        (reason for reason in reasons if reason), None)


class _OccurrenceGroups:
    """Union only native/client aliases co-observed in a valid structured event."""

    def __init__(self):
        self.parent = {}
        self.identities = {}
        self.observations = []
        self.blocked = []

    def _root(self, key):
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def add(self, identities, observation=None, blocked=None, *, link=True):
        for key, identity in identities:
            self.parent.setdefault(key, key)
            self.identities[key] = identity
        first = identities[0][0]
        if link:
            for key, _ in identities[1:]:
                a, b = self._root(first), self._root(key)
                if a != b:
                    self.parent[max(a, b)] = min(a, b)
        if observation is not None:
            self.observations.append((first, observation))
        if blocked:
            # On a malformed envelope its individual valid ids may be
            # quarantined, but its claimed pairing is not proof of an alias.
            for key, _ in identities:
                self.blocked.append((key, blocked))

    def groups(self):
        groups = {}
        for key, identity in self.identities.items():
            group = groups.setdefault(self._root(key), {"aliases": {}, "observations": [], "blocked": None})
            group["aliases"][key] = identity
        for key, observation in self.observations:
            groups[self._root(key)]["observations"].append(observation)
        for key, blocked in self.blocked:
            group = groups[self._root(key)]
            group["blocked"] = _block(group["blocked"], blocked)
        return groups.values()


def _ordered_aliases(group):
    # Prefer the client id when both domains are structurally linked: this
    # retains the early legacy submission identity when an item arrives later.
    return sorted(group["aliases"], key=lambda key: (group["aliases"][key][3][1], key))


def _known_message_envelope(entry, frame):
    """Recognize a known message shape without guessing a missing identity."""
    obj = frame.obj
    if entry["dialect"].startswith("codex-"):
        payload = obj.get("payload")
        if type(payload) is not dict:
            return False
        if obj.get("type") == "event_msg":
            if payload.get("type") in ("user_message", "agent_message"):
                return True
            item = payload.get("item")
            return (payload.get("type") == "item_completed" and type(item) is dict
                    and item.get("type") in ("UserMessage", "AgentMessage"))
        return obj.get("type") == "response_item" and payload.get("type") == "message"
    return entry["dialect"] == "claude-code-jsonl-v1" and obj.get("type") in ("user", "assistant")


def _declared_occurrence(entry, frame):
    """A malformed known envelope with a clear id can quarantine its mirrors.

    Unknown envelope families and duplicate JSON keys never supply an id.
    Do not try to recover one from damaged raw text.
    """
    obj = frame.obj
    client_uid = None
    if entry["dialect"].startswith("codex-"):
        p = obj.get("payload")
        if type(p) is not dict:
            return None
        typ, uid, kind = p.get("type"), p.get("id"), "message"
        if obj.get("type") == "event_msg" and typ == "item_completed":
            p = p.get("item")
            if type(p) is not dict or p.get("type") not in ("UserMessage", "AgentMessage"):
                return None
            typ, uid = p.get("type"), p.get("id")
        elif obj.get("type") == "response_item" and typ in ("function_call", "function_call_output"):
            kind = "tool_call" if typ == "function_call" else "tool_result"
            uid = p.get("call_id")
        elif not ((obj.get("type") == "event_msg" and typ in ("user_message", "agent_message"))
                  or (obj.get("type") == "response_item" and typ == "message")):
            return None
        if typ in ("UserMessage", "user_message") and _id(p.get("client_id")):
            client_uid = p["client_id"]
    elif obj.get("type") in ("user", "assistant"):
        m = obj.get("message")
        if type(m) is not dict:
            return None
        kind = "message"
        uid = m.get("id") if obj["type"] == "assistant" else obj.get("uuid")
    else:
        return None
    uid = uid if _id(uid) else None
    if uid is None and client_uid is None:
        return None
    return _identities(entry, frame, Observation(kind, uid, "unknown", "", None, None,
                                                  client_uid=client_uid))


def _parts(text, frame):
    """Storage representation chunks; raw source span identifies the whole frame."""
    chunks, buf, count, start, offset = [], [], 0, 0, 0
    for char in text:
        size = len(char.encode("utf-8"))
        if buf and (len(buf) == PART_CHARS or count + size > PART_BYTES):
            chunks.append(("".join(buf), start, offset))
            buf, count, start = [], 0, offset
        buf.append(char)
        count += size
        offset += size
    chunks.append(("".join(buf), start, offset))
    return [{"part_index": i, "part_total": len(chunks), "representation_byte_span": [a, b],
             "raw_byte_span": [frame.start, frame.end], "raw_sha256": frame.raw_hash,
             "purifier_version": PURIFIER_VERSION, "part_sha256": _digest(value.encode("utf-8")),
             "text": value} for i, (value, a, b) in enumerate(chunks)]


def reassemble(parts, expected_sha256):
    """Validate exact complete slices before making a representation available."""
    _need(type(parts) is list and parts and _hex(expected_sha256), "incomplete_parts")
    text, offset, source = [], 0, None
    for i, p in enumerate(parts):
        _need(type(p) is dict and set(p) == {"part_index", "part_total", "representation_byte_span",
              "raw_byte_span", "raw_sha256", "purifier_version", "part_sha256", "text"}
              and p.get("part_index") == i
              and type(p.get("part_index")) is int and p.get("part_total") == len(parts)
              and type(p.get("part_total")) is int and p.get("purifier_version") == PURIFIER_VERSION
              and type(p.get("text")) is str and _hex(p.get("raw_sha256")), "invalid_parts")
        span = p.get("raw_byte_span")
        _need(type(span) is list and len(span) == 2 and all(type(x) is int for x in span)
              and 0 <= span[0] < span[1], "invalid_parts")
        key = [span, p["raw_sha256"]]
        _need(source is None or source == key, "different_original_parts")
        source = key
        try:
            raw = p["text"].encode("utf-8")
        except UnicodeError:
            raise HistoryError("invalid_parts") from None
        position = p.get("representation_byte_span")
        _need(type(position) is list and len(position) == 2 and all(type(x) is int for x in position)
              and bool(raw) and len(p["text"]) <= PART_CHARS and len(raw) <= PART_BYTES
              and p.get("representation_byte_span") == [offset, offset+len(raw)]
              and p.get("part_sha256") == _digest(raw), "invalid_parts")
        text.append(p["text"])
        offset += len(raw)
    result = "".join(text)
    _need(_digest(result.encode("utf-8")) == expected_sha256, "representation_digest_mismatch")
    return result


def _claim(value):
    if type(value) is not str or not value:
        return {"status": "unknown"}
    # Preserve short structured declarations only, never infer their truth.
    return {"status": "unverified", "value": value if _id(value) else None,
            "declaration_sha256": _digest(value.encode("utf-8"))}


def preview(selection):
    """Return deterministic private preview; never open a database or write files."""
    sources, tombstones, known, prior = _selection(selection)
    snapshots, isolates, stripped, framesets = [], [], [], []
    occurrences = _OccurrenceGroups()
    protected_streams, protected_fallback_streams = set(), set()
    total, count_frames = 0, 0

    def hold(index, frame, reason):
        item = {"source_index": index, "reason": reason}
        if frame is not None:
            item["raw_byte_span"] = [frame.start, frame.end]
        isolates.append(item)

    for i, e in enumerate(sources):
        path = Path(e["root"]) / e["path"]
        try:
            root = Path(e["root"])
            _need(root in path.parents and _classify([str(path), e["source_ns"], e["session_stream_id"]])
                  is None, "source_metadata_protected")
            _checked_path(root, True)
            _need(total < MAX_SELECTION, "selection_size_limit")
            data = _read(path, min(MAX_FILE, MAX_SELECTION - total))
            total += len(data)
            count_frames += data.count(b"\n") + int(not data.endswith(b"\n"))
            _need(count_frames <= MAX_FRAMES, "selection_frame_limit")
        except (OSError, HistoryError) as exc:
            hold(i, None, str(exc) if isinstance(exc, HistoryError) else "source_unavailable")
            snapshots.append({"source_index": i, "status": "unavailable"})
            continue
        frames = _frames(data)
        complete = not any(f.problem for f in frames)
        reason = _session(e, frames)
        # A valid session header can impose a higher floor on its every
        # observation. Do not skip it before resolving exact mirror aliases.
        protection = (_classify(frames[0].obj) if reason is None and e["dialect"].startswith("codex-")
                      else None)
        selection_id = _digest(_stable([e["source_ns"], e["session_stream_id"], str(path)]))
        old = prior.get(selection_id)
        if old is not None:
            n = old["bytes"]
            if len(data) < n or data[n-1:n] != b"\n" or _digest(data[:n]) != old["sha256"]:
                reason = "known_prefix_changed"
        # Parse shape before claiming a complete event prefix. Unknown or
        # unsealed logical records cannot validate a replica's prefix.
        shape_complete = complete and reason is None
        if shape_complete:
            for f in frames:
                try:
                    _parse_observations(e, f)
                except HistoryError as exc:
                    if str(exc) not in ("unproven_context_mirror", "unproven_mirror",
                                       "unproven_tool_result_mirror"):
                        shape_complete = False
                        break
        snap = {"source_index": i, "selection_id": selection_id, "sha256": _digest(data),
                "bytes": len(data), "complete_jsonl": complete, "complete_event_shapes": shape_complete,
                "status": "isolated" if reason or protection or not complete else "selected"}
        snapshots.append(snap)
        framesets.append((i, e, data, frames, snap, reason, protection))
        if protection:
            hold(i, None, "session_metadata_protected")
        if reason:
            hold(i, None, reason)
        for f in frames:
            if f.problem:
                hold(i, f, f.problem)
        # Any malformed or unsealed source cannot certify its whole stream:
        # other separately selected complete replicas can still be reviewed.
        if not complete:
            hold(i, None, "incomplete_stream")

    # Equal/short streams can be suppressed only after a strict byte and
    # complete-frame prefix check under the same declared native stream.
    for i, e, data, frames, snap, reason, protection in framesets:
        if reason or protection or not snap["complete_event_shapes"]:
            continue
        same = [(j, d, s) for j, other, d, _, s, err, protected in framesets
                if j != i and not err and not protected and s["complete_event_shapes"]
                and all(e[k] == other[k] for k in ("source_ns", "dialect", "session_stream_id"))]
        supersets = [(j, d) for j, d, _ in same if d.startswith(data) and
                     (len(d) > len(data) or (d == data and j < i))]
        if supersets:
            j, d = min(supersets, key=lambda item: (-len(item[1]), item[0]))
            snap.update(status="duplicate" if d == data else "verified_prefix", selected_superset=j)
        elif any(not data.startswith(d) and not d.startswith(data) for _, d, _ in same):
            snap["status"] = "divergent"

    # Process every complete replica even if prefix/equal; this guarantees a
    # blocked identity in any mirror cannot be washed by selecting another.
    for i, e, data, frames, snap, reason, protection in framesets:
        if reason or (not snap["complete_jsonl"] and not protection):
            continue
        # A structured assistant fragment grouping not known to be complete is
        # quarantined together rather than guessing how delta/rewrites combine.
        repeats = {}
        if e["dialect"] == "claude-code-jsonl-v1":
            for f in frames:
                m = f.obj.get("message")
                if f.obj.get("type") == "assistant" and type(m) is dict and _id(m.get("id")):
                    repeats[m["id"]] = repeats.get(m["id"], 0) + 1
        for f in frames:
            if f.problem:
                if protection:
                    # The selected stream's header and session were checked,
                    # but this damaged event supplies no trustworthy identity.
                    # Keep the ambiguity local to that stream; never parse or
                    # infer an id from the damaged bytes.
                    protected_streams.add(_stream_key(e))
                    protected_fallback_streams.add(_stream_key(e))
                continue
            obj = f.obj
            problem = _block(protection, _classify(obj))
            try:
                obs, discard = _parse_observations(e, f)
            except HistoryError as exc:
                cause = _block(problem, str(exc))
                hold(i, f, cause)
                declared = _declared_occurrence(e, f)
                if declared is not None and cause not in ("unproven_tool_result_mirror", "unproven_mirror"):
                    occurrences.add(declared, blocked=cause, link=False)
                elif protection and (_known_message_envelope(e, f)
                                     or str(exc) in ("unproven_context_mirror", "unproven_mirror")):
                    # This recognized message in a protected replica lacks an
                    # exact id, including known envelopes with malformed
                    # content. Its counterpart cannot be proven distinct
                    # merely by choosing another copy of the same stream.
                    protected_streams.add(_stream_key(e))
                    protected_fallback_streams.add(_stream_key(e))
                continue
            m = obj.get("message")
            if type(m) is dict and _id(m.get("id")) and repeats.get(m["id"], 0) > 1:
                problem = problem or "unsealed_assistant_message"
            if discard:
                if problem:
                    hold(i, f, problem)
                else:
                    stripped.append({"source_index": i, "raw_byte_span": [f.start, f.end], "reason": discard})
            for o in obs:
                obs_problem = _block(problem, _classify(o.original))
                identities = _identities(e, f, o)
                if obs_problem:
                    occurrences.add(identities, blocked=obs_problem)
                    if protection:
                        stream = tuple(identities[0][1][:3])
                        protected_streams.add(stream)
                        if identities[0][1][3][1] == "byte_start":
                            protected_fallback_streams.add(stream)
                    hold(i, f, obs_problem)
                    continue
                original_hash = _digest(_stable(o.original))
                occurrences.add(identities, observation=(i, f, o, original_hash))

    records = []
    for group in sorted(occurrences.groups(), key=lambda group: _ordered_aliases(group)[0]):
        aliases = _ordered_aliases(group)
        oid = aliases[0]
        choices = group["observations"]
        eligible = [x for x in choices if not x[2].mirror]
        hashes = {x[3] for x in choices}
        problem = group["blocked"]
        domains = [identity[3][1] for identity in group["aliases"].values()]
        # A component with more than one distinct id in either domain is
        # ambiguous, not permission to merge different real occurrences.
        cleared = [key for key in aliases if key in tombstones]
        if len(set(domains)) != len(domains):
            problem = _block(problem, "ambiguous_occurrence_alias")
            # Only an explicitly cleared id is reported cleared when the
            # graph itself is ambiguous; all unproven alternatives stay held.
            records.extend({"occurrence_id": key, "state": "cleared"} for key in cleared)
            records.extend({"occurrence_id": key, "state": "quarantined", "reason": problem}
                           for key in aliases if key not in cleared)
            for i, f, _, _ in choices:
                hold(i, f, problem)
            continue
        # All proven aliases precede known/index lookup and output selection.
        if cleared:
            records.append({"occurrence_id": cleared[0], "state": "cleared"})
            continue
        identity = group["aliases"][oid]
        stream = tuple(identity[:3])
        # A protected replica lacking an exact native/client id cannot be
        # assumed distinct based on changed offsets or bytes. The ambiguity
        # is local to that declared stream, never other namespaces/sessions.
        if stream in protected_fallback_streams or ("byte_start" in domains and stream in protected_streams):
            problem = _block(problem, "ambiguous_protected_mirror")
        if problem or len(hashes) != 1 or not eligible:
            state = problem or ("occurrence_conflict" if len(hashes) > 1 else "unproven_mirror")
            records.append({"occurrence_id": oid, "state": "quarantined", "reason": state})
            for i, f, _, _ in choices:
                hold(i, f, state)
            continue
        original_hash = next(iter(hashes))
        matched_known = [key for key in aliases if key in known]
        if matched_known:
            if any(known[key] != original_hash for key in matched_known):
                records.append({"occurrence_id": oid, "state": "quarantined", "reason": "occurrence_conflict"})
                for i, f, _, _ in choices:
                    hold(i, f, "occurrence_conflict")
            else:
                records.append({"occurrence_id": matched_known[0], "state": "already_known"})
            continue
        i, f, o, _ = min(eligible, key=lambda x: (x[1].start, x[1].raw_hash, x[0]))
        cleaned = HOME.sub("<HOME>", o.text)
        parts = _parts(cleaned, f)
        representation_hash = _digest(cleaned.encode("utf-8"))
        _need(reassemble(parts, representation_hash) == cleaned, "invalid_reassembly")
        # Final post-transformation check is supplementary, not a lower-level reclassification.
        if _classify(cleaned):
            records.append({"occurrence_id": oid, "state": "quarantined", "reason": "representation_protected"})
            hold(i, f, "representation_protected")
            continue
        origin_claim = ("unverified_owner_relay" if any(
            x[2].origin == "unverified_owner_relay" for x in choices) else o.origin)
        records.append({
            "occurrence_id": oid, "identity": identity, "state": "candidate",
            "identity_aliases": [{"occurrence_id": key, "identity": group["aliases"][key]}
                                 for key in aliases],
            "level_floor": "private", "layer": 3, "action_scope": "none", "worker_eligible": False,
            "source_index": i, "observation_count": len(choices), "original_content_sha256": original_hash,
            "representation_kind": "purified" if o.part != "message" or cleaned != o.text else "observed_text",
            "representation_sha256": representation_hash, "parts": parts,
            "independent_evidence": "unverified",
            "attribution": {"observer": "offline_history_reader", "speaker_claim": o.role,
                            "origin_claim": origin_claim,
                            "speaker_proof": "unverified",
                            "producer_claim": _claim(o.model), "submitter_proof": "unknown",
                            "historical_time": _claim(o.timestamp), "delivery_proof": "unknown",
                            "delegated_signer": "unknown", "authorizer": "unknown",
                            "executor": "unknown", "actual_recipients": "unknown",
                            "authorization_proof": "unknown", "actual_outcome": "unknown"},
        })
    body = {"purifier_version": PURIFIER_VERSION, "selection_sha256": _digest(_stable(selection)),
            "sources": snapshots, "isolations": isolates, "stripped": stripped, "occurrences": records,
            "ledger_written": False, "newborn_bytes": 0, "action_scope": "none",
            "complete_candidates": sum(x["state"] == "candidate" for x in records)}
    return {"manifest": body, "sha256": _digest(_stable(body))}


def validate(selection, expected_sha256):
    """Re-read and recompute whole selection; no old or changed snapshot is accepted."""
    _need(_hex(expected_sha256), "invalid_preview_digest")
    result = preview(selection)
    if result["sha256"] != expected_sha256 or preview(selection)["sha256"] != expected_sha256:
        return {"status": "changed", "reason": "preview_snapshot_changed"}
    # Exact bytes matching a preview does not cure unresolved frames or grant
    # permission. Distinguish integrity of the reviewed partial manifest.
    return {"status": "verified_with_pending" if result["manifest"]["isolations"] else "verified", **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "validate"):
        sub = cmds.add_parser(name)
        sub.add_argument("--selection", required=True, type=Path)
        if name == "validate":
            sub.add_argument("--expect", required=True)
    args = parser.parse_args(argv)
    try:
        selection = _decode(_read(args.selection, MAX_FILE))
        result = preview(selection) if args.command == "preview" else validate(selection, args.expect)
        print(_stable(result).decode("ascii"))
        return 1 if result.get("status") == "changed" else 0
    except (HistoryError, RecursionError, OverflowError) as exc:
        reason = str(exc) if isinstance(exc, HistoryError) else "selection_too_complex"
        print(_stable({"status": "refused", "reason": reason}).decode("ascii"))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
