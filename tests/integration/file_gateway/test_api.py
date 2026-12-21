"""Run against the isolated PostgreSQL instance described in the A15 design."""

import base64
import hashlib
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.contracts.interfaces import SystemClock
from app.db import Database
from app.demo_files import CHUNK
from app.file_gateway import service
from app.file_gateway.storage import FileDirectory
from app.main import create_app
from app.models import Base, FileUpload, Folder, ManagedNode
from app.registry.admin import create_administrator
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.postgres
DEVICE_ID = "AAAAAAA" + "-AAAAAAA" * 7
PEER = "BBBBBBB" + "-BBBBBBB" * 7
ORIGIN = "http://localhost:8000"
PASSWORD = "file-gateway-test-password"
ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def url():
    value = os.getenv("SCC_A15_TEST_DATABASE_URL")
    if value is None:
        pytest.skip("Set up the isolated PostgreSQL instance first")
    parsed = make_url(value)
    assert parsed.drivername == "postgresql+psycopg"
    assert (parsed.host, parsed.database, parsed.username) == (
        "pg",
        "scc_a15_test",
        "scc_a15",
    )
    assert os.getenv("SCC_A15_PRIVATE_CLUSTER") == "a15-isolated-docker"
    database = Database(Settings(_env_file=None, database_url=value))
    config = Config(str(ROOT / "backend/alembic.ini"))
    try:
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.check(config)
            command.downgrade(config, "a130_pause_overrides")
            assert not inspect(connection).has_table("file_uploads")
            command.upgrade(config, "head")
            command.check(config)
        yield value
    finally:
        database.close()


@pytest.fixture
def gateway(url, tmp_path, monkeypatch):
    folder_id, other_id = uuid4(), uuid4()
    area = tmp_path / "approved"
    area.mkdir()
    info = area.stat()
    settings = Settings(
        _env_file=None,
        database_url=url,
        db_pool_size=1,
        session_secret="test-file-gateway-session-secret-0000",
        connections={
            alias: {
                "display_name": alias,
                "base_url": "http://syncthing.invalid:8384",
                "api_key": "fixture",
                "expected_device_id": device,
            }
            for alias, device in [("publisher", DEVICE_ID), ("other", PEER)]
        },
        file_root=tmp_path,
        file_targets={
            folder_id: {
                "connection_ref": "publisher",
                "device_id": DEVICE_ID,
                "syncthing_folder_id": "shared",
                "syncthing_path": "/srv/replica",
                "directory": area.name,
                "directory_device": info.st_dev,
                "directory_inode": info.st_ino,
            }
        },
    )
    now = SystemClock().now_utc()
    database = Database(settings)
    try:
        with database.session() as db:
            tables = ", ".join(table.name for table in reversed(Base.metadata.sorted_tables))
            db.execute(text(f"TRUNCATE TABLE {tables} CASCADE"))
            for alias, device, folder in (
                ("publisher", DEVICE_ID, folder_id),
                ("other", PEER, other_id),
            ):
                node = ManagedNode(
                    display_name=alias,
                    connection_ref=alias,
                    syncthing_device_id=device,
                    api_status="ok",
                    last_seen_at=now,
                )
                db.add(node)
                db.flush()
                db.add(
                    Folder(
                        id=folder,
                        node_id=node.id,
                        syncthing_folder_id="shared",
                        label="Shared",
                        topology_mode="sendreceive",
                        topology_device_ids=[DEVICE_ID, PEER],
                        topology_observed_at=now,
                    )
                )
            db.commit()
        create_administrator(database, "admin", PASSWORD)
    finally:
        database.close()
    original = service.FileGateway.__init__

    def init(instance, config, db, clock):
        original(instance, config, db, clock, check_source=lambda *_: (DEVICE_ID, PEER))

    monkeypatch.setattr(service.FileGateway, "__init__", init)
    return settings, folder_id, other_id, area


def login(client):
    response = client.post(
        "/api/auth/login",
        json={"login": "admin", "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def part(content, offset=0, upload_id="0123456789abcdef", name="example.txt"):
    return {
        "id": upload_id,
        "name": name,
        "offset": offset,
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "data": base64.b64encode(content[offset : offset + CHUNK]).decode("ascii"),
    }


def test_resume_login_restart_and_changed_version(gateway):
    settings, folder, other, area = gateway
    catalog = f"/api/files/{folder}"
    uploads = catalog + "/uploads"
    content = b"a" * CHUNK + b"finish"
    start = part(content)
    with TestClient(create_app(settings)) as client:
        assert client.get(catalog).status_code == 401
        headers = login(client)
        assert client.get(f"/api/files/{other}").status_code == 404
        assert (
            client.post(f"/api/files/{other}/uploads", json=start, headers=headers).status_code
            == 404
        )
        listing = client.get(catalog).json()
        assert listing["configured_peer_ids"] == [PEER]
        assert [p["relationship"] for p in listing["topology"]["participants"]] == [
            "anchor",
            "confirmed",
        ]
        assert listing["items"] == []
        assert client.post(uploads, json=start).status_code == 403
        for _ in range(2):
            result = client.post(uploads, json=start, headers=headers)
            assert result.json() == {"next_offset": CHUNK, "saved": None}
        assert list(area.iterdir()) == []

    with TestClient(create_app(settings)) as client:
        headers = login(client)
        receipt = uploads + "/" + start["id"]
        assert client.get(receipt).json() == {"next_offset": CHUNK, "saved": None}
        last = part(content, offset=CHUNK)
        complete = client.post(uploads, json=last, headers=headers).json()
        assert complete["next_offset"] == len(content)
        assert client.get(receipt).json() == complete
        assert client.post(uploads, json=last, headers=headers).json() == complete
        saved = complete["saved"]
        destination = area / saved["filename"]
        assert list(area.iterdir()) == [destination]
        assert client.get(catalog).json()["items"] == [saved]
        download = catalog + "/" + saved["id"]
        params = {"sha256": saved["sha256"]}
        assert (
            base64.b64decode(client.get(download, params=params).json()["data"]) == content[:CHUNK]
        )
        stat = destination.stat()
        destination.write_bytes(b"b" + content[1:])
        os.utime(destination, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        response = client.get(download, params=params | {"offset": CHUNK})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "file_changed"
        assert "data" not in response.json()
        assert client.get(receipt).status_code == 409


def test_disabled_and_replaced_mount(gateway):
    settings, folder, _, area = gateway
    url = f"/api/files/{folder}"
    with TestClient(create_app(settings.model_copy(update={"file_targets": {}}))) as client:
        assert client.get(url).status_code == 404
    with TestClient(create_app(settings)) as client:
        headers = login(client)
        original = area.rename(area.with_name("old"))
        area.mkdir()
        assert client.get(url).status_code == 503
        assert (
            client.post(url + "/uploads", json=part(b"hello"), headers=headers).status_code == 503
        )
        assert not list(area.iterdir())
        assert not list(original.iterdir())


def test_quota_abort_and_validation(gateway, monkeypatch):
    settings, folder, _, area = gateway
    uploads = f"/api/files/{folder}/uploads"
    monkeypatch.setattr(service, "QUOTA", CHUNK + 7)
    content = b"a" * CHUNK + b"end"
    with TestClient(create_app(settings)) as client:
        headers = login(client)
        start = part(content)
        assert client.post(uploads, json=start, headers=headers).status_code == 200
        other = part(b"hello", upload_id="1234567890abcdef")
        assert client.post(uploads, json=other, headers=headers).status_code == 413
        receipt = uploads + "/" + start["id"]
        assert client.delete(receipt, headers=headers).status_code == 204
        assert client.get(receipt).status_code == 404
        assert client.post(uploads, json=part(content, CHUNK), headers=headers).status_code == 409
        for invalid in (
            part(b"not pdf", name="test.pdf"),
            part(b"hello", name="../test.txt"),
            part(b"hello") | {"sha256": "0" * 64},
        ):
            assert client.post(uploads, json=invalid, headers=headers).status_code == 422
        assert not list(area.iterdir())
        assert client.post(uploads, json=other, headers=headers).status_code == 200


def test_retry_when_process_stops_after_publication(gateway, monkeypatch):
    settings, folder, _, area = gateway
    uploads = f"/api/files/{folder}/uploads"
    payload = part(b"content")
    publish = FileDirectory.publish

    def interrupted(self, filename, temporary, content):
        publish(self, filename, temporary, content)
        raise OSError("test interruption after publish")

    monkeypatch.setattr(FileDirectory, "publish", interrupted)
    with TestClient(create_app(settings)) as client:
        assert client.post(uploads, json=payload, headers=login(client)).status_code == 503
    assert len(list(area.iterdir())) == 1
    monkeypatch.setattr(FileDirectory, "publish", publish)
    with TestClient(create_app(settings)) as client:
        assert client.post(uploads, json=payload, headers=login(client)).status_code == 200
        with client.app.state.database.session() as db:
            row = db.get(FileUpload, (folder, payload["id"]))
            assert row.published_at is not None
            assert row.data == b""
    assert len(list(area.iterdir())) == 1


def test_mount_change_during_final_source_check(gateway, monkeypatch):
    settings, folder, _, area = gateway
    uploads = f"/api/files/{folder}/uploads"
    original = area.with_name("old")
    with TestClient(create_app(settings)) as client:
        headers = login(client)
        checks = iter((False, True))

        def replace_before_publication(*_):
            if next(checks):
                area.rename(original)
                area.mkdir()
            return DEVICE_ID, PEER

        monkeypatch.setattr(
            client.app.state.file_gateway, "check_source", replace_before_publication
        )
        assert client.post(uploads, json=part(b"new"), headers=headers).status_code == 503
        assert not list(original.iterdir())
        assert not list(area.iterdir())


def test_catalog_and_download_exclude_symlink_and_hardlink(gateway):
    settings, folder, _, area = gateway
    outside = area.parent / "other-file"
    outside.write_bytes(b"private")
    (area / "test-0000000000000000.txt").symlink_to(outside)
    os.link(outside, area / "test-1111111111111111.txt")
    url = f"/api/files/{folder}"
    with TestClient(create_app(settings)) as client:
        login(client)
        assert client.get(url).json()["items"] == []
        for file_id in ("0" * 16, "1" * 16):
            response = client.get(
                url + "/" + file_id, params={"sha256": hashlib.sha256(b"private").hexdigest()}
            )
            assert response.status_code == 409
            assert "data" not in response.json()
