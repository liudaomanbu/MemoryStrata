"""Host-owned stream adapters and the compatible Codex App Server entry point.

Use only notifications from the owned ordered server stream. Standard MCP,
model output, a callback without origin verification, and old transcript
content cannot grant, retire or replace this host binding.
"""
from threading import RLock

from .lifecycle import Kind, LifecycleEvent, TrustedLifecycle, _SessionCompactionRegistry, valid_id
from .wire import Invalid, require


def _codex_event(notification, thread_id):
    if type(notification) is not dict:
        return None
    method, params = notification.get("method"), notification.get("params")
    if type(params) is not dict or params.get("threadId") != thread_id:
        return None
    if method == "turn/completed":
        turn = params.get("turn")
        turn = turn if type(turn) is dict else {}
        return LifecycleEvent(Kind.TURN_END, thread_id, turn_id=turn.get("id"), terminal=turn.get("status"))
    if method not in ("item/started", "item/completed"):
        return None
    item = params.get("item")
    if type(item) is not dict or item.get("type") != "contextCompaction":
        return None
    kind = Kind.COMPACTION_START if method == "item/started" else Kind.COMPACTION_END
    return LifecycleEvent(kind, thread_id, turn_id=params.get("turnId"), operation_id=item.get("id"))


class OwnedLifecycleAdapter:
    """Local adapter, not a public deserializer. Bind one verified stream.

    The owner supplies a fresh object (not an on-wire token) and its decoder.
    Ignore unrelated records with None. Raise on an unclassifiable gap in the
    verified stream: this binding must not dispatch or rebind after a gap.
    """

    def __init__(self, workspace, scope, context_id, *, source, decode):
        require(type(source) is object and callable(decode), "owned stream and decoder required")
        self._source, self._decode, self._context_id = source, decode, context_id
        self._state = TrustedLifecycle(workspace, scope, context_id, source=source)
        self._lock = RLock()
        self._failed = False

    @property
    def workspace(self):
        return self._state.workspace

    def rebind(self, workspace):
        with self._lock:
            require(not self._failed, "bind a fresh verified stream")
            self._state.rebind(workspace)

    def safe_to_dispatch(self):
        with self._lock:
            return not self._failed and self._state.safe_to_dispatch()

    def observe(self, notification, *, source):
        """The identity comes from the verified receiver, never notification."""
        if source is not self._source:
            return False
        with self._lock:
            if self._failed:
                return False
            try:
                event = self._decode(notification, self._context_id)
            except Exception:
                self._failed = True
                # A decoder exception may contain the entire native record.
                raise Invalid("unreadable owned lifecycle event; bind a fresh verified stream") from None
            try:
                if event is None:
                    return False
                require(type(event) is LifecycleEvent and type(event.kind) is Kind,
                        "invalid lifecycle decoder result")
                return self._state.observe(event, source=source)
            except Exception:
                self._failed = True
                raise


class TrustedCompaction:
    """Compatibility API exclusively for the Codex adapter's owned stdout."""

    def __init__(self, workspace, scope, thread_id):
        require(valid_id(thread_id), "native thread ID required")
        self.scope, self.thread_id = scope, thread_id
        self._source = object()
        self._adapter = OwnedLifecycleAdapter(workspace, scope, thread_id,
                                              source=self._source, decode=_codex_event)

    @property
    def workspace(self):
        return self._adapter.workspace

    def rebind(self, workspace):
        """Only the host can reconnect after it independently authorizes use."""
        self._adapter.rebind(workspace)

    def safe_to_dispatch(self):
        return self._adapter.safe_to_dispatch()

    def observe(self, notification):
        """Return true only if trusted native start retired existing authority."""
        return self._adapter.observe(notification, source=self._source)


def _session_codex_event(notification, context_id):
    """Strict variant for an exclusively owned, per-context receiver."""
    require(type(notification) is dict, "invalid owned notification")
    method = notification.get("method")
    if method not in ("item/started", "item/completed", "turn/completed"):
        return None
    params = notification.get("params")
    require(type(params) is dict, "invalid owned notification")
    if method != "turn/completed":
        item = params.get("item")
        require(type(item) is dict, "invalid owned item")
        if item.get("type") != "contextCompaction":
            return None
    # Do not substitute the bound context for a missing native ID. Unlike
    # the legacy multiplexed decoder, a related event on the wrong exclusive
    # receiver is a continuity error, not an unrelated record.
    require(valid_id(params.get("threadId")), "native context identity required")
    return _codex_event(notification, params["threadId"])


def _dsh_event(record, context_id):
    """Decode the trusted Cordis receiver envelope, not a Session log file.

    The receiver supplies the independently observed Session identity in
    context_id and the live native SessionEvent in event. Numbered turns,
    stable compactionId and terminal reason come from the native event.
    """
    require(type(record) is dict and type(record.get("event")) is dict,
            "invalid owned dsh event")
    event = record["event"]
    kind = event.get("type")
    if kind in ("compaction/error", "session/end-seed"):
        raise Invalid("owned dsh lifecycle interrupted")
    if kind not in ("compaction/start", "compaction/end", "turn/end"):
        return None
    data = event.get("data")
    require(type(data) is dict and valid_id(record.get("context_id")),
            "invalid owned dsh event")
    if "error" in data:
        # Error presence, including an unexpected shape or empty message,
        # must never be interpreted as successful completion.
        raise Invalid("owned dsh compaction failed")
    turn = data.get("turn")
    require(type(turn) is int and 0 <= turn <= (1 << 53) - 1,
            "verified numbered dsh turn required")
    turn = f"dsh-turn-{turn}"
    if kind == "turn/end":
        reason = data.get("reason")
        require(type(reason) is dict and reason.get("kind") in
                ("completed", "error", "aborted", "blocked", "max-tokens"),
                "unknown dsh terminal reason")
        terminal = {"completed": "completed", "error": "failed",
                    "aborted": "interrupted", "blocked": "failed", "max-tokens": "failed"}[reason["kind"]]
        return LifecycleEvent(Kind.TURN_END, record["context_id"], turn_id=turn, terminal=terminal)
    operation = data.get("compactionId")
    require(valid_id(operation), "verified dsh operation required")
    phase = Kind.COMPACTION_START if kind == "compaction/start" else Kind.COMPACTION_END
    return LifecycleEvent(phase, record["context_id"], turn_id=turn, operation_id=operation)


def _pi_event(record, context_id):
    """Decode an owned Pi RPC/extension receiver envelope.

    Native RPC compaction notifications don't identify a paired operation
    on their own. Only the verified receiver can associate its exclusive
    run and compaction identity and observe the final settled state.
    """
    require(type(record) is dict and type(record.get("event")) is dict,
            "invalid owned Pi event")
    event = record["event"]
    kind = event.get("type")
    if (kind in ("session_compact_failed", "extension_error", "session_shutdown")
            or (kind == "auto_retry_end" and event.get("success") is not True)):
        raise Invalid("owned Pi lifecycle interrupted")
    if kind not in ("compaction_start", "compaction_end", "agent_settled"):
        return None
    require(valid_id(record.get("context_id")) and valid_id(record.get("turn_id")),
            "verified Pi run identity required")
    if kind == "agent_settled":
        # agent_end is not the settled boundary: retries and compaction
        # can follow it. The owner must also independently verify outcome.
        terminal = record.get("terminal")
        require(type(event.get("aborted")) is bool and terminal in
                ("completed", "failed", "interrupted")
                and (not event["aborted"] or terminal == "interrupted")
                and "errorMessage" not in event and "error" not in event
                and event.get("willRetry", False) is False,
                "unknown Pi settled outcome")
        return LifecycleEvent(Kind.TURN_END, record["context_id"], turn_id=record["turn_id"],
                              terminal=terminal)
    require(valid_id(record.get("operation_id")) and
            event.get("reason") in ("manual", "threshold", "overflow"),
            "verified Pi operation required")
    if kind == "compaction_end":
        # Verify the documented CompactionResult mandatory fields, not an
        # arbitrary dict. The receiver separately verifies that this is the
        # actual live result of the bound operation. The optional summary
        # metrics are never used as identity/authority and no content is kept.
        result = event.get("result")
        require(event.get("aborted") is False and type(event.get("willRetry")) is bool
                and "errorMessage" not in event and "error" not in event
                and type(result) is dict and type(result.get("summary")) is str
                and valid_id(result.get("firstKeptEntryId"))
                and _token_count(result.get("tokensBefore"))
                and ("estimatedTokensAfter" not in result or
                     _token_count(result["estimatedTokensAfter"])),
                "owned Pi compaction failed")
    phase = Kind.COMPACTION_START if kind == "compaction_start" else Kind.COMPACTION_END
    return LifecycleEvent(phase, record["context_id"], turn_id=record["turn_id"],
                          operation_id=record["operation_id"])


def _token_count(value):
    return type(value) is int and 0 <= value <= (1 << 53) - 1


def _exclusive_codex(record, context_id):
    # A decoded unrelated item could otherwise hide a wrong-context source.
    # The receiver independently binds each incoming notification. Check any
    # native context identity present before dropping non-lifecycle events.
    require(type(record) is dict, "invalid owned Codex event")
    params = record.get("params")
    if type(params) is dict and "threadId" in params:
        require(valid_id(params["threadId"]) and params["threadId"] == context_id,
                "exclusive context required")
    return _session_codex_event(record, context_id)


def _exclusive_receiver(decode, record, context_id):
    # dsh/Pi live receivers always carry their separately verified real
    # context identity, even when forwarding an ordinary notification.
    require(type(record) is dict and valid_id(record.get("context_id"))
            and record["context_id"] == context_id,
            "exclusive context required")
    return decode(record, context_id)


def _exclusive_dsh(record, context_id):
    return _exclusive_receiver(_dsh_event, record, context_id)


def _exclusive_pi(record, context_id):
    return _exclusive_receiver(_pi_event, record, context_id)


class SessionCompactionRegistry(_SessionCompactionRegistry):
    """Owner-only entry for one runtime's exclusive, verified receivers.

    The trusted host constructs this once for its live vault. It supplies
    each independently authorized, not-yet-dispatched Client and process
    local source, chooses the dialect, and keeps the Client inaccessible to
    other dispatchers. The returned private guard is not a public hook or
    model-facing authorization API.
    """

    def bind_context(self, client, context_id, *, source, dialect):
        # The dialect is configured by the verified receiver, not selected
        # by a field in the notification or an untrusted RPC/MCP payload.
        require(type(dialect) is str and dialect in ("codex", "dsh", "pi"),
                "supported owned receiver required")
        decoder = {"codex": _exclusive_codex, "dsh": _exclusive_dsh,
                   "pi": _exclusive_pi}[dialect]
        return self._bind_context(client, context_id, source=source, decode=decoder)
