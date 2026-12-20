from uuid import UUID

import pytest
from app.config import Settings
from app.contracts.interfaces import AdapterError
from app.registry.resolver import node_connection
from app.syncthing_adapter import HttpAdapterFactory, HttpSyncthingAdapter, ResolvedNode

NODE = UUID(int=1)
FOLDER = "scc-a4-control"


class Transport:
    def __init__(self):
        self.patches = 0

    def request(self, method, path, *, body=None, timeout):
        assert method == "PATCH"
        assert path == f"/rest/config/folders/{FOLDER}"
        assert body == b'{"paused":true}'
        self.patches += 1
        return type("Response", (), {"device_id": "expected"})()

    def close(self):
        pass


def connection(**settings):
    configuration = Settings(
        connections={
            "laptop": {
                "display_name": "Laptop",
                "base_url": "https://private.invalid",
                "api_key": "test-key",
                **settings,
            }
        }
    )
    return node_connection(configuration, "laptop", NODE)


def test_read_only_default_fails_without_contacting_source():
    transport = Transport()
    client = HttpSyncthingAdapter(connection(), transport=transport)
    with pytest.raises(AdapterError) as error:
        client.set_paused(FOLDER, True)
    assert error.value.code == "write_not_allowed"
    assert error.value.write_outcome == "not_applied"
    assert not error.value.retryable
    assert transport.patches == 0


def test_factory_checks_policy_again_after_identity_verification(monkeypatch):
    transport = Transport()
    allowed = ResolvedNode(connection(allow_commands=True), expected_device_id="expected")
    target = allowed
    factory = HttpAdapterFactory(
        lambda node_id: target, transport_factory=lambda configured: transport
    )
    client = factory.for_node(NODE)

    def verify_identity():
        nonlocal target
        target = ResolvedNode(connection(), expected_device_id="expected")

    monkeypatch.setattr(client, "_system", verify_identity)
    with pytest.raises(AdapterError) as error:
        client.set_paused(FOLDER, True)
    assert error.value.code == "write_not_allowed"
    assert error.value.write_outcome == "not_applied"
    assert transport.patches == 0

    target = allowed
    monkeypatch.setattr(client, "_system", lambda: None)
    client.set_paused(FOLDER, True)
    assert transport.patches == 1
    factory.close()
