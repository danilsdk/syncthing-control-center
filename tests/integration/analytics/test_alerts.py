"""B16 with a migrated private database, managed clock and loopback webhook."""

import json
import os
from datetime import UTC, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.analytics.alerts.service import reconcile_folder
from app.config import Settings
from app.contracts.locks import AdvisoryLocks
from app.db import Database
from app.delivery.tracker import DeliveryTracker
from app.file_gateway.service import _binding
from app.main import create_app
from app.models import (
    DeliveryRecipient,
    DeliveryVersion,
    Folder,
    ManagedNode,
    NotificationDelivery,
    SyncRule,
)
from app.notifications.queue import dispatch_due
from app.notifications.webhook import Webhook
from app.registry.admin import create_administrator
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import make_url

pytestmark = pytest.mark.postgres
ORIGIN = "http://localhost:8000"
SOURCE, PEER = ("-".join([letter * 7] * 8) for letter in "AB")
PASSWORD = "fixture-test-password-b16"
NOW = datetime(2026, 12, 21, 8, tzinfo=UTC)


def login(client, user):
    response = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={"login": user, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


@pytest.fixture
def bench(tmp_path, monkeypatch):
    value = os.getenv("SCC_B16_TEST_DATABASE_URL")
    if value is None:
        pytest.skip("B16 requires an isolated migrated PostgreSQL instance")
    url = make_url(value)
    assert os.getenv("SCC_B16_PRIVATE_CLUSTER") == "b16-private-cluster"
    assert (url.drivername, url.host, url.database, url.username) == (
        "postgresql+psycopg",
        "127.0.0.1",
        "scc_b16_alerts",
        "scc_test",
    )
    assert url.port and url.port != 5432
    monkeypatch.setenv("SCC_FOLDER_OPERATORS_ENABLED", "1")
    area = tmp_path / "demo"
    area.mkdir()
    folder_id, other_id, version_id = uuid4(), uuid4(), uuid4()
    settings = Settings(
        database_url=value,
        observation_interval_seconds=1,
        session_secret="fixture-b16-signing-secret-for-test-only",
        file_root=tmp_path,
        connections={
            "vps": {
                "display_name": "VPS",
                "base_url": "http://unused.invalid:8384",
                "expected_device_id": SOURCE,
                "api_key": "test-key-not-for-network",
            }
        },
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
    clock = SimpleNamespace(now=NOW)
    clock.now_utc = lambda: clock.now
    database = Database(settings)
    database.check_ready()
    create_administrator(database, "admin", PASSWORD)
    target = settings.file_targets[folder_id]
    with database.session() as db:
        node = ManagedNode(
            display_name="Fixture VPS", connection_ref="vps", syncthing_device_id=SOURCE
        )
        second = ManagedNode(
            display_name="Fixture laptop",
            connection_ref="peer",
            syncthing_device_id=PEER,
        )
        db.add_all([node, second])
        db.flush()
        db.add_all(
            [
                Folder(
                    id=folder_id,
                    node_id=node.id,
                    label="Shared",
                    syncthing_folder_id="shared",
                    topology_device_ids=[PEER],
                    topology_observed_at=NOW,
                ),
                Folder(
                    id=other_id,
                    node_id=second.id,
                    label="Shared",
                    syncthing_folder_id="shared",
                    topology_device_ids=[SOURCE],
                    topology_observed_at=NOW,
                ),
            ]
        )
        db.flush()
        rule = SyncRule(
            folder_id=folder_id,
            timezone="UTC",
            days_mask=1,
            start_time=time(9),
            end_time=time(17),
        )
        db.add(rule)
        db.add(
            DeliveryVersion(
                id=version_id,
                folder_id=folder_id,
                binding=_binding(target),
                source="local",
                filename="private-fixture.txt",
                size=64,
                sha256="d" * 64,
                discovered_at=NOW - timedelta(seconds=59),
                checked_at=NOW,
                deadline_at=NOW + timedelta(seconds=45),
            )
        )
        db.flush()
        db.add_all(
            [
                DeliveryRecipient(
                    version_id=version_id,
                    device_id=SOURCE,
                    state="paused",
                    observed_at=NOW,
                ),
                DeliveryRecipient(
                    version_id=version_id,
                    device_id=PEER,
                    state="waiting",
                    observed_at=NOW,
                    required=True,
                ),
            ]
        )
        db.commit()
        rule_id = rule.id

    app = create_app(settings, database, clock=clock)
    with_open = SimpleNamespace(
        app=app,
        clock=clock,
        database=database,
        settings=settings,
        target=target,
        folder=folder_id,
        other=other_id,
        version=version_id,
        rule=rule_id,
    )
    try:
        # Keep clock advances deterministic. Run the same pass used by the lifespan.
        with_open.admin = TestClient(app, base_url=ORIGIN)
        with_open.operator = TestClient(app, base_url=ORIGIN)
        with_open.admin_headers = login(with_open.admin, "admin")
        result = with_open.admin.post(
            "/api/access/operators",
            headers=with_open.admin_headers,
            json={"login": "observer", "password": PASSWORD},
        )
        assert result.status_code == 201, result.text
        with_open.user = result.json()["id"]
        with_open.operator_headers = login(with_open.operator, "observer")
        yield with_open
    finally:
        with_open.admin.close()
        with_open.operator.close()
        app.state.adapters.close()
        database.close()


def run_pass(bench):
    with (
        AdvisoryLocks(bench.database.engine).folder(bench.folder) as lease,
        lease.session() as db,
    ):
        reconcile_folder(
            db,
            bench.settings,
            bench.folder,
            bench.target,
            bench.clock.now,
            operators_enabled=True,
        )
        db.commit()


def set_grant(bench, enabled):
    result = bench.admin.put(
        f"/api/access/operators/{bench.user}/folders/{bench.folder}",
        headers=bench.admin_headers,
        json={
            "view_status": enabled,
            "read_files": False,
            "upload_files": False,
            "manage_folder": False,
        },
    )
    assert result.status_code == 200, result.text


def test_delay_restarts_recovers_and_uses_current_access(bench, monkeypatch):
    url = f"/api/delivery-alerts/{bench.folder}"
    settings = f"/api/notifications/{bench.folder}/settings"
    set_grant(bench, True)
    for client, headers in (
        (bench.admin, bench.admin_headers),
        (bench.operator, bench.operator_headers),
    ):
        assert (
            client.put(
                settings, headers=headers, json={"enabled": True, "delay_seconds": 60}
            ).status_code
            == 200
        )
    assert bench.operator.get(f"/api/notifications/{bench.other}/settings").status_code == 404
    for path in (url, "/api/rules", "/api/executions", "/api/analytics/summary"):
        assert bench.operator.get(path).status_code == 403
    assert (
        bench.operator.post(
            "/api/executions/manual", headers=bench.operator_headers, json={}
        ).status_code
        == 403
    )
    assert (
        bench.operator.post("/api/rules", headers=bench.operator_headers, json={}).status_code
        == 403
    )
    run_pass(bench)
    planned = bench.admin.get(url).json()
    assert planned["journal"] == []
    warning = next(item for item in planned["items"] if item["device_id"] == PEER)
    assert warning["state"] == "at_risk"
    assert warning["reason"] == "scheduled_pause"
    assert warning["device_name"] == "Fixture laptop"
    assert warning["deadline_at"] is not None

    with bench.database.session() as db:
        db.get(SyncRule, bench.rule).enabled = False
        source = db.get(DeliveryRecipient, (bench.version, SOURCE))
        source.state = "available"
        source.confirmed_at = NOW
        db.get(DeliveryRecipient, (bench.version, PEER)).state = "offline"
        db.get(DeliveryVersion, bench.version).deadline_at = None
        db.commit()
    run_pass(bench)
    assert bench.admin.get(url).json()["items"] == []
    bench.clock.now += timedelta(seconds=1)
    run_pass(bench)
    run_pass(bench)
    delayed = bench.admin.get(url).json()
    assert [(item["reason"], item["elapsed_seconds"]) for item in delayed["items"]] == [
        ("offline", 60)
    ]
    assert [item["kind"] for item in delayed["journal"]] == ["delivery_delayed"]
    with bench.database.session() as db:
        records = db.scalars(select(NotificationDelivery)).all()
        assert len(records) == 2 and {str(record.user_id) for record in records} >= {bench.user}

    bench.clock.now += timedelta(minutes=4)
    run_pass(bench)
    stale = bench.admin.get(url).json()
    assert [item["state"] for item in stale["items"]] == ["unknown"]
    assert stale["journal"] == delayed["journal"]

    set_grant(bench, False)
    assert bench.operator.get(settings).status_code == 404
    with bench.database.session() as db:
        peer = db.get(DeliveryRecipient, (bench.version, PEER))
        peer.state = "available"
        peer.observed_at = peer.confirmed_at = bench.clock.now
        db.commit()
    # Restart the API. Its observer must queue recovery before any client logs in.
    original_database = bench.database
    bench.database = Database(bench.settings)
    app = create_app(bench.settings, bench.database, clock=bench.clock)
    monkeypatch.setattr(DeliveryTracker, "collect", lambda *_: None)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            deadline = monotonic() + 8
            while monotonic() < deadline:
                with bench.database.session() as db:
                    recovery = db.scalar(
                        select(NotificationDelivery).where(
                            NotificationDelivery.kind == "delivery_recovered"
                        )
                    )
                if recovery is not None:
                    break
                Event().wait(0.05)
            else:
                pytest.fail("Background observer did not record recovery without a browser")
            run_pass(bench)
            login(client, "admin")
            restored = client.get(url).json()
        assert restored["items"] == []
        assert [item["kind"] for item in restored["journal"]] == [
            "delivery_recovered",
            "delivery_delayed",
        ]
        assert all(item["state"] == "pending" for item in restored["journal"])
        assert "private-fixture" not in json.dumps(restored)

        received = []

        class Sink(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.headers["Idempotency-Key"], body))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Sink) as server:
            observer = Thread(target=server.serve_forever)
            observer.start()
            try:
                webhook = Webhook(f"http://127.0.0.1:{server.server_port}/b16")
                dispatch_due(bench.database, bench.clock, webhook, operators_enabled=True)
                dispatch_due(bench.database, bench.clock, webhook, operators_enabled=True)
            finally:
                server.shutdown()
                observer.join()
        assert [body["kind"] for _, body in received] == [
            "delivery_delayed",
            "delivery_recovered",
        ]
        assert len({key for key, _ in received}) == 2
        assert all(body["id"] == key for key, body in received)
        assert all(body["recipient_id"] != bench.user for _, body in received)
        assert all(
            set(body) == {"id", "event_id", "folder_id", "recipient_id", "kind", "created_at"}
            for _, body in received
        )
    finally:
        app.state.adapters.close()
        bench.database.close()
        original_database.close()
