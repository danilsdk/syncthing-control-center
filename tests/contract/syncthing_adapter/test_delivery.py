from uuid import uuid4

import pytest
from app.contracts.interfaces import AdapterError, NodeConnection
from app.syncthing_adapter.client import HttpSyncthingAdapter

SOURCE = "-".join(["AAAAAAA"] * 8)
PEER = "-".join(["BBBBBBB"] * 8)
TEMPORARY = "-".join(["CCCCCCC"] * 8)
INDEX = {
    "name": "plan.txt",
    "size": 6,
    "type": "FILE_INFO_TYPE_FILE",
    "version": ["SOURCE:2"],
    "blocksHash": "exact",
    **dict.fromkeys(("deleted", "ignored", "invalid", "mustRescan"), False),
}


@pytest.fixture
def adapter():
    client = HttpSyncthingAdapter(
        NodeConnection(node_id=uuid4(), base_url="http://vps.invalid:8384", api_key="fixture"),
        expected_device_id=SOURCE,
    )
    try:
        yield client
    finally:
        client.close()


@pytest.mark.parametrize(
    ("latest", "copies", "indexed", "expected"),
    [
        (INDEX, None, True, set()),
        (INDEX, [{"id": TEMPORARY, "fromTemporary": True}], True, set()),
        (INDEX, [{"id": PEER, "fromTemporary": False}], True, {PEER}),
        (INDEX | {"blocksHash": "other"}, [], False, set()),
        (INDEX | {"version": ["SOURCE:3"]}, [], False, set()),
        (INDEX | {"mustRescan": True}, [], False, set()),
    ],
)
def test_exact_version_proof(adapter, monkeypatch, latest, copies, indexed, expected):
    def get(path, **_):
        assert path == "/rest/db/file?folder=share&file=plan.txt"
        return {"local": INDEX, "global": latest, "availability": copies}

    monkeypatch.setattr(adapter, "_json", get)
    proof = adapter.delivery_proof("share", "plan.txt", 6, "exact")
    assert proof.indexed is indexed
    assert proof.available == expected


def test_scope_distinguishes_paused_offline_and_binding_change(adapter, monkeypatch):
    folder = {
        "id": "share",
        "label": "Shared",
        "paused": False,
        "type": "sendreceive",
        "path": "/srv/share/",
        "devices": [{"deviceID": device} for device in (SOURCE, PEER, TEMPORARY)],
    }
    endpoints = {
        "/rest/system/status": {"myID": SOURCE, "startTime": "2026-01-01T00:00:00Z"},
        "/rest/config/folders/share": folder,
        "/rest/config/devices": [
            {"deviceID": PEER, "paused": True},
            {"deviceID": TEMPORARY, "paused": False},
        ],
        "/rest/system/connections": {"connections": {TEMPORARY: {"connected": False}}},
    }
    monkeypatch.setattr(adapter, "_json", lambda route, **_: endpoints[route])
    assert dict(adapter.delivery_scope("share", "/srv/share").peers) == {
        PEER: "paused",
        TEMPORARY: "offline",
    }
    folder["path"] = "/srv/unassigned"
    with pytest.raises(AdapterError, match="invalid_response"):
        adapter.delivery_scope("share", "/srv/share")
