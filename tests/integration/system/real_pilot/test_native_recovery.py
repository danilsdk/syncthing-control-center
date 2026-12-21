"""Use the owned native Syncthing bench to measure A14 recovery on one host."""

import os
import secrets
import time
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import ConnectionSettings, Settings
from app.contracts.interfaces import SystemClock
from app.contracts.locks import AdvisoryLocks
from app.contracts.worker import WorkerContext
from app.main import create_app
from app.registry.admin import create_administrator
from app.registry.resolver import NodeResolver
from app.syncthing_adapter import HttpAdapterFactory, HttpSyncthingAdapter
from fastapi.testclient import TestClient

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[4]
ORIGIN = "http://localhost:8000"


@pytest.fixture
def pilot_bench(monkeypatch):
    control = os.environ.get("SCC_A14_BENCH_CONTROL")
    if not control:
        pytest.skip("Explicitly select the owned bench with --live")
    directory = Path(control)
    assert directory.name == os.environ.get("SCC_A14_PRIVATE_CLUSTER")
    monkeypatch.syspath_prepend(str(ROOT / "deploy/syncthing"))
    import bench as native

    def request(action):
        acknowledged = directory / f"{action}.done"
        assert not acknowledged.exists()
        (directory / f"{action}.request").touch(exist_ok=False)
        deadline = time.monotonic() + 250
        while time.monotonic() < deadline:
            if acknowledged.is_file():
                return
            time.sleep(0.1)
        pytest.fail(f"The pilot runner did not complete {action}")

    nodes = native.read_state()["nodes"]
    assert len(nodes) == 2 and all(native.owned(node) for node in nodes)
    return native, request


def millis(start, stop):
    if isinstance(start, str):
        start = datetime.fromisoformat(start)
    if isinstance(stop, str):
        stop = datetime.fromisoformat(stop)
    elapsed = (stop - start).total_seconds()
    assert elapsed >= 0
    return round(elapsed * 1_000)


def test_native_loss_and_worker_restart(pilot_bench, private_database, worker_runtime, monkeypatch):
    bench, change_bench = pilot_bench
    database = private_database
    clock = SystemClock()
    nodes = bench.read_state()["nodes"]
    shared = bench.FOLDERS[0]
    settings = Settings(
        _env_file=None,
        session_secret=secrets.token_urlsafe(32),
        db_pool_size=5,
        observation_interval_seconds=1,
        connections={
            f"demo-{index}": ConnectionSettings(
                display_name=f"Demo {index}",
                base_url=f"http://127.0.0.1:{node['api_port']}",
                api_key=bench.BenchClient(node).key,
                expected_device_id=node["device_id"],
                allow_commands=True,
            )
            for index, node in enumerate(nodes)
        },
    )
    password = secrets.token_urlsafe(32)
    create_administrator(database, "admin", password)
    app = create_app(settings, database, clock=clock)
    locks = AdvisoryLocks(database.engine)

    def cycle():
        runtime = worker_runtime.ApplicationRuntime(once=True)
        factory = HttpAdapterFactory(
            NodeResolver(settings, database), clock=clock, transport_factory=runtime.transport
        )
        try:
            with locks.worker() as singleton:
                runtime.run(WorkerContext(settings, database, clock, factory, locks, singleton))
        finally:
            factory.close()

    with TestClient(app) as client:
        auth = client.post(
            "/api/auth/login",
            json={"login": "admin", "password": password},
            headers={"Origin": ORIGIN},
        )
        assert auth.status_code == 200
        headers = {"Origin": ORIGIN, "X-CSRF-Token": auth.json()["csrf_token"]}

        def request(method, path, *, status=200, **options):
            response = client.request(method, f"/api/{path}", headers=headers, **options)
            assert response.status_code == status, (method, status, response.status_code)
            return response.json()

        def register(index):
            started = clock.now_utc()
            node = request(
                "POST",
                "nodes",
                status=201,
                json={"connection_ref": f"demo-{index}", "display_name": f"Demo {index}"},
            )
            assert node["api_status"] == "ok"
            print(f"node={index} registration_ms={millis(started, clock.now_utc())}")
            folders = request("GET", f"nodes/{node['id']}/folders")["items"]
            folder_id = next(
                item["id"] for item in folders if item["syncthing_folder_id"] == shared
            )
            return node["id"], folder_id

        def enqueue(target, paused):
            pending = request(
                "POST",
                "executions/manual",
                status=202,
                json={
                    "folder_id": target,
                    "desired_paused": paused,
                    "mode": "set",
                    "idempotency_key": str(uuid4()),
                },
            )
            assert pending["status"] == "pending" and pending["verified_at"] is None
            return pending["id"]

        def record(attempt):
            return request("GET", f"executions/{attempt}")

        def wait_for_status(node, expected):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                cycle()
                state = request("GET", f"nodes/{node}")
                if state["api_status"] == expected:
                    return state
                time.sleep(0.1)
            pytest.fail(f"Node observation did not reach {expected}")

        def applied(attempt, phase):
            result = record(attempt)
            assert result["status"] == "applied", result["error_code"]
            assert result["observed_paused"] == result["desired_paused"]
            send_ms = millis(result["created_at"], result["sent_at"])
            verify_ms = millis(result["created_at"], result["verified_at"])
            print(
                f"phase={phase} accepted_to_send_ms={send_ms} accepted_to_verified_ms={verify_ms}"
            )

        primary_node, primary = register(0)
        cycle()
        path = f"topology/nodes/{primary_node}/folders/{primary}"
        initial_peers = request("GET", path)["participants"]
        peer = next(item for item in initial_peers if item["device_id"] == nodes[1]["device_id"])
        assert peer["relationship"] == "incomplete" and peer["node_id"] is None
        secondary_node, secondary = register(1)
        cycle()
        peers = request("GET", path)["participants"]
        peer = next(item for item in peers if item["node_id"] == secondary_node)
        assert peer["relationship"] == "confirmed" and peer["folder_id"] == secondary

        def configuration():
            return [
                sorted(
                    (item.syncthing_folder_id, item.label, item.paused, item.mode, item.device_ids)
                    for item in app.state.adapters.for_node(UUID(node)).list_folders()
                )
                for node in (primary_node, secondary_node)
            ]

        original = configuration()
        first = enqueue(primary, True)
        cycle()
        applied(first, "healthy")
        observed = configuration()
        assert observed[1] == original[1]
        assert next(row for row in observed[0] if row[0] == shared)[2] is True

        resume = enqueue(primary, False)
        cycle()
        assert record(resume)["status"] == "applied"
        primary_adapter = app.state.adapters.for_node(UUID(primary_node))
        source_before = primary_adapter.read_system().source_session_id
        old = enqueue(primary, True)
        fault_at = clock.now_utc()
        change_bench("stop-primary")
        assert not bench.owned(nodes[0]) and bench.owned(nodes[1])
        healthy = enqueue(secondary, True)
        outage = wait_for_status(primary_node, "unreachable")
        lost = record(old)
        assert lost["status"] == "unknown"
        assert lost["sent_at"] is None and lost["verified_at"] is None
        print(f"phase=link_loss detected_ms={millis(fault_at, outage['last_checked_at'])}")
        applied(healthy, "healthy_peer_during_loss")

        change_bench("restart")
        wait_for_status(primary_node, "ok")
        assert primary_adapter.read_system().source_session_id != source_before
        assert record(old) == lost
        assert configuration() == original

        # Interrupt after a real write but before confirmation. Restart the
        # shared runtime with a new advisory lease against the same history.
        pending = enqueue(primary, True)
        writes = []
        stopped_at = None
        write = HttpSyncthingAdapter.set_paused

        def interrupt_after_write(adapter, folder, paused):
            nonlocal stopped_at
            writes.append(adapter._connection.node_id)
            write(adapter, folder, paused)
            if stopped_at is None:
                stopped_at = clock.now_utc()
                raise worker_runtime.WorkerStopping

        monkeypatch.setattr(HttpSyncthingAdapter, "set_paused", interrupt_after_write)
        cycle()
        interrupted = record(pending)
        assert interrupted["status"] == "pending" and interrupted["sent_at"] is not None
        assert interrupted["verified_at"] is None and stopped_at is not None
        healthy = enqueue(secondary, True)
        cycle()
        recovered = record(pending)
        assert recovered["status"] == "unknown" and recovered["error_code"] == "worker_interrupted"
        assert recovered["sent_at"] == interrupted["sent_at"] and recovered["verified_at"] is None
        assert writes == [UUID(primary_node), UUID(secondary_node)]
        print(f"phase=worker_restart detected_ms={millis(stopped_at, recovered['completed_at'])}")
        applied(healthy, "healthy_peer_after_worker_restart")
        restored = [enqueue(primary, False), enqueue(secondary, False)]
        cycle()
        assert all(record(attempt)["status"] == "applied" for attempt in restored)
        assert configuration() == original
        print("Restoration verified on both Syncthing instances and the control folders.")
