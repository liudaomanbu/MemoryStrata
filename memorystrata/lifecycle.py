"""Harness-neutral lifecycle records and an owned-stream compaction guard.

A record's shape never proves its source. The owner binds a verified, live
stream to a local guard. Public callbacks, MCP data and tool output cannot
be used as that stream, even when their fields look like host events.
"""
from dataclasses import dataclass
from enum import Enum
from threading import RLock

from .wire import require
from .workspace import Workspace

EVENT_BUDGET = 4096


class Kind(str, Enum):
    STARTUP = "startup"
    INPUT = "input"
    TURN_END = "turn_end"
    COMPACTION_REMINDER = "compaction_reminder"
    COMPACTION_START = "compaction_start"
    COMPACTION_END = "compaction_end"


@dataclass(frozen=True)
class LifecycleEvent:
    kind: Kind
    context_id: str | None = None
    turn_id: str | None = None
    operation_id: str | None = None
    terminal: str | None = None
    prompt: str | None = None


def valid_id(value):
    return type(value) is str and 0 < len(value) <= 512


class TrustedLifecycle:
    """One verified ordered event stream, one bound workspace and scope.

    `source` is a process-local identity kept by the adapter that owns and
    verifies the stream. It is not a bearer value to serialize or infer
    from the event, and does not attest an unverified OS callback.
    """

    def __init__(self, workspace, scope, context_id, *, source):
        require(valid_id(context_id) and source is not None, "trusted context binding required")
        self.scope, self.context_id = scope, context_id
        self.workspace = workspace
        self._source = source
        self._lock = RLock()
        self._events = set()
        self._pending = {}
        self._ended = {}
        self._fault = False
        self.rebind(workspace)

    def rebind(self, workspace):
        """Only after independent authorization by the verified host."""
        with self._lock:
            old = self.workspace
            require(not self._fault and not self._pending and type(workspace) is Workspace
                    and workspace.root == old.root and workspace.identity == old.identity
                    and workspace.scope_active(self.scope), "need a fresh authorized host binding")
            self.workspace = workspace

    def safe_to_dispatch(self):
        with self._lock:
            return not self._fault and not self._pending and self.workspace.scope_active(self.scope)

    def _reserve(self, key):
        if len(self._events) >= EVENT_BUDGET:
            self._fault = True
            require(False, "event capacity reached; bind a fresh native context")
        self._events.add(key)

    def _end_turn(self, turn, terminal):
        if not valid_id(turn) or terminal not in ("completed", "failed", "interrupted"):
            self._fault = True
            return
        if turn in self._ended:
            if self._ended[turn] != terminal:
                self._fault = True
            return
        # Keep completed turn IDs too: an out-of-order first compaction start
        # for an already ended turn must not rotate a newer authorization.
        if len(self._ended) >= EVENT_BUDGET:
            self._fault = True
            return
        self._ended[turn] = terminal
        for key in [k for k in self._pending if k[0] == turn]:
            if terminal == "completed" and not self._pending[key]:
                self._fault = True
            del self._pending[key]

    def observe(self, event, *, source):
        """Return true only when an accepted start retired the bound epoch."""
        if (source is not self._source or type(event) is not LifecycleEvent
                or event.context_id != self.context_id or type(event.kind) is not Kind):
            return False
        with self._lock:
            if self._fault:
                return False
            if event.kind is Kind.TURN_END:
                self._end_turn(event.turn_id, event.terminal)
                return False
            if event.kind not in (Kind.COMPACTION_START, Kind.COMPACTION_END):
                return False

            turn, identity = event.turn_id, event.operation_id
            if not (valid_id(turn) and valid_id(identity)):
                self._fault = True
                require(False, "native compaction identity required")
            key = (turn, identity)
            if event.kind is Kind.COMPACTION_END:
                if key in self._pending:
                    self._pending[key] = True
                elif key not in self._events:
                    # An orphan end has no verified starting generation.
                    self._fault = True
                return False
            if key in self._events:
                return False
            if turn in self._ended:
                self._fault = True
                return False
            self._reserve(key)
            self._pending[key] = False
            try:
                # Hold the authorization instance bound at acceptance; do not
                # reload to make a delayed event apply to a different epoch.
                return self.workspace.rotate_context(self.scope)
            except Exception:
                self._fault = True
                raise
