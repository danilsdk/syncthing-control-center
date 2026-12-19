import base64
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from app import demo_files as files
from app.api.demo_files import demo_router
from app.config import Settings
from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError, NodeConnection
from app.main import create_app
from app.syncthing_adapter.client import HttpSyncthingAdapter
from fastapi.testclient import TestClient

PART_ID = "0123456789abcdef"
ORIGIN = "http://127.0.0.1:8080"
HEADERS = {"Origin": ORIGIN, "X-CSRF-Token": "a" * 32}


def part(payload=b"Hello", offset=0, **changes):
    return files.Part.model_validate(
        {
            "name": "Проверка.txt",
            "id": PART_ID,
            "size": len(payload),
            "offset": offset,
            "data": base64.b64encode(payload[offset : offset + files.CHUNK]).decode(),
            "sha256": hashlib.sha256(payload).hexdigest(),
            **changes,
        }
    )


def test_chunked_upload_read_back_and_collisions(tmp_path):
    store = files.DemoFiles(tmp_path)
    data = b"A" * files.CHUNK + b"B"
    assert store.append(part(data)) == {"saved": None}
    assert not list(tmp_path.iterdir())
    with pytest.raises(AppError):
        store.append(part(data, files.CHUNK, name="different.txt"))
    saved = store.append(part(data, files.CHUNK))["saved"]
    assert saved["size"] == len(data)
    assert (
        b"".join(
            base64.b64decode(store.read(saved["id"], i, saved["sha256"])["data"])
            for i in [0, files.CHUNK]
        )
        == data
    )
    with pytest.raises(AppError):
        store.append(part())
    assert (tmp_path / saved["filename"]).read_bytes() == data
    store.append(part(id="a" * 16))
    assert len(store.catalog()) == 2


def test_close_before_publish_and_clean_up_failed_link(tmp_path, monkeypatch):
    opened = []
    real_open = files.Path.open

    def track_open(path, mode):
        stream = real_open(path, mode)
        opened.append(stream)
        return stream

    def fail_link(source, target, **kwargs):
        assert opened[0].closed
        raise FileExistsError

    monkeypatch.setattr(files.Path, "open", track_open)
    monkeypatch.setattr(files.os, "link", fail_link)
    with pytest.raises(FileExistsError):
        files.DemoFiles(tmp_path).append(part())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "../s.txt"},
        {"name": "a\\b.txt"},
        {"name": ".stignore"},
        {"name": "report.html"},
        {"name": "pic.png"},
        {"name": "payload.exe"},
        {"data": "!!!"},
        {"sha256": "0" * 64},
        {"size": 42},
    ],
)
def test_bad_files_never_published(tmp_path, changes):
    with pytest.raises(AppError):
        files.DemoFiles(tmp_path).append(part(**changes))
    assert not list(tmp_path.iterdir())


def test_links_and_quota(tmp_path, monkeypatch):
    store = files.DemoFiles(tmp_path)
    other = tmp_path / "private.txt"
    other.write_text("hidden")
    (tmp_path / f"photo-{PART_ID}.jpg").symlink_to(other)
    (tmp_path / "nested").mkdir()
    assert store.catalog() == []
    with pytest.raises(AppError):
        store.read(PART_ID, 0, "0" * 64)
    monkeypatch.setattr(files, "QUOTA", 4)
    with pytest.raises(AppError, match="quota"):
        store.append(part())
    assert other.read_text() == "hidden"


def test_api_is_opt_in_authorized_and_bound_to_target(tmp_path):
    cfg = Settings(allowed_origins=[ORIGIN])
    with TestClient(create_app(cfg)) as client:
        assert client.get("/api/demo-files").status_code == 404
    auth, db, adapters = MagicMock(), MagicMock(), MagicMock()
    auth.authenticate.side_effect = lambda token: (
        SimpleNamespace(
            user=None, csrf_token="a" * 32, expires_at=datetime.now(UTC) + timedelta(hours=1)
        )
        if token == "session"
        else denied()
    )

    def denied():
        raise AppError(401, "authentication_required", "No session")

    node, folder = uuid4(), uuid4()
    lookup = db.session.return_value.__enter__.return_value.execute.return_value.one_or_none
    lookup.return_value = (node, folder)
    app = create_app(cfg, db, routers=[demo_router(tmp_path)], auth=auth, adapters=adapters)
    with TestClient(app) as client:
        path = "/api/demo-files"
        payload = part().model_dump()
        assert client.get(path).status_code == 401
        assert client.post(path, headers=HEADERS, json=payload).status_code == 401
        client.cookies.set("scc_session", "session")
        for headers in [{"Origin": ORIGIN}, {**HEADERS, "Origin": "https://other.invalid"}]:
            assert client.post(path, headers=headers, json=payload).status_code == 403
        assert not list(tmp_path.iterdir())
        assert client.post(path, headers=HEADERS, json=payload).status_code == 200
        response = client.get(path)
        assert response.json()["folder_id"] == str(folder)
        assert response.headers["cache-control"] == "no-store"
        assert client.get(path + "/target").json() == {"folder_id": str(folder)}
        route = path + "/" + PART_ID
        assert client.get(route + "?offset=0").json()["data"] == payload["data"]
        assert client.get(route + "?sha256=bad").status_code == 422
        version = {"sha256": response.json()["items"][0]["sha256"]}
        assert client.get(route, params=version).json()["data"] == payload["data"]
        assert client.get(route, params={"sha256": "0" * 64}).status_code == 409
        adapters.for_node.side_effect = AdapterError("timeout")
        assert client.get(route + "/sync", params=version).json()["paused"] is None
        adapters.for_node.assert_called_once_with(node)
        lookup.return_value = None
        assert client.get(path).status_code == 503


@pytest.mark.parametrize(
    "change,state",
    [
        ("none", "available"),
        ("multi", "available"),
        ("stale_bytes", "unknown"),
        ("no_hash", "unknown"),
        ("global_hash", "unknown"),
        ("temporary", "waiting"),
        ("older", "waiting"),
        ("paused", "paused"),
        ("disconnected", "offline"),
        ("null_offline", "offline"),
        ("null_online", "waiting"),
        ("size", "waiting"),
        ("modified", "waiting"),
        ("deleted", "waiting"),
    ],
)
def test_only_current_full_copy_on_online_peer_counts(change, state):
    filename = "Uploads/photo.jpg"
    data = b"A" * (131073 if change == "multi" else 42)
    blocks = [data[:131072], data[131072:]] if change == "multi" else [data]
    block_hash = hashlib.sha256(b"".join(hashlib.sha256(b).digest() for b in blocks)).digest()
    row = {
        "name": filename,
        "blocksHash": base64.b64encode(block_hash).decode(),
        "size": len(data),
        "modified": "2026-12-10T00:00:00Z",
        "deleted": False,
        "ignored": False,
        "invalid": False,
        "mustRescan": False,
        "type": "FILE_INFO_TYPE_FILE",
        "version": ["v1"],
    }
    latest = {**row}
    if change == "stale_bytes":
        data = b"B" * len(data)
    if change == "no_hash":
        del row["blocksHash"]
    if change == "global_hash":
        latest["blocksHash"] = None
    if change == "older":
        latest["version"] = ["v2"]
    if change == "size":
        row["size"] = 10
    if change == "modified":
        row["modified"] = "2026-12-11T00:00:00Z"
    if change == "deleted":
        row["deleted"] = True
    responses = {
        "/rest/system/status": {"myID": "own", "startTime": "2026-12-01T10:00:00Z"},
        "/rest/config/folders/f": {
            "id": "f",
            "label": "Test",
            "paused": change == "paused",
            "devices": [{"deviceID": "own"}, {"deviceID": "peer"}],
        },
        "/rest/config/devices": [{"deviceID": "peer", "name": "Phone"}],
        "/rest/system/connections": {
            "connections": {"peer": {"connected": change not in ("disconnected", "null_offline")}}
        },
        "/rest/db/file?folder=f&file=Uploads%2Fphoto.jpg": {
            "local": row,
            "global": latest,
            "availability": None
            if change.startswith("null_")
            else [{"id": "peer", "fromTemporary": change == "temporary"}],
        },
    }
    adapter = HttpSyncthingAdapter(
        NodeConnection(node_id=uuid4(), base_url="http://example.test", api_key="fake"),
        expected_device_id="own",
        transport=MagicMock(),
    )
    adapter._json = lambda path, **_: responses[path]
    result = adapter.file_observation("f", filename, data, datetime(2026, 12, 10, tzinfo=UTC))
    if state == "unknown":
        assert result["indexed"] is None
    assert result["peers"] == [{"name": "Phone", "state": state}]


@pytest.mark.parametrize("atomic", [True, False])
def test_every_chunk_belongs_to_the_catalog_version(tmp_path, atomic):
    store = files.DemoFiles(tmp_path)
    data = b"A" * (files.CHUNK + 25)
    store.append(part(data))
    store.append(part(data, files.CHUNK))
    entry = store.catalog()[0]
    version = entry["sha256"]
    assert store.read(PART_ID, 0, version)["data"] == part(data).data
    path = tmp_path / entry["filename"]
    stamp = path.stat().st_mtime_ns
    changed = b"B" * len(data)
    if atomic:
        replacement = tmp_path / "replacement"
        replacement.write_bytes(changed)
        replacement.replace(path)
    else:
        path.write_bytes(changed)
    files.os.utime(path, ns=(stamp, stamp))
    with pytest.raises(AppError) as exc:
        store.read(PART_ID, files.CHUNK, version)
    assert exc.value.code == "file_changed"
    current = store.catalog()[0]["sha256"]
    assert current != version
    assert store.read(PART_ID, files.CHUNK, current)["data"] == part(changed, files.CHUNK).data


def test_catalog_truncates_nanoseconds_like_syncthing_rfc3339(tmp_path):
    store = files.DemoFiles(tmp_path)
    saved = store.append(part())["saved"]
    path = tmp_path / saved["filename"]
    stamp = 1_800_000_000_123_456_900
    files.os.utime(path, ns=(stamp, stamp))
    expected = datetime.fromisoformat("2027-01-15T08:00:00.123456900Z")
    assert store.catalog()[0]["modified"] == expected


def test_handle_and_path_may_report_different_change_times(tmp_path, monkeypatch):
    store = files.DemoFiles(tmp_path)
    saved = store.append(part())["saved"]
    real_fstat = files.os.fstat

    def handle_stat(fd):
        st = real_fstat(fd)
        return SimpleNamespace(
            st_dev=st.st_dev,
            st_ino=st.st_ino,
            st_size=st.st_size,
            st_mtime_ns=st.st_mtime_ns,
            st_ctime_ns=st.st_ctime_ns + 100,
            st_nlink=st.st_nlink,
            st_mode=st.st_mode,
        )

    with monkeypatch.context() as patch:
        patch.setattr(files.os, "fstat", handle_stat)
        assert store.read(PART_ID, 0, saved["sha256"])["data"] == part().data


def test_open_tab_without_digest_pins_first_chunk_and_observation(tmp_path):
    cfg = Settings(allowed_origins=[ORIGIN])
    auth, db, adapters = MagicMock(), MagicMock(), MagicMock()
    auth.authenticate.side_effect = lambda token: SimpleNamespace(
        user=None, csrf_token=token * 32, expires_at=datetime.now(UTC) + timedelta(hours=1)
    )
    db.session.return_value.__enter__.return_value.execute.return_value.one_or_none.return_value = (
        uuid4(),
        uuid4(),
    )
    observed = {
        "paused": False,
        "indexed": True,
        "peers": [{"name": "MacBook", "state": "available"}],
    }
    adapters.for_node.return_value.file_observation.return_value = observed
    app = create_app(cfg, db, routers=[demo_router(tmp_path)], auth=auth, adapters=adapters)
    with TestClient(app) as client:
        client.cookies.set("scc_session", "a")
        path = "/api/demo-files"
        route = path + "/" + PART_ID
        data = b"A" * (files.CHUNK + 5)
        for offset in (0, files.CHUNK):
            assert (
                client.post(path, headers=HEADERS, json=part(data, offset).model_dump()).status_code
                == 200
            )
        item = client.get(path).json()["items"][0]
        assert client.get(route + "/sync").json() == observed
        assert adapters.for_node.return_value.file_observation.call_args.args[2] == data
        assert client.get(route, params={"offset": files.CHUNK}).status_code == 409
        assert client.get(route + "?offset=0").json()["data"] == part(data).data
        assert (
            client.get(route, params={"offset": files.CHUNK}).json()["data"]
            == part(data, files.CHUNK).data
        )
        file = tmp_path / item["filename"]
        stamp = file.stat().st_mtime_ns
        changed = b"B" * len(data)
        file.write_bytes(changed)
        files.os.utime(file, ns=(stamp, stamp))
        fresh = client.get(path).json()["items"][0]
        assert client.get(route, params={"offset": files.CHUNK}).status_code == 409
        assert client.get(route + "/sync").status_code == 409
        client.get(route + "/sync", params={"sha256": fresh["sha256"]}).raise_for_status()
        assert adapters.for_node.return_value.file_observation.call_args.args[2] == changed
        assert (
            client.get(route, params={"sha256": fresh["sha256"]}).json()["data"]
            == part(changed).data
        )
        client.cookies.set("scc_session", "b")
        assert client.get(route, params={"offset": files.CHUNK}).status_code == 409
        assert client.get(route + "?offset=0").json()["data"] == part(changed).data
