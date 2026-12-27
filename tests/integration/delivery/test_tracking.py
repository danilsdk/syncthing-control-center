"""Delivery history on the isolated Linux/PostgreSQL test profile."""

import base64
import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.contracts.interfaces import DeliveryProof, DeliveryScope
from app.db import Database
from app.delivery.tracker import DeliveryTracker
from app.main import create_app
from app.models import Base, Folder, ManagedNode
from app.registry.admin import create_administrator
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[3]
SOURCE = "-".join(["AAAAAAA"] * 8)
PEER = "-".join(["BBBBBBB"] * 8)
SECOND = "-".join(["CCCCCCC"] * 8)
ORIGIN = "http://localhost:8000"
PASSWORD = "delivery-test-password-2026"


class Clock:
    def __init__(self):
        self.now = datetime.now(UTC)

    def now_utc(self):
        return self.now


class Sources:
    def __init__(self):
        self.peers = ((PEER, "waiting"), (SECOND, "offline"))
        self.available = frozenset()
        self.indexed = True

    def for_node(self, _):
        return self

    def delivery_scope(self, folder, path):
        assert (folder, path) == ("shared", "/srv/shared")
        return DeliveryScope(False, self.peers)

    def delivery_proof(self, folder, filename, size, blocks_hash):
        assert folder == "shared" and filename and size and blocks_hash
        return DeliveryProof(self.indexed, self.available)

    def close(self):
        pass


@pytest.fixture
def environment(tmp_path):
    value = os.getenv("SCC_A16_TEST_DATABASE_URL")
    if value is None:
        pytest.skip("Set up the isolated PostgreSQL instance first")
    parsed = make_url(value)
    assert os.getenv("SCC_A16_PRIVATE_CLUSTER") == "a16-isolated-docker"
    assert (parsed.drivername, parsed.host, parsed.database, parsed.username) == (
        "postgresql+psycopg",
        "pg",
        "scc_a16_test",
        "scc_a16",
    )
    area = tmp_path / "shared"
    area.mkdir()
    folder_id, other_id = uuid4(), uuid4()
    settings = Settings(
        _env_file=None,
        database_url=value,
        session_secret="delivery-stand-secret-at-least-32",
        connections={
            "vps": {
                "display_name": "VPS",
                "base_url": "http://vps.invalid:8384",
                "api_key": "fixture",
                "expected_device_id": SOURCE,
            }
        },
        file_root=tmp_path,
        file_targets={
            folder_id: {
                "connection_ref": "vps",
                "device_id": SOURCE,
                "syncthing_folder_id": "shared",
                "syncthing_path": "/srv/shared",
                "directory": area.name,
                "directory_device": area.stat().st_dev,
                "directory_inode": area.stat().st_ino,
            }
        },
    )
    clock, sources = Clock(), Sources()
    db = Database(settings)
    try:
        cfg = Config(str(ROOT / "backend/alembic.ini"))
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
            command.check(cfg)
            tables = ", ".join(table.name for table in reversed(Base.metadata.sorted_tables))
            conn.execute(text(f"TRUNCATE TABLE {tables} CASCADE"))
        with db.session() as session:
            node = ManagedNode(
                display_name="VPS",
                connection_ref="vps",
                syncthing_device_id=SOURCE,
                last_seen_at=clock.now,
                api_status="ok",
            )
            session.add(node)
            session.flush()
            session.add_all(
                [
                    Folder(
                        id=folder_id, node_id=node.id, label="Shared", syncthing_folder_id="shared"
                    ),
                    Folder(
                        id=other_id, node_id=node.id, label="Other", syncthing_folder_id="other"
                    ),
                ]
            )
            session.commit()
        create_administrator(db, "admin", PASSWORD)
        app = create_app(settings, database=db, clock=clock, adapters=sources)
        app.state.file_gateway.check_source = lambda *_: (SOURCE, PEER, SECOND)
        yield app, db, settings, clock, sources, area, folder_id, other_id
    finally:
        db.close()


def login(client):
    response = client.post(
        "/api/auth/login", json={"login": "admin", "password": PASSWORD}, headers={"Origin": ORIGIN}
    )
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def states(version):
    return {item["device_id"]: item for item in version["recipients"]}


def test_background_inventory_versions_and_deadline(environment):
    app, db, settings, clock, source, area, folder, other = environment
    url = f"/api/deliveries/{folder}"
    original = area / "ordinary.txt"
    original.write_bytes(b"first!")
    tracker = DeliveryTracker(settings, db, clock, source)
    tracker.collect(folder, Event())
    with TestClient(app) as client:
        assert client.get(url).status_code == 401
        headers = login(client)
        assert client.get(f"/api/deliveries/{other}").status_code == 404
        (version,) = client.get(url).json()["items"]
        assert version["source"] == "local"
        assert states(version)[PEER]["state"] == "waiting"
        assert states(version)[SECOND]["state"] == "offline"
        goal = {
            "required_device_ids": [PEER],
            "required_evidence": "syncthing",
            "deadline_at": (clock.now + timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
        }
        version_url = url + "/" + version["id"]
        assert client.patch(version_url, json=goal).status_code == 403
        assert client.patch(version_url, json=goal, headers=headers).status_code == 200

    # Start another tracker over the same database with the browser closed.
    clock.now += timedelta(seconds=15)
    source.available = frozenset({PEER, SECOND})
    DeliveryTracker(settings, db, clock, source).collect(folder, Event())
    client = TestClient(app)
    headers = login(client)
    (original_version,) = client.get(url).json()["items"]
    assert original_version["id"] == version["id"]
    assert original_version["deadline_missed"] is True
    assert states(original_version)[PEER]["evidence"] == "syncthing"
    assert states(original_version)[SECOND]["state"] == "offline"
    assert original_version["history_complete"]
    outcome = original_version["original_result"]
    assert outcome == {"revision": 1, "status": "missed", "deadline_at": goal["deadline_at"]}
    new_policy = goal | {
        "deadline_at": (clock.now + timedelta(days=1)).isoformat().replace("+00:00", "Z"),
        "required_device_ids": [SECOND],
        "required_evidence": "device_bytes",
    }
    edited = client.patch(version_url, json=new_policy, headers=headers)
    assert edited.status_code == 200
    assert not edited.json()["deadline_missed"]
    assert edited.json()["original_result"] == outcome
    first, second = edited.json()["policy_revisions"]
    assert first["author_id"] and first["author_id"] == second["author_id"]
    assert first["required_device_ids"] == [PEER] and second["required_device_ids"] == [SECOND]
    assert second["revision"] == 2 and second["origin"] == "manual"
    assert client.get(url + "?offset=1").json()["summary"] == dict(
        due=1, met=0, missed=1, unknown=0, on_time_ratio=0.0
    )

    clock.now += timedelta(seconds=1)
    old_stat = original.stat()
    original.write_bytes(b"other!")
    os.utime(original, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    source.indexed = False
    source.peers = ((PEER, "paused"), (SECOND, "stale"))
    tracker.collect(folder, Event())
    latest, previous = client.get(url).json()["items"]
    assert latest["previous_id"] == previous["id"] == version["id"]
    assert latest["sha256"] != previous["sha256"]
    assert states(latest)[PEER]["state"] == "paused"
    assert states(latest)[SECOND]["state"] == "stale"
    assert states(previous)[PEER]["confirmed_at"] is not None
    assert previous["original_result"] == outcome and latest["original_result"] is None
    assert latest["policy_revisions"] == []
    assert client.get(url + "?limit=1").json()["summary"]["missed"] == 1

    clock.now += timedelta(seconds=1)
    original.rename(area / "renamed.txt")
    tracker.collect(folder, Event())
    renamed, replaced, _ = client.get(url).json()["items"]
    assert renamed["filename"] == "renamed.txt"
    assert renamed["previous_id"] == replaced["id"] and replaced["ended_at"] is not None


def test_gateway_publication_is_recognized_from_its_receipt(environment):
    app, db, settings, clock, sources, area, folder, _ = environment
    body = b"from a web upload"
    client = TestClient(app)
    put = client.post(
        f"/api/files/{folder}/uploads",
        headers=login(client),
        json={
            "id": "abcdef0123456789",
            "name": "web.txt",
            "offset": 0,
            "size": len(body),
            "data": base64.b64encode(body).decode(),
            "sha256": hashlib.sha256(body).hexdigest(),
        },
    )
    assert put.status_code == 200, put.text
    with db.engine.begin() as conn:
        cfg = Config(str(ROOT / "backend/alembic.ini"))
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "a150_file_gateway")
        assert inspect(conn).has_table("file_uploads")
        assert not inspect(conn).has_table("delivery_versions")
        command.upgrade(cfg, "head")
        command.check(cfg)
    file = area / put.json()["saved"]["filename"]
    file.unlink()
    clock.now += timedelta(seconds=1)
    tracker = DeliveryTracker(settings, db, clock, sources)
    tracker.collect(folder, Event())
    tracker.collect(folder, Event())
    (upload,) = client.get(f"/api/deliveries/{folder}").json()["items"]
    assert upload["source"] == "web"
    assert upload["ended_at"] is not None
    assert upload["sha256"] == put.json()["saved"]["sha256"]
