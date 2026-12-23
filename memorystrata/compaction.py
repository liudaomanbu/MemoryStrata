"""Host-owned stream adapters and the compatible Codex App Server entry point.

Use only notifications from the owned ordered server stream. Standard MCP,
model output, a callback without origin verification, and old transcript
content cannot grant, retire or replace this host binding.
"""
from threading import RLock

from .lifecycle import Kind, LifecycleEvent, TrustedLifecycle, valid_id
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
