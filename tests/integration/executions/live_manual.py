"""Explicit B14 pilot on the two owned, loopback-only A1 Syncthing instances."""

import os
import secrets
import time
import warnings
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import ConnectionSettings, Settings
from app.contracts.interfaces import SystemClock
from app.contracts.locks import AdvisoryLocks
from app.db import Database
from app.main import create_app
from app.models import AppUser
from app.reconciliation.service import ReconciliationService
from app.registry.security import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[3]
ORIGIN = "http://localhost:8000"


@pytest.fixture
def bench_nodes(monkeypatch):
    if os.environ.get("SCC_TEST_LIVE_MANUAL") != "1":
        pytest.skip("Run the private PostgreSQL runner with --live-manual")
    monkeypatch.syspath_prepend(str(ROOT / "deploy/syncthing"))
    import bench

    with bench.operation_lock():
        assert not any(bench.owned(node) for node in bench.read_state()["nodes"])
        # A1 transfers process ownership to its runtime state before releasing the Popen handles.
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message=r"subprocess \d+ is still running",
                category=ResourceWarning,
                module="subprocess",
            )
            state = bench.start()
        try:
            yield bench, state["nodes"]
        finally:
            assert bench.stop()["running"] == []


def test_real_manual_pause_resume_and_expired_override(postgres_engine, graph, bench_nodes):
    bench, nodes = bench_nodes
    settings = Settings(
        session_secret=secrets.token_urlsafe(32),
        connections={
            f"bench-{index}": ConnectionSettings(
                display_name=f"Demo {index}",
                base_url=f"http://127.0.0.1:{node['api_port']}",
                api_key=bench.BenchClient(node).key,
                expected_device_id=node["device_id"],
                allow_commands=index == 0,
            )
            for index, node in enumerate(nodes)
        },
    )
    database = Database(settings)
    database.engine = postgres_engine
    database._sessions = sessionmaker(bind=postgres_engine, expire_on_commit=False)
    clock = SystemClock()
    app = create_app(settings, database, clock=clock)
    password = secrets.token_urlsafe(32)
    with postgres_engine.begin() as connection:
        connection.execute(
            update(AppUser)
            .where(AppUser.id == graph[0])
            .values(password_hash=PasswordHasher().hash(password))
        )

    with TestClient(app) as client:
        assert client.post("/api/executions/manual", json={}).status_code == 401
        auth = client.post(
            "/api/auth/login",
            json={"login": "admin", "password": password},
            headers={"Origin": ORIGIN},
        )
        assert auth.status_code == 200
        headers = {"Origin": ORIGIN, "X-CSRF-Token": auth.json()["csrf_token"]}
        folder_ids, adapters = [], []
        shared = bench.FOLDERS[0]
        for index in range(len(nodes)):
            registered = client.post(
                "/api/nodes",
                json={"connection_ref": f"bench-{index}", "display_name": f"Demo {index}"},
                headers=headers,
            )
            assert registered.status_code == 201
            node_id = registered.json()["id"]
            listed = client.get(f"/api/nodes/{node_id}/folders")
            assert listed.status_code == 200
            folder_ids.append(
                next(
                    row["id"]
                    for row in listed.json()["items"]
                    if row["syncthing_folder_id"] == shared
                )
            )
            adapters.append(app.state.adapters.for_node(UUID(node_id)))
        assert (
            client.post(
                "/api/executions/manual",
                headers={"Origin": ORIGIN},
                json={
                    "folder_id": folder_ids[0],
                    "idempotency_key": str(uuid4()),
                    "mode": "set",
                    "desired_paused": True,
                },
            ).status_code
            == 403
        )
        initial = [adapter.read_folder(shared).paused for adapter in adapters]
        assert initial == [False, False]

        def enqueue(target, paused, **fields):
            return client.post(
                "/api/executions/manual",
                headers=headers,
                json={
                    "folder_id": target,
                    "idempotency_key": str(uuid4()),
                    "desired_paused": paused,
                    "mode": "set",
                    **fields,
                },
            )

        locks = AdvisoryLocks(postgres_engine)
        with locks.worker() as singleton:
            worker = ReconciliationService(
                database,
                app.state.adapters,
                clock,
                locks,
                singleton.ensure_held,
                settings=settings,
            )

            def execute(response, goal):
                assert response.status_code == 202
                assert response.json()["status"] == "pending"
                worker.run_once()
                record = client.get(f"/api/executions/{response.json()['id']}").json()
                assert record["status"] == "applied", record.get("error_code")
                assert record["verified_at"] is not None
                assert [adapter.read_folder(shared).paused for adapter in adapters] == [goal, False]

            assert enqueue(folder_ids[1], True).status_code == 403
            execute(enqueue(folder_ids[0], True), True)
            execute(enqueue(folder_ids[0], False), False)
            now = clock.now_utc()
            rule = client.post(
                "/api/rules",
                headers=headers,
                json={
                    "folder_id": folder_ids[0],
                    "enabled": True,
                    "timezone": "UTC",
                    "days_of_week": list(range(1, 8)),
                    "start_time": (now - timedelta(minutes=30)).strftime("%H:%M"),
                    "end_time": (now + timedelta(minutes=30)).strftime("%H:%M"),
                },
            )
            assert rule.status_code == 201
            expiry = clock.now_utc() + timedelta(seconds=8)
            execute(
                enqueue(
                    folder_ids[0],
                    True,
                    mode="override",
                    rule_id=rule.json()["id"],
                    expected_version=1,
                    expires_at=expiry.isoformat().replace("+00:00", "Z"),
                ),
                True,
            )
            time.sleep(max(0, (expiry - clock.now_utc()).total_seconds()))
            worker.run_once()
            assert [adapter.read_folder(shared).paused for adapter in adapters] == initial
