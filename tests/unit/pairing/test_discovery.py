"""Several simultaneous LAN routes, with no broadcast to the developer's network."""

import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

ROOT = Path(__file__).resolve().parents[3]
PIN = "ab" * 32
TAG = "12345678"


@pytest.fixture
def lan(monkeypatch):
    for path in (ROOT, ROOT / "deploy/installer", ROOT / "deploy/compose/image"):
        monkeypatch.syspath_prepend(str(path))
    for name in (
        "lan_device",
        "lan_transport",
        "local_stack",
        "local_syncthing",
        "runtime",
        "folder_exchange",
        "folder_choice",
        "file_control",
        "pause_consent",
        "invitation",
    ):
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    import lan_device
    import lan_transport

    return lan_transport, lan_device


def channel():
    sock = MagicMock()
    sock.__enter__.return_value = sock
    return sock


def test_missing_interface_and_udp_error_do_not_hide_another_route(lan, monkeypatch):
    wire, _ = lan
    hosts = ["10.0.0.1", "10.0.0.2", "192.168.10.2", "192.168.10.3"]
    monkeypatch.setattr(wire, "addresses", lambda _: hosts)
    gone, failed, first, second = [channel() for _ in hosts]
    gone.bind.side_effect = OSError()
    failed.recvfrom.side_effect = OSError()
    host = "192.168.10.4"
    reply = wire.HELLO + (3000).to_bytes(2) + bytes.fromhex(TAG + PIN)
    first.recvfrom.return_value = second.recvfrom.return_value = (
        reply,
        (host, wire.DISCOVERY_PORT),
    )
    monkeypatch.setattr(wire.socket, "socket", Mock(side_effect=[gone, failed, first, second]))
    select = Mock(side_effect=[([failed, first, second], [], []), ([], [], [])])
    monkeypatch.setattr(wire.select, "select", select)
    assert wire.discover(False, PIN) == [wire.code(host, 3000, TAG)]
    gone.sendto.assert_not_called()
    for sock, source in zip([gone, failed, first, second], hosts, strict=True):
        sock.bind.assert_called_once_with((source, 0))
        sock.__exit__.assert_called_once()
    first.sendto.assert_called_once_with(
        wire.HELLO + bytes.fromhex(PIN), ("255.255.255.255", wire.DISCOVERY_PORT)
    )
    assert 0 < select.call_args.args[-1] <= select.call_args_list[0].args[-1] <= 1


def test_isolated_discovery_ignores_nonlocal_and_wrong_pin(lan, monkeypatch):
    wire, _ = lan
    sock = channel()
    reply = wire.HELLO + (3000).to_bytes(2) + bytes.fromhex(TAG + PIN)
    sock.recvfrom.side_effect = [
        (reply, ("192.168.0.1", wire.DISCOVERY_PORT)),
        (reply[:-32] + bytes(32), ("127.0.0.1", wire.DISCOVERY_PORT)),
    ]
    monkeypatch.setattr(wire.socket, "socket", Mock(return_value=sock))
    monkeypatch.setattr(
        wire.select, "select", Mock(side_effect=[([sock], [], []), ([sock], [], []), ([], [], [])])
    )
    assert wire.discover(True, PIN) == []
    sock.bind.assert_called_once_with(("127.0.0.1", 0))
    assert sock.sendto.call_args.args[1] == ("127.0.0.1", wire.DISCOVERY_PORT)


@pytest.mark.parametrize("failure", ["wrong_center", "wrong_reply", "stopped", "disk", "ready"])
def test_relocation_keeps_registration_and_commits_only_a_confirmed_route(
    lan, monkeypatch, failure
):
    wire, module = lan
    prior = wire.code("192.168.0.1", 3000, TAG)
    endpoint = ("192.168.0.2", 4000)
    record = {"pin": PIN, "locator": prior, "agent_id": "original"}
    device = SimpleNamespace(record=record.copy(), isolated=False, stop=Event(), save=Mock())
    candidate = wire.code(*endpoint, "00000000")
    monkeypatch.setattr(module, "discover", Mock(return_value=[candidate]))

    def exchange(address, payload, pinned):
        assert address == endpoint and pinned == PIN and payload == {"op": "ping"}
        if failure == "wrong_center":
            raise ValueError("Wrong center")
        if failure == "stopped":
            device.stop.set()
        return PIN, {"status": "denied" if failure == "wrong_reply" else "ok"}

    monkeypatch.setattr(module, "exchange", exchange)
    if failure == "disk":
        device.save.side_effect = OSError()
        with pytest.raises(OSError):
            module.Device.rediscover(device)
    else:
        module.Device.rediscover(device)
    if failure == "ready":
        device.save.assert_called_once_with()
        assert device.record == {**record, "locator": wire.code(*endpoint, TAG)}
    else:
        assert device.record == record
        if failure != "disk":
            device.save.assert_not_called()
