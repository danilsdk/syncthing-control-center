"""A17 coverage in the existing private PostgreSQL runner, also used by native CI."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.contracts.interfaces import SystemClock
from app.demo_files import CHUNK
from app.main import create_app
from app.models import AppUser, Folder, ManagedNode, NotificationDelivery
from app.registry.admin import create_administrator
from app.registry.security import PasswordHasher, SessionCodec
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

pytestmark = pytest.mark.postgres
ORIGIN = "http://localhost:8000"
ADMIN_PASSWORD = "temporary-a17-test-admin"
OPERATOR_PASSWORD = "temporary-a17-test-operator"
SECRET = "temporary-a17-test-signing-secret" * 2
DEVICES = ["-".join([letter * 7] * 8) for letter in "AB"]


def login(client, username, password):
    response = client.post(
        "/api/auth/login",
        json={"login": username, "password": password},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


@pytest.fixture
def file_root():
    # The native runner requires its private temporary root to be empty after the suite.
    with TemporaryDirectory(prefix="scc-a17-files-") as directory:
        yield Path(directory)


@pytest.fixture
def access(auth_database, file_root, monkeypatch):
    monkeypatch.setenv("SCC_FOLDER_OPERATORS_ENABLED", "1")
    now = SystemClock().now_utc()
    targets, connections = {}, {}
    create_administrator(auth_database, "admin", ADMIN_PASSWORD)
    with auth_database.session() as db:
        for i, device in enumerate(DEVICES):
            alias = f"copy-{i}"
            node = ManagedNode(
                display_name=alias,
                connection_ref=alias,
                syncthing_device_id=device,
                api_status="ok",
                last_seen_at=now,
            )
            root = file_root / alias
            root.mkdir()
            info = root.stat()
            db.add(node)
            db.flush()
            folder = Folder(
                node_id=node.id,
                label="Same name",
                syncthing_folder_id="same",
                actual_paused=False,
                config_observed_at=now,
                topology_mode="sendreceive",
                topology_observed_at=now,
                topology_device_ids=DEVICES,
            )
            db.add(folder)
            db.flush()
            targets[folder.id] = dict(
                connection_ref=alias,
                device_id=device,
                syncthing_folder_id="same",
                syncthing_path=f"/srv/{alias}",
                directory=alias,
                directory_device=info.st_dev,
                directory_inode=info.st_ino,
            )
            connections[alias] = dict(
                display_name=alias,
                base_url="http://not-contacted.invalid:8384",
                expected_device_id=device,
                api_key="fixture-not-a-secret",
            )
        db.commit()

    settings = Settings(
        session_secret=SECRET, connections=connections, file_targets=targets, file_root=file_root
    )
    app = create_app(settings, database=auth_database)
    # Exercise the actual gateway, SQL and temporary files. Source proof is an A15 double.
    app.state.file_gateway.check_source = lambda *_: tuple(DEVICES)
    admin = TestClient(app, base_url=ORIGIN)
    operator = TestClient(app, base_url=ORIGIN)
    try:
        admin_headers = login(admin, "admin", ADMIN_PASSWORD)
        created = admin.post(
            "/api/access/operators",
            json={"login": "operator", "password": OPERATOR_PASSWORD},
            headers=admin_headers,
        )
        assert created.status_code == 201, created.text
        headers = login(operator, "operator", OPERATOR_PASSWORD)
        yield SimpleNamespace(
            admin=admin,
            admin_headers=admin_headers,
            operator=operator,
            headers=headers,
            user_id=created.json()["id"],
            folders=tuple(targets),
            root=file_root,
            settings=settings,
            clock=app.state.clock,
        )
    finally:
        operator.close()
        admin.close()
        app.state.adapters.close()


def grant(access, folder, **changes):
    rights = dict(view_status=False, read_files=False, upload_files=False, manage_folder=False)
    response = access.admin.put(
        f"/api/access/operators/{access.user_id}/folders/{folder}",
        headers=access.admin_headers,
        json=rights | changes,
    )
    assert response.status_code == 200, response.text


def upload_part(content, offset=0):
    return dict(
        id="0123456789abcdef",
        name="private-name.txt",
        size=len(content),
        offset=offset,
        sha256=hashlib.sha256(content).hexdigest(),
        data=base64.b64encode(content[offset : offset + CHUNK]).decode(),
    )


def test_folder_matrix_and_revocation_during_upload(access, monkeypatch):
    first, second = access.folders
    file_api = f"/api/files/{first}"
    uploads = file_api + "/uploads"
    operator, admin = access.operator, access.admin
    content = b"a" * CHUNK + b"content-canary"
    first_part, last_part = upload_part(content), upload_part(content, CHUNK)
    receipt = uploads + "/" + first_part["id"]

    grant(access, first, view_status=True)
    visible = operator.get("/api/access/folders").json()["items"]
    assert [row["id"] for row in visible] == [str(first)]
    assert visible[0]["actual_paused"] is False
    assert operator.get(file_api).status_code == 404
    assert operator.get(f"/api/deliveries/{first}").status_code == 404
    assert operator.post(uploads, json=first_part, headers=access.headers).status_code == 404
    assert operator.get(f"/api/files/{second}").status_code == 404
    assert operator.get("/api/nodes").status_code == 403
    assert operator.get("/api/events").status_code == 403
    assert operator.get("/api/access/operators").status_code == 403
    assert (
        operator.put(
            f"/api/notifications/{first}/settings",
            json={"enabled": True},
            headers={"Origin": ORIGIN},
        ).status_code
        == 403
    )
    assert operator.get("/api/rules").status_code == 403
    assert operator.get("/api/executions").status_code == 403
    assert operator.get("/api/analytics/summary").status_code == 403
    assert operator.get("/api/access/audit").status_code == 403
    assert admin.get(f"/api/files/{second}").status_code == 200

    grant(access, first, upload_files=True)
    row = operator.get("/api/access/folders").json()["items"][0]
    assert row["present"] is None and row["actual_paused"] is None
    assert operator.get(file_api).status_code == 404
    assert operator.post(uploads, json=first_part, headers=access.headers).json() == {
        "next_offset": CHUNK,
        "saved": None,
    }
    assert admin.get(receipt).status_code == 404
    assert operator.get(receipt).json()["next_offset"] == CHUNK

    grant(access, first, view_status=True, read_files=True)
    assert operator.post(uploads, json=last_part, headers=access.headers).status_code == 404
    assert operator.get(receipt).status_code == 404
    assert operator.delete(receipt, headers=access.headers).status_code == 404
    assert list((access.root / "copy-0").iterdir()) == []

    grant(access, first, read_files=True, upload_files=True)
    result = operator.post(uploads, json=last_part, headers=access.headers)
    assert result.status_code == 200, result.text
    saved = result.json()["saved"]
    read = f"{file_api}/{saved['id']}"
    assert (access.root / "copy-0" / saved["filename"]).read_bytes() == content
    assert operator.get(file_api).json()["topology"]["participants"] == []
    assert operator.get(read, params={"sha256": saved["sha256"]}).status_code == 200
    grant(access, first, view_status=True)
    assert (
        operator.get(read, params={"sha256": saved["sha256"], "offset": CHUNK}).status_code == 404
    )

    audit = admin.get("/api/access/audit")
    assert audit.status_code == 200, audit.text
    records = audit.json()["items"]
    assert any(
        r["actor_id"] == access.user_id
        and r["action"] == "file_upload"
        and r["result"] == "denied"
        and r["object_id"] == str(first)
        for r in records
    )
    for value in (
        OPERATOR_PASSWORD,
        SECRET,
        "private-name.txt",
        saved["sha256"],
        first_part["data"],
    ):
        assert value not in audit.text

    stopped = admin.patch(
        f"/api/access/operators/{access.user_id}",
        json={"is_active": False},
        headers=access.admin_headers,
    )
    assert stopped.status_code == 200
    assert operator.get("/api/auth/me").status_code == 401
    enabled = admin.patch(
        f"/api/access/operators/{access.user_id}",
        json={"is_active": True},
        headers=access.admin_headers,
    )
    assert enabled.status_code == 200 and operator.get("/api/auth/me").status_code == 200
    monkeypatch.delenv("SCC_FOLDER_OPERATORS_ENABLED")
    settings = Settings(session_secret=SECRET)
    with TestClient(create_app(settings, database=access.admin.app.state.database)) as disabled:
        assert (
            disabled.post(
                "/api/auth/login",
                json={"login": "operator", "password": OPERATOR_PASSWORD},
                headers={"Origin": ORIGIN},
            ).status_code
            == 401
        )


def test_a2_session_and_admin_survive_upgrade(auth_database):
    config = Config(str(Path(__file__).resolve().parents[3] / "backend/alembic.ini"))
    admin_id = uuid4()
    password_hash = PasswordHasher().hash(ADMIN_PASSWORD)
    with auth_database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "a160_delivery_tracking")
        assert not inspect(connection).has_table("folder_grants")
        connection.execute(
            text(
                "INSERT INTO app_users (id, login, password_hash) VALUES (:id, 'admin', :encoded)"
            ),
            {"id": admin_id, "encoded": password_hash},
        )
        token, _ = SessionCodec(SECRET).issue(admin_id, SystemClock().now_utc())
        command.upgrade(config, "head")
        command.check(config)

    with auth_database.session() as db:
        row = db.get(AppUser, admin_id)
        assert row.role == "administrator" and row.password_hash == password_hash
    with TestClient(create_app(Settings(session_secret=SECRET), database=auth_database)) as client:
        client.cookies.set("scc_session", token)
        assert client.get("/api/auth/me").json()["user"] == {"id": str(admin_id), "login": "admin"}
        assert client.get("/api/nodes").status_code == 200


def test_notifications_retry_in_new_process_and_cancel_on_revocation(access, auth_database):
    first, second = access.folders
    requests = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.headers["Idempotency-Key"], payload))
            self.send_response(503 if len(requests) == 1 else 204)
            self.end_headers()

        def log_message(self, *_args):
            pass

    grant(access, first, view_status=True)
    grant(access, second, view_status=True)
    delivery_ids = []
    for folder in (first, second):
        root = f"/api/notifications/{folder}"
        operator = access.operator
        assert operator.get(root + "/settings").json()["enabled"] is False
        response = operator.put(
            root + "/settings",
            json={"enabled": True, "delay_seconds": 120},
            headers=access.headers,
        )
        assert response.status_code == 200, response.text
        event = {"event_id": str(uuid4())}
        response = operator.post(root + "/test", json=event, headers=access.headers)
        assert response.status_code == 202, response.text
        assert (
            operator.post(root + "/test", json=event, headers=access.headers).json()
            == response.json()
        )
        delivery_ids.append(response.json()["id"])
        assert access.admin.get(root + "/deliveries/" + response.json()["id"]).status_code == 404

    grant(access, second)
    access.operator.close()
    access.admin.close()
    assert not requests

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.daemon_threads = True
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:

            def worker_pass(seconds):
                env = os.environ | {
                    "SCC_DATABASE_URL": auth_database.engine.url.render_as_string(
                        hide_password=False
                    ),
                    "SCC_NOTIFICATION_WEBHOOK_URL": f"http://127.0.0.1:{server.server_port}/test",
                }
                subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        """
from datetime import timedelta
from types import SimpleNamespace
from app.config import Settings
from app.contracts.interfaces import SystemClock
from app.db import Database
from app.notifications.queue import dispatch_due
from app.notifications.webhook import configured_webhook
import sys

now = SystemClock().now_utc() + timedelta(seconds=int(sys.argv[1]))
db = Database(Settings())
try:
    dispatch_due(db, SimpleNamespace(now_utc=lambda: now), configured_webhook(),
                 operators_enabled=True)
finally:
    db.close()
""",
                        str(seconds),
                    ],
                    env=env,
                    check=True,
                    timeout=20,
                )

            worker_pass(0)
            assert len(requests) == 1
            with auth_database.session() as db:
                rows = db.scalars(select(NotificationDelivery)).all()
                assert {row.state for row in rows} == {"pending", "cancelled"}
            worker_pass(31)
        finally:
            server.shutdown()
            thread.join(timeout=5)

    assert len(requests) == 2 and requests[0] == requests[1]
    key, payload = requests[0]
    assert key == delivery_ids[0] == payload["id"]
    assert payload["folder_id"] == str(first) and payload["recipient_id"] == access.user_id
    assert set(payload) == {"id", "event_id", "folder_id", "recipient_id", "kind", "created_at"}
    with auth_database.session() as db:
        deliveries = {str(row.id): row for row in db.scalars(select(NotificationDelivery))}
        assert (deliveries[key].state, deliveries[key].attempts) == ("sent", 2)
        assert deliveries[delivery_ids[1]].state == "cancelled"


def test_downgrade_disables_lone_operator(auth_database):
    config = Config(str(Path(__file__).resolve().parents[3] / "backend/alembic.ini"))
    with auth_database.session() as db:
        db.add(AppUser(login="operator", password_hash=PasswordHasher.dummy_hash()))
        db.commit()
    with auth_database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "a160_delivery_tracking")
        assert connection.scalar(text("SELECT is_active FROM app_users")) is False
        command.upgrade(config, "head")
