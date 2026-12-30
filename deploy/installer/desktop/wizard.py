"""Only the current trusted window may initiate a local folder dialog."""

from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

OPERATIONS = frozenset({"recovering", "updating", "transferring", "removing"})
STAGES = frozenset(
    {
        "choose",
        "starting",
        "checkpoint",
        "source",
        "connecting",
        "registering",
        "database",
        "migrations",
        "worker",
        "api",
        "owner",
        "ready",
        "agent",
        "invitation",
        "verify",
        "paired",
        "device",
        "failed",
        "retired",
        "stopped",
        *OPERATIONS,
    }
)


def status(state):
    operation = getattr(state, "operation", None)
    stage, role = state.stage, state.role
    return {
        "v": 1,
        "role": role if role in {"center", "device"} else "unknown",
        "stage": stage if stage in STAGES else "unknown",
        "operation": operation if operation in OPERATIONS else "unknown" if operation else None,
        "notification_owner": "core",
    }


class Picker:
    """One outstanding request per window. Never receive a filesystem path."""

    def __init__(self):
        self.lock = Lock()
        self.pending = None

    def request(self, channel, request, action, fields, target, owner=None):
        key = "agent" if owner is not None else "operation"
        allowed = {key, "control"} if owner is not None else {key}
        if (
            not set(fields) <= allowed
            or not isinstance(fields.get(key), str)
            or not isinstance(fields.get("control", False), bool)
        ):
            raise ValueError
        with self.lock:
            window = channel.window
            if not window or not channel.authorized(request) or window != channel.window:
                raise ValueError
            binding = (window, target, owner, UUID(fields[key]), fields.get("control", False))
            tokens = request.headers.getlist("x-scc-picker")
            if action == "picker" and not tokens:
                ticket = uuid4().hex
                self.pending = (ticket, binding, monotonic() + 30)
                return dict(v=1, id=ticket, action="pick", purpose="folder")
            if not self.pending or tokens != [self.pending[0]]:
                raise ValueError
            _, expected, deadline = self.pending
            self.pending = None
            if expected != binding or monotonic() >= deadline:
                raise ValueError
