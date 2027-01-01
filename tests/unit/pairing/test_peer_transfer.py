"""Local authority, one-time consent and strict HTTPS framing for A28."""

import hashlib
import math
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def peer(monkeypatch):
    for path in (ROOT, ROOT / "deploy/installer", ROOT / "deploy/compose/image"):
        monkeypatch.syspath_prepend(str(path))
    for name in (
        "desktop",
        "desktop.imports",
        "desktop.peer_center",
        "desktop.peer_device",
        "desktop.peer_https",
        "folder_choice",
        "lan_transport",
    ):
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    from desktop import peer_center, peer_device, peer_https

    return SimpleNamespace(center=peer_center, device=peer_device, https=peer_https)


@pytest.fixture
def offer():
    return dict(
        id=uuid4().hex,
        operation=str(uuid4()),
        copy=str(uuid4()),
        device="device",
        direction="send",
        filename="писем.txt",
        size=3,
        sha256=hashlib.sha256(b"abc").hexdigest(),
    )


@pytest.fixture
def inbox(peer, offer):
    grant = dict(
        operation=offer["operation"],
        agent="agent",
        copy=offer["copy"],
        target={"device_id": "device"},
        path="home/shared",
        identity=[1, 2],
    )
    controls = SimpleNamespace(
        lock=threading.Lock(), enabled={offer["operation"]}, data={"a": grant}
    )
    device = SimpleNamespace(
        controls=controls,
        record=dict(agent_id="agent", device_id="device"),
        file_offer=offer,
        summary=lambda: dict(fresh=True),
        request=Mock(return_value={"status": "ok", "data": {}}),
    )
    desktop = SimpleNamespace(window="first", authorized=lambda request: request == "local")
    state = SimpleNamespace(stage="paired", desktop=desktop, device=device)
    return peer.device.Inbox(state)


@pytest.mark.parametrize(
    "changes",
    [
        {"filename": "../secret.txt"},
        {"filename": "ab\u202e.txt"},
        {"filename": "NUL.txt"},
        {"size": True},
        {"size": 0},
        {"size": 15 * 1024 * 1024 + 1},
        {"sha256": "abc"},
        {"direction": "sync"},
        {"path": "local"},
        {"device": "elsewhere"},
        {"copy": "unlisted"},
        {"operation": "other"},
    ],
)
def test_bad_request_is_never_presented(inbox, offer, changes):
    offer.update(changes)
    assert inbox.view(inbox.state.device, "local") is None


def test_preview_is_for_one_version_directory_and_window(inbox, offer):
    device = inbox.state.device
    assert inbox.view(device, "browser") is None
    original = inbox.view(device, "local")
    assert original["directory"] == "shared"
    assert inbox.view(device, "local") == original
    fields = dict(id=offer["id"], choice=original["choice"])
    device.file_offer = dict(offer, sha256="1" * 64)
    with pytest.raises(ValueError):
        inbox.act(device, "allow", fields, "local")
    fields["choice"] = inbox.view(device, "local")["choice"]
    assert fields["choice"] != original["choice"]
    inbox.state.desktop.window = "next"
    with pytest.raises(ValueError):
        inbox.act(device, "allow", fields, "local")
    fields["choice"] = inbox.view(device, "local")["choice"]
    device.controls.data["a"]["identity"][1] = 3
    with pytest.raises(ValueError):
        inbox.act(device, "allow", fields, "local")
    assert not device.request.called
    fields["choice"] = inbox.view(device, "local")["choice"]
    assert inbox.act(device, "deny", fields, "local") == {"phase": "decline"}
    device.file_offer = offer
    assert inbox.view(device, "local") is None
    with pytest.raises(ValueError):
        inbox.act(device, "allow", fields, "local")
    device.request.assert_called_once()


def test_no_preview_while_approving_or_after_revocation(inbox):
    device = inbox.state.device
    preview = inbox.view(device, "local")
    fields = dict(id=preview["id"], choice=preview["choice"])
    with inbox.busy:
        assert inbox.view(device, "local") is None
        with pytest.raises(ValueError):
            inbox.act(device, "allow", fields, "local")
    device.controls.enabled.clear()
    with pytest.raises(ValueError):
        inbox.act(device, "allow", fields, "local")
    assert not device.request.called


@pytest.fixture
def outbox(peer, offer):
    state = SimpleNamespace(hub=object(), desktop=SimpleNamespace(window=123))
    box = peer.center.Outbox(state, SimpleNamespace(identity=lambda request: request))
    box.owner = box.request = ("owner", "session", 123)
    box.offer = offer
    box.scope = (state.hub, None, None, "agent")
    box.until = peer.center.monotonic() + 120
    box.name, box.directory, box.phase = "peer", "shared", "waiting"
    return box


def test_authorized_session_and_live_window_required(outbox, offer, peer, monkeypatch):
    # Crossing a power of two can round (start + 45) - start below 45.
    now = math.nextafter(128, 0, steps=3)
    monkeypatch.setattr(peer.center, "monotonic", lambda: now)
    outbox.until = now + peer.center.LIFETIME
    controls = {offer["operation"]: offer["copy"]}
    assert outbox.pending("unlisted", controls, True) is None
    assert outbox.status(("guest", "", 123)) is None
    assert outbox.pending("agent", controls, True) == offer
    outbox.require_window("agent")
    expired = outbox.windows["agent"] + peer.center.STALE_SECONDS
    now = math.nextafter(expired, 0)
    outbox.require_window("agent")
    for boundary in (expired, math.nextafter(expired, math.inf)):
        now = boundary
        with pytest.raises(HTTPException, match="source_window_required"):
            outbox.require_window("agent")
    assert outbox.pending("unlisted", {}, False) is None
    assert "agent" not in outbox.windows
    assert outbox.pending("agent", controls, False) is None
    assert outbox.status(outbox.owner)["phase"] == "cancelled"


def test_reopen_only_the_exact_copy_without_starting_or_repeating_a_transfer(outbox, offer):
    status = outbox.act(outbox.owner, "status", {"copy": offer["copy"]})
    assert status["id"] == offer["id"] and status["phase"] == "waiting"
    assert outbox.act(outbox.owner, "status", {"copy": str(uuid4())}) is None
    assert outbox.act(("other", "s", 123), "status", {"copy": offer["copy"]}) is None
    assert outbox.phase == "waiting"


def test_offer_bound_to_exact_hub_device_and_version(outbox, offer):
    message = dict(op="direct", credential="local", action="decline", offer=offer)
    hub = outbox.state.hub
    for other, agent, item in [
        (None, "agent", offer),
        (hub, "other", offer),
        (hub, "agent", dict(offer, size=5)),
    ]:
        with pytest.raises(ValueError):
            outbox.peer(other, agent, dict(message, offer=item), ())
    assert outbox.phase == "waiting"
    assert outbox.peer(hub, "agent", message, ()) == {}
    assert outbox.phase == "decline"
    with pytest.raises(ValueError):
        outbox.peer(hub, "agent", message, ())


@pytest.mark.parametrize(
    ("phase", "result"), [("waiting", "expired"), ("staged", "expired"), ("publishing", "unknown")]
)
def test_expiry_erases_bytes_and_never_promises_a_result(outbox, offer, phase, result):
    outbox.phase = phase
    outbox.buffer = b"abc"
    outbox.expire(offer.copy())
    assert outbox.phase == phase
    outbox.expire(offer)
    assert outbox.buffer is outbox.request is outbox.scope is None
    state = outbox.status(outbox.owner)
    assert state["phase"] == result and state["verified"] is False
    assert outbox.act(outbox.owner, "cancel", {"id": offer["id"]}) is None
    assert outbox.status(outbox.owner) is None


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(b"content-length", b"4")],
        [(b"content-length", b"3"), (b"transfer-encoding", b"chunked")],
        [(b"content-length", b"3"), (b"content-encoding", b"gzip")],
    ],
)
def test_invalid_framing_rejected_before_receiving_data(peer, headers):
    https = peer.https
    sock = Mock()
    wire = https.Wire(sock, https.h11.SERVER, https.monotonic() + 5)
    with pytest.raises(ValueError):
        wire.body(headers, 3)
    sock.recv.assert_not_called()


def test_no_different_content_or_ambiguous_format(peer, offer):
    assert peer.https.checked(offer, b"abc") == b"abc"
    for version, data in [
        (offer, b"ab"),
        (offer, b"abd"),
        (dict(offer, filename="item.jpg"), b"abc"),
    ]:
        with pytest.raises(ValueError):
            peer.https.checked(version, data)
