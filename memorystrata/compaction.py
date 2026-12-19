"""Host control plane for a trusted live Codex App Server connection.

Use only notifications from the owned ordered server stream. Standard MCP,
model output, a callback without origin verification, and old transcript
content cannot grant, retire or replace this host binding.
"""
from threading import RLock

from .wire import require
from .workspace import Workspace

EVENT_BUDGET = 4096


def _valid_id(value):
    return type(value) is str and 0 < len(value) <= 512


class TrustedCompaction:
    """Retire the preexisting authorization at native compaction start."""

    def __init__(self, workspace, scope, thread_id):
        require(_valid_id(thread_id), "native thread ID required")
        self.scope, self.thread_id = scope, thread_id
        self.workspace = workspace
        self._lock = RLock()
        self._events = set()
        self._pending = {}
        self._fault = False
        self.rebind(workspace)

    def rebind(self, workspace):
        """Only the host can reconnect after it independently authorizes use."""
        with self._lock:
            old = self.workspace
            require(not self._fault and not self._pending and type(workspace) is Workspace
                    and workspace.root == old.root and workspace.identity == old.identity
                    and workspace.scope_active(self.scope), "need a fresh authorized host binding")
            self.workspace = workspace

    def safe_to_dispatch(self):
        """Caller must check before protective host execution, not just tool discovery."""
        with self._lock:
            return not self._fault and not self._pending and self.workspace.scope_active(self.scope)

    def _reserve(self, key):
        if len(self._events) >= EVENT_BUDGET:
            self._fault = True
            require(False, "event capacity reached; bind a fresh native thread")
        self._events.add(key)

    def observe(self, notification):
        """Return true only if start retired an existing authorization.

        Route trusted notifications before dispatching any more operations.
        Failure cannot restore the old scope epoch. On lost or invalid
        provenance the host must fail closed and use a fresh trusted thread,
        not reload credentials to compensate.
        """
        method = notification.get("method")
        params = notification.get("params")
        if type(params) is not dict or params.get("threadId") != self.thread_id:
            return False
        if method == "turn/completed":
            turn = params.get("turn")
            if type(turn) is not dict:
                return False
            with self._lock:
                for key in [key for key in self._pending if key[0] == turn.get("id")]:
                    end = turn.get("status")
                    if end not in ("completed", "failed", "interrupted") or (
                            end == "completed" and not self._pending[key]):
                        self._fault = True
                    del self._pending[key]
            return False
        if method not in ("item/started", "item/completed"):
            return False
        item = params.get("item")
        if type(item) is not dict or item.get("type") != "contextCompaction":
            return False
        turn, identity = params.get("turnId"), item.get("id")
        with self._lock:
            if not (_valid_id(turn) and _valid_id(identity)):
                self._fault = True
                require(False, "native compaction identity required")
            key = (turn, identity)
            if method == "item/completed":
                if key in self._pending:
                    self._pending[key] = True
                elif key not in self._events:
                    # An orphan end lacks a recorded starting generation.
                    # Block this host; don't revoke on an unknown generation.
                    self._fault = True
                    self._reserve(key)
                return False
            if key in self._events or self._fault:
                return False
            self._reserve(key)
            self._pending[key] = False
            try:
                # Keep the current trusted binding, never take a fresh scope
                # from disk when receiving a late duplicate notification.
                return self.workspace.rotate_context(self.scope)
            except Exception:
                self._fault = True
                raise
