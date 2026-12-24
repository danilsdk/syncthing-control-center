"""The local Syncthing probe must distinguish a live listener from closed sessions."""

import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

ROOT = Path(__file__).resolve().parents[3]
HOST = "127.0.0.1"


@pytest.fixture
def installer(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "deploy/installer"))
    monkeypatch.syspath_prepend(str(ROOT / "deploy/compose/image"))
    for name in ("local_syncthing", "local_stack", "bundle", "runtime"):
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    import local_syncthing

    return local_syncthing


def test_active_listener_never_allows_another_service(installer):
    with socket.socket() as listener:
        listener.settimeout(3)
        if sys.platform != "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, 0))
        listener.listen(1)
        address = listener.getsockname()
        settings = SimpleNamespace(base_url=SecretStr(f"http://{HOST}:{address[1]}"))
        assert not installer.port_available(settings)
        with socket.create_connection(address, timeout=3) as client:
            conn, _ = listener.accept()
            with conn:
                # Close on the server side first to leave a recent TCP session.
                conn.shutdown(socket.SHUT_WR)
                assert client.recv(1) == b""
            assert not installer.port_available(settings)
    if sys.platform == "darwin":
        assert installer.port_available(settings)


def test_port_released_immediately_after_probe(installer):
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        address = probe.getsockname()
    settings = SimpleNamespace(base_url=SecretStr(f"http://{HOST}:{address[1]}"))
    assert installer.port_available(settings)
    with socket.socket() as listener:
        listener.bind(address)
        listener.listen(1)
