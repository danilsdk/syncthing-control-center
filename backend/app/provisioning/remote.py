"""A single bounded request on the outbound, authenticated observer connection."""

from threading import Condition
from time import monotonic
from uuid import uuid4

from app.contracts.interfaces import AdapterError
from app.provisioning.consent import Offer, fingerprint, target_view
from app.provisioning.preview import Selection, Side
from app.syncthing_adapter.provisioning import ConfigurationChanged
from app.syncthing_adapter.transport import WriteAborted


class RemoteEndpoint:
    def __init__(self, offer: Offer, allowed, *, timeout=15):
        self.offer = offer
        self.selection = offer.target
        self.allowed = allowed
        self.timeout = timeout
        self.approved: Side | None = None
        self.condition = Condition()
        self.command = None
        self.result = None
        self.stopped = False

    def close(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()

    def allows(self, approved: Side) -> bool:
        return not self.stopped and self.approved == approved and self.allowed()

    def poll(self, approval, reply):
        with self.condition:
            if self.stopped:
                raise WriteAborted()
            if approval is not None:
                side = target_view(self.offer, approval)
                if self.approved and self.approved != side:
                    raise ConfigurationChanged()
                self.approved = side
            if reply and self.command and reply.get("ticket") == self.command["ticket"]:
                if self.result is None:
                    self.result = reply
                    self.condition.notify_all()
                return None
            return self.command if self.result is None else None

    def ticket_active(self, ticket, kind):
        with self.condition:
            return bool(
                not self.stopped
                and self.command
                and self.result is None
                and self.command["ticket"] == ticket
                and self.command["kind"] == kind
            )

    def request(self, kind, expected=None):
        deadline = monotonic() + self.timeout
        with self.condition:
            if self.stopped or not self.approved or self.command is not None:
                raise WriteAborted()
            self.command = {
                "ticket": str(uuid4()),
                "kind": kind,
                "choice": str(self.selection.directory_id),
                "expected": fingerprint(expected) if expected else None,
            }
            try:
                while not self.stopped and self.result is None:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise AdapterError("timeout")
                    self.condition.wait(remaining)
                if self.stopped:
                    raise WriteAborted()
                result = self.result
            finally:
                self.command = self.result = None
        if result.get("status") == "changed":
            raise ConfigurationChanged()
        if result.get("status") == "denied":
            raise WriteAborted()
        if result.get("status") != "ok":
            raise AdapterError("unreachable")
        return result

    def observe(self, counterpart: Selection, folder_id: str) -> Side:
        if counterpart != self.offer.source or folder_id != self.offer.folder_id:
            raise ConfigurationChanged()
        result = self.request("read")
        return target_view(self.offer, result["view"])

    def send(self, expected: Side, permitted):
        if not permitted() or expected.selection != self.selection:
            raise WriteAborted()
        self.request("write", expected)
