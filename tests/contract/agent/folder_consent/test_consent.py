"""No observer credential, stale snapshot or old ticket constitutes local consent."""

import importlib.util
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.contracts.interfaces import AdapterError
from app.provisioning.consent import NORMAL, SIDE, LocalConsent, Offer, target_view
from app.provisioning.preview import Directory, Selection, Side
from app.provisioning.remote import RemoteEndpoint
from app.syncthing_adapter.provisioning import ConfigurationChanged
from app.syncthing_adapter.transport import WriteAborted


def selection(char):
    return Selection(node_id=uuid4(), device_id="-".join([char * 7] * 8), directory_id=uuid4())


@pytest.fixture
def offer():
    return Offer(
        operation=uuid4(),
        agent_id=uuid4(),
        source=selection("A"),
        target=selection("B"),
        origin="Center",
        label="Demo",
        folder_id="scc-demo",
        mode="sendreceive",
        members=(),
    )


@pytest.fixture
def exchange(monkeypatch):
    # No local picker, file grants or native profile are needed to poll a result.
    for name in ("folder_choice", "file_control", "local_syncthing"):
        monkeypatch.setitem(sys.modules, name, Mock())
    path = Path(__file__).resolve().parents[4] / "deploy/installer/folder_exchange.py"
    spec = importlib.util.spec_from_file_location("exchange", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("phase", ["changed", "expired", "verified", "cancelled"])
def test_dismissed_result_is_bound_to_registration_device_and_operation(exchange, offer, phase):
    center = exchange.Sharing(SimpleNamespace(source=SimpleNamespace(settings=None)))
    session = SimpleNamespace(agent_id=offer.agent_id, device_id=offer.target.device_id)
    owner = uuid4()
    center.job = SimpleNamespace(
        offer=offer,
        owner=owner,
        phase=phase,
        remote=SimpleNamespace(stopped=True),
        live=lambda: False,
        check_owner=None,
    )
    fields = {"operation": str(offer.operation)}
    center.action("cancel", fields, owner, lambda: True)
    assert center.poll(session, {"operation": str(uuid4())}) == {"status": "idle"}
    for wrong in (
        SimpleNamespace(agent_id=uuid4(), device_id=session.device_id),
        SimpleNamespace(agent_id=session.agent_id, device_id=offer.source.device_id),
    ):
        assert center.poll(wrong, fields) == {"status": "idle"}

    device = SimpleNamespace(stop=Event(), request=lambda _, **data: center.poll(session, data))
    receiver = exchange.Receiver(None, device)
    receiver.consent = LocalConsent(offer, 60)
    assert not receiver.tick()
    assert receiver.phase == phase and not receiver.consent.live()
    center.close()
    assert center.poll(session, fields) == {"status": "idle"}


@pytest.fixture
def view(offer):
    return Side(
        offer.target,
        "a" * 64,
        offer.folder_id,
        offer.source,
        None,
        Directory("empty", "b" * 64, "c" * 64),
        False,
        (),
        "sendreceive",
        (),
        (),
        ("add_device", "create_folder"),
    )


class Local:
    def __init__(self, view):
        self.selection = view.selection
        self.view = view

    def observe(self, counterpart, folder_id):
        assert self.view.counterpart == counterpart
        assert self.view.folder_id == folder_id
        return self.view


def encode(view):
    return SIDE.dump_python(view, mode="json")


def test_only_this_grant_is_valid_and_lifetime_is_bounded(offer, view):
    now = [0]
    consent = LocalConsent(offer, 9999, ticks=lambda: now[0])
    with pytest.raises(WriteAborted):
        consent.approve(offer.target.directory_id)
    local = Local(view)
    consent.choose(local)
    with pytest.raises(WriteAborted):
        consent.current()
    with pytest.raises(WriteAborted):
        consent.approve(uuid4())
    local.view = replace(view, session="d" * 64)
    with pytest.raises(ConfigurationChanged):
        consent.approve(offer.target.directory_id)
    local.view = view
    consent.approve(offer.target.directory_id)
    assert consent.current() == view
    with pytest.raises(WriteAborted):
        consent.approve(offer.target.directory_id)
    now[0] = 300
    with pytest.raises(WriteAborted):
        consent.current()


def test_only_reviewed_changes_advance(offer, view):
    consent = LocalConsent(offer, 60)
    local = Local(view)
    consent.choose(local)
    consent.approve(offer.target.directory_id)
    local.view = replace(view, peer=NORMAL, steps=("create_folder",))
    assert consent.current() == local.view
    local.view = replace(local.view, directory=replace(view.directory, identity="d" * 64))
    with pytest.raises(ConfigurationChanged):
        consent.current()
    local.view = replace(
        view,
        existing=True,
        peer=NORMAL,
        steps=(),
        directory=replace(view.directory, contents="configured"),
        members=(offer.source.device_id, offer.target.device_id),
    )
    assert consent.current() == local.view
    local.view = replace(local.view, members=(*local.view.members, selection("C").device_id))
    with pytest.raises(ConfigurationChanged):
        consent.current()
    consent.cancelled = True
    with pytest.raises(WriteAborted):
        consent.current()


@pytest.mark.parametrize(
    "change",
    [
        dict(selection=selection("B")),
        dict(counterpart=selection("C")),
        dict(folder_id="different"),
        dict(peer=replace(NORMAL, automatic=True)),
        dict(mode="sendonly"),
        dict(steps=("add_member",)),
        dict(session="missing"),
        dict(directory=Directory("unavailable")),
        dict(members=(selection("C").device_id,)),
        dict(warnings=("nonempty_directory",)),
    ],
)
def test_untrusted_or_unrelated_peer_view_is_rejected(offer, view, change):
    with pytest.raises(ConfigurationChanged):
        target_view(offer, encode(replace(view, **change)))


def next_command(remote):
    until = monotonic() + 2
    while monotonic() < until:
        command = remote.poll(None, None)
        if command:
            return command
        sleep(0.005)
    pytest.fail("No request issued")


def test_remote_rejects_rebinding_and_prior_ticket(offer, view):
    remote = RemoteEndpoint(offer, lambda: True, timeout=3)
    with pytest.raises(WriteAborted):
        remote.request("read")
    remote.poll(encode(view), None)
    with pytest.raises(ConfigurationChanged):
        remote.poll(encode(replace(view, session="d" * 64)), None)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(remote.observe, offer.source, offer.folder_id)
        command = next_command(remote)
        ticket = command["ticket"]
        assert remote.ticket_active(ticket, "read")
        assert not remote.ticket_active(ticket, "write")
        assert command["choice"] == str(offer.target.directory_id)
        remote.poll(None, dict(ticket=ticket, status="ok", view=encode(view)))
        assert future.result() == view
        future = pool.submit(remote.send, view, lambda: True)
        second = next_command(remote)
        assert second["kind"] == "write"
        assert not remote.ticket_active(ticket, "read")
        assert remote.poll(None, dict(ticket=ticket, status="ok")) == second
        remote.close()
        with pytest.raises(WriteAborted):
            future.result()
        assert not remote.allows(view)


def test_lost_reply_is_unknown_and_never_automatically_replayed(offer, view):
    remote = RemoteEndpoint(offer, lambda: True, timeout=0.01)
    remote.poll(encode(view), None)
    with pytest.raises(WriteAborted):
        remote.send(view, lambda: False)
    with pytest.raises(AdapterError):
        remote.send(view, lambda: True)
    assert remote.poll(None, None) is None
