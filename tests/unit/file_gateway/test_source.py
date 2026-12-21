from uuid import uuid4

import pytest
from app.config import FileTarget
from app.contracts.errors import AppError
from app.contracts.interfaces import NodeConnection
from app.file_gateway.source import FileSourceAdapter

DEVICE_ID = "AAAAAAA" + "-AAAAAAA" * 7
PEER = "BBBBBBB" + "-BBBBBBB" * 7


@pytest.mark.parametrize(
    ("updates", "allowed"),
    [
        ({}, True),
        ({"path": "/srv/other"}, False),
        ({"paused": True}, False),
        ({"type": "receiveonly"}, False),
        ({"id": "unrelated"}, False),
        ({"devices": None}, False),
    ],
)
def test_live_config_verifies_path_and_publishing_mode(monkeypatch, updates, allowed):
    target = FileTarget(
        connection_ref="vps",
        device_id=DEVICE_ID,
        syncthing_folder_id="demo",
        syncthing_path="/srv/shared",
        directory="shared",
        directory_device=1,
        directory_inode=2,
    )
    adapter = FileSourceAdapter(
        NodeConnection(node_id=uuid4(), base_url="http://vps.invalid:8384", api_key="fixture"),
        expected_device_id=DEVICE_ID,
    )
    config = {
        "id": "demo",
        "label": "Shared",
        "paused": False,
        "type": "sendonly",
        "path": "/srv/shared/",
        "devices": [{"deviceID": DEVICE_ID}, {"deviceID": PEER}],
        **updates,
    }

    def get(path, **_):
        if path == "/rest/system/status":
            return {"myID": DEVICE_ID, "startTime": "2026-01-01T00:00:00Z"}
        assert path == "/rest/config/folders/demo"
        return config

    monkeypatch.setattr(adapter, "_json", get)
    try:
        if allowed:
            assert adapter.verify(target) == (DEVICE_ID, PEER)
        else:
            with pytest.raises(AppError) as rejected:
                adapter.verify(target)
            assert rejected.value.status_code == 404
    finally:
        adapter.close()
