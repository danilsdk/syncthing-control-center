"""The device must consent locally. Never accept a path or a host from the center."""

import re
import threading
from pathlib import Path
from uuid import UUID, uuid4

from app.demo_files import MAX_FILE
from app.file_gateway.source import AgentFileAdapter
from app.registry.resolver import configured_connection
from folder_choice import checked_directory
from lan_transport import decode

from agent.files import Root

from . import import_storage, peer_https
from .peer_center import filename
from .wizard import OPERATIONS


def valid(offer):
    return (
        isinstance(offer, dict)
        and set(offer)
        == {"id", "operation", "direction", "copy", "device", "filename", "size", "sha256"}
        and re.fullmatch("[0-9a-f]{32}", offer["id"])
        and offer["direction"] in ("send", "fetch")
        and filename(offer["filename"])
        and type(offer["size"]) is int
        and 0 < offer["size"] <= MAX_FILE
        and re.fullmatch("[0-9a-f]{64}", offer["sha256"])
    )


def binding(device, offer):
    controls = device.controls
    (grant,) = (
        b
        for b in controls.data.values()
        if b["operation"] == offer["operation"]
        and b["operation"] in controls.enabled
        and not b.get("stopped")
        and b["agent"] == device.record["agent_id"]
        and b.get("copy") == offer["copy"]
        and b["target"]["device_id"] == offer["device"] == device.record["device_id"]
    )
    return grant


def inspect(state, device, offer):
    """Check cached consent against the live device, exact directory, mode and peers."""
    grant = binding(device, offer)
    path = Path(grant["path"])
    import_storage.physical(path)
    root = Root(checked_directory(state, path))
    if list(root.identity) != grant["identity"]:
        raise ValueError
    source = device.source
    expected = offer["device"]
    if source.problem or not source.settings or source.settings.expected_device_id != expected:
        raise ValueError
    client = AgentFileAdapter(
        configured_connection(source.settings, UUID(grant["target"]["node_id"])),
        expected_device_id=expected,
    )
    try:
        actual = client.file_scope(grant["folder"])
    finally:
        client.close()
    identity, directory, mode, peers, _ = actual
    if (
        identity != expected
        or Path(directory) != path
        or peers != {grant["source"]["device_id"]}
        or mode not in ("receiveonly", "sendreceive")
        or (offer["direction"] == "send" and mode != "sendreceive")
    ):
        raise ValueError
    return root, (root.identity, actual)


def read(root, name):
    with import_storage.pinned(root) as (base, directory):
        return import_storage.read(base / name, directory=directory)


class Inbox:
    def __init__(self, state):
        self.state = state
        self.busy = threading.Lock()
        self.last = None
        self.shown = None
        self.choice = None

    def active(self, device, window):
        state = self.state
        if (
            not window
            or window != state.desktop.window
            or state.stage != "paired"
            or state.device is not device
            or getattr(state, "operation", None) in OPERATIONS
            or not device.summary()["fresh"]
        ):
            raise ValueError

    def view(self, device, request):
        if not self.busy.acquire(False):
            return None
        try:
            return self.preview(device, request)
        finally:
            self.busy.release()

    def preview(self, device, request):
        offer = device.file_offer
        try:
            if not valid(offer) or self.last == offer["id"]:
                return None
            window = self.state.desktop.window
            self.active(device, window)
            if not self.state.desktop.authorized(request):
                raise ValueError
            with device.controls.lock:
                grant = binding(device, offer)
                directory = Path(grant["path"]).name
                context = (device, window, offer.copy(), grant["path"], tuple(grant["identity"]))
                if self.shown != context:
                    self.shown, self.choice = context, uuid4().hex
                return dict(offer, phase="requested", directory=directory, choice=self.choice)
        except (ValueError, KeyError, TypeError):
            self.shown = self.choice = None
            return None

    def act(self, device, action, fields, request):
        if not self.busy.acquire(False):
            raise ValueError
        try:
            offer = device.file_offer
            window = self.state.desktop.window
            if (
                not valid(offer)
                or not self.shown
                or fields != {"id": offer["id"], "choice": self.choice}
                or self.shown[:3] != (device, window, offer)
                or action not in ("allow", "deny")
                or not self.state.desktop.authorized(request)
                or self.last == offer["id"]
            ):
                raise ValueError
            self.active(device, window)
            approved = self.shown[3:]
            with device.controls.lock:
                grant = binding(device, offer)
                if (grant["path"], tuple(grant["identity"])) != approved:
                    raise ValueError
            self.last = offer["id"]
            self.shown = self.choice = None
            try:
                if action == "deny":
                    self.contact(device, offer, "decline")
                    return {"phase": "decline"}
                return self.transfer(device, offer, window, approved)
            except Exception:
                try:
                    self.contact(device, offer, "failed")
                except Exception:
                    pass
                raise
            finally:
                if device.file_offer == offer:
                    device.file_offer = None
        finally:
            self.busy.release()

    @staticmethod
    def contact(device, offer, action):
        reply = device.request("direct", offer=offer, action=action)
        if reply.get("status") != "ok":
            raise ValueError
        return reply["data"]

    def transfer(self, device, offer, window, approved):
        name = offer["filename"]
        push = offer["direction"] == "send"
        with device.controls.lock:
            root, before = inspect(self.state, device, offer)
            if (str(root.path), tuple(root.identity)) != approved:
                raise ValueError
            if push:
                import_storage.destination(root, name, offer["size"])
                data = b""
            else:
                stamp, data = read(root, name)
                peer_https.checked(offer, data)
        channel = self.contact(device, offer, "open")
        remote, _ = decode(device.record["locator"], device.isolated)
        with device.controls.lock:
            self.active(device, window)
            if inspect(self.state, device, offer)[1] != before:
                raise ValueError
            if not push and stamp != read(root, name)[0]:
                raise ValueError
        result = peer_https.exchange(remote[0], device.record["pin"], channel, offer, data)

        def recheck():
            self.active(device, window)
            if inspect(self.state, device, offer)[1] != before:
                raise ValueError
            if not push and stamp != read(root, name)[0]:
                raise ValueError
            self.contact(device, offer, "commit")
            self.active(device, window)

        with device.controls.lock:
            if push:
                import_storage.publish(root, name, result, recheck)
                self.contact(device, offer, "written")
                return {"phase": "written"}
            recheck()
            return {"phase": "saved"}
