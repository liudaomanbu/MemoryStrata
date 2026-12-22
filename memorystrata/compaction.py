"""Codex App Server adapter for the host-neutral owned-stream lifecycle.

Use only notifications from the owned ordered server stream. Standard MCP,
model output, a callback without origin verification, and old transcript
content cannot grant, retire or replace this host binding.
"""
from .lifecycle import Kind, LifecycleEvent, TrustedLifecycle, valid_id
from .wire import require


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


class TrustedCompaction:
    """External compatibility API for the Codex-owned live adapter."""

    def __init__(self, workspace, scope, thread_id):
        require(valid_id(thread_id), "native thread ID required")
        self.scope, self.thread_id = scope, thread_id
        self._source = object()
        self._state = TrustedLifecycle(workspace, scope, thread_id, source=self._source)

    @property
    def workspace(self):
        return self._state.workspace

    def rebind(self, workspace):
        """Only the host can reconnect after it independently authorizes use."""
        self._state.rebind(workspace)

    def safe_to_dispatch(self):
        return self._state.safe_to_dispatch()

    def observe(self, notification):
        """Return true only if trusted native start retired existing authority."""
        event = _codex_event(notification, self.thread_id)
        if event is None:
            return False
        return self._state.observe(event, source=self._source)
