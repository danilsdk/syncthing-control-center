"""B16 with a migrated private database, managed clock and loopback webhook."""

import json
import os
from datetime import UTC, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from app.analytics.alerts.service import reconcile_folder
from app.config import Settings
from app.contracts.locks import AdvisoryLocks
from app.db import Database
from app.delivery.tracker import DeliveryTracker
from app.file_gateway.service import _binding
from app.main import create_app
from app.models import (
    AccessAudit,
    AppUser,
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
from sqlalchemy import delete, select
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
    monkeypatch.delenv("SCC_NOTIFICATION_WEBHOOK_URL", raising=False)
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
    fixture_users = [create_administrator(database, "admin", PASSWORD)]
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
        node_ids = (node.id, second.id)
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
        fixture_users.append(UUID(with_open.user))
        with_open.operator_headers = login(with_open.operator, "observer")
        yield with_open
    finally:
        with_open.admin.close()
        with_open.operator.close()
        app.state.adapters.close()
        with database.session() as db:
            db.execute(delete(AccessAudit).where(AccessAudit.actor_id.in_(fixture_users)))
            db.execute(delete(SyncRule).where(SyncRule.id == rule_id))
            db.execute(delete(Folder).where(Folder.id.in_((folder_id, other_id))))
            db.execute(delete(ManagedNode).where(ManagedNode.id.in_(node_ids)))
            db.execute(delete(AppUser).where(AppUser.id.in_(fixture_users)))
            db.commit()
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


def set_grant(bench, enabled, *, read_files=False):
    result = bench.admin.put(
        f"/api/access/operators/{bench.user}/folders/{bench.folder}",
        headers=bench.admin_headers,
        json={
            "view_status": enabled,
            "read_files": read_files,
            "upload_files": False,
            "manage_folder": False,
        },
    )
    assert result.status_code == 200, result.text


def observe_offline(bench):
    with bench.database.session() as db:
        db.get(SyncRule, bench.rule).enabled = False
        source = db.get(DeliveryRecipient, (bench.version, SOURCE))
        source.state = "available"
        source.confirmed_at = NOW
        db.get(DeliveryRecipient, (bench.version, PEER)).state = "offline"
        db.get(DeliveryVersion, bench.version).deadline_at = None
        db.commit()


def confirm_delivery(bench):
    with bench.database.session() as db:
        peer = db.get(DeliveryRecipient, (bench.version, PEER))
        peer.state = "available"
        peer.observed_at = peer.confirmed_at = bench.clock.now
        db.commit()


def test_operator_sees_only_personal_alerts_without_webhook(bench):
    url = f"/api/notifications/{bench.folder}/alerts"
    other = f"/api/notifications/{bench.other}/alerts"
    settings = f"/api/notifications/{bench.folder}/settings"
    observer = bench.operator
    anonymous = TestClient(bench.app, base_url=ORIGIN)
    try:
        assert anonymous.get(url).status_code == 401
    finally:
        anonymous.close()
    assert observer.get(url).status_code == 404
    set_grant(bench, True)
    with bench.database.session() as db:
        # A previous grant left a receipt for the same user on the other copy.
        db.add(
            NotificationDelivery(
                user_id=UUID(bench.user),
                folder_id=bench.other,
                event_id=uuid4(),
                kind="delivery_delayed",
                state="cancelled",
                attempts=0,
                created_at=NOW,
                next_attempt_at=NOW,
                finished_at=NOW,
            )
        )
        db.commit()
    assert observer.get(other).status_code == 404
    assert observer.get(url).json()["journal"] == []
    for client, headers, delay in (
        (bench.admin, bench.admin_headers, 61),
        (observer, bench.operator_headers, 60),
    ):
        response = client.put(
            settings, headers=headers, json={"enabled": True, "delay_seconds": delay}
        )
        assert response.status_code == 200
    observe_offline(bench)
    bench.clock.now += timedelta(seconds=1)
    run_pass(bench)
    assert bench.admin.get(url).json()["items"] == []
    first = observer.get(url).json()
    assert first["folder_id"] == str(bench.folder)
    assert [(row["state"], row["reason"]) for row in first["items"]] == [("delayed", "offline")]
    assert [(row["kind"], row["state"]) for row in first["journal"]] == [
        ("delivery_delayed", "pending")
    ]
    bench.clock.now += timedelta(seconds=1)
    run_pass(bench)
    admin_entry = bench.admin.get(url).json()["journal"][0]
    bench.clock.now += timedelta(seconds=1)
    confirm_delivery(bench)
    run_pass(bench)
    recovered = observer.get(url).json()
    assert recovered["items"] == []
    assert [(row["kind"], row["state"]) for row in recovered["journal"]] == [
        ("delivery_recovered", "pending"),
        ("delivery_delayed", "cancelled"),
    ]
    assert first["journal"][0]["id"] == recovered["journal"][1]["id"]
    for hidden in (
        "private-fixture",
        SOURCE,
        PEER,
        "Fixture laptop",
        str(bench.other),
        str(bench.version),
        admin_entry["id"],
        "allow_commands",
        "manage_folder",
    ):
        assert hidden not in json.dumps([first, recovered])
    with bench.database.session() as db:
        own = db.scalars(
            select(NotificationDelivery.id).where(
                NotificationDelivery.user_id == UUID(bench.user),
                NotificationDelivery.folder_id == bench.folder,
            )
        )
        assert {str(key) for key in own} == {entry["id"] for entry in recovered["journal"]}

    # Keep the same authenticated session and even retain a different permission.
    set_grant(bench, False, read_files=True)
    assert observer.get(url).status_code == 404
    set_grant(bench, False)
    assert observer.get(url).status_code == 404
    with bench.database.session() as db:
        assert set(
            db.scalars(
                select(AccessAudit.result).where(
                    AccessAudit.actor_id == UUID(bench.user),
                    AccessAudit.action == "notification_alerts",
                    AccessAudit.object_id == bench.folder,
                )
            )
        ) == {"succeeded", "denied"}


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

    observe_offline(bench)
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
    confirm_delivery(bench)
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
        assert [item["state"] for item in restored["journal"]] == ["pending", "cancelled"]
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
        assert [body["kind"] for _, body in received] == ["delivery_recovered"]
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


def queue_delay(bench):
    settings = f"/api/notifications/{bench.folder}/settings"
    response = bench.admin.put(
        settings, headers=bench.admin_headers, json={"enabled": True, "delay_seconds": 60}
    )
    assert response.status_code == 200, response.text
    observe_offline(bench)
    bench.clock.now += timedelta(seconds=1)
    run_pass(bench)
    with bench.database.session() as db:
        return (
            db.scalars(
                select(NotificationDelivery).where(
                    NotificationDelivery.folder_id == bench.folder,
                    NotificationDelivery.kind == "delivery_delayed",
                )
            )
            .one()
            .event_id
        )


def test_recovery_cancels_pending_delay_retry(bench):
    identifier = queue_delay(bench)
    attempts = []

    def send(row):
        attempts.append((row.kind, row.event_id))
        return len(attempts) > 1

    dispatch_due(bench.database, bench.clock, send, operators_enabled=True)
    assert attempts == [("delivery_delayed", identifier)]
    bench.clock.now += timedelta(seconds=10)
    confirm_delivery(bench)
    run_pass(bench)
    dispatch_due(bench.database, bench.clock, send, operators_enabled=True)
    bench.clock.now += timedelta(seconds=20)
    dispatch_due(bench.database, bench.clock, send, operators_enabled=True)
    assert attempts == [("delivery_delayed", identifier), ("delivery_recovered", identifier)]
    journal = bench.admin.get(f"/api/delivery-alerts/{bench.folder}").json()["journal"]
    assert [(row["state"], row["attempts"]) for row in journal] == [("sent", 1), ("cancelled", 1)]


@pytest.mark.parametrize("confirmed", [True, False])
def test_recovery_uses_proof_for_the_replaced_version(bench, confirmed):
    identifier = queue_delay(bench)
    dispatch_due(bench.database, bench.clock, lambda _: True, operators_enabled=True)
    bench.clock.now += timedelta(seconds=1)
    if confirmed:
        confirm_delivery(bench)
    bench.clock.now += timedelta(seconds=1)
    with bench.database.session() as db:
        prior = db.get(DeliveryVersion, bench.version)
        prior.ended_at = bench.clock.now
        db.flush()
        replacement = DeliveryVersion(
            folder_id=prior.folder_id,
            binding=prior.binding,
            filename=prior.filename,
            previous_id=prior.id,
            size=prior.size,
            sha256="e" * 64,
            source="local",
            discovered_at=bench.clock.now,
        )
        db.add(replacement)
        db.flush()
        db.add(
            DeliveryRecipient(
                version_id=replacement.id,
                device_id=PEER,
                state="available",
                observed_at=bench.clock.now,
                confirmed_at=bench.clock.now,
            )
        )
        db.commit()

    run_pass(bench)
    run_pass(bench)
    expected = [("delivery_delayed", "sent", identifier)]
    if confirmed:
        expected.append(("delivery_recovered", "pending", identifier))
    with bench.database.session() as db:
        entries = db.scalars(
            select(NotificationDelivery)
            .where(NotificationDelivery.folder_id == bench.folder)
            .order_by(NotificationDelivery.created_at)
        )
        assert [(row.kind, row.state, row.event_id) for row in entries] == expected
