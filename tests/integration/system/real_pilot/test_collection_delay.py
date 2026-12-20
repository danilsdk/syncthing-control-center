"""Measure the shared worker's collection delay with simulated node reads."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from app.collection import CollectionService
from app.config import Settings
from app.contracts.worker import WorkerContext
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[4]
RUNTIME = ROOT / "deploy/compose/image/runtime.py"
FAST_READ_MS = 50
SLOW_READ_MS = 1_000
NODE_IDS = tuple(UUID(int=index) for index in range(1, 11))


@pytest.mark.parametrize("slow_nodes", [(), (2, 8)], ids=["baseline", "two-slow"])
def test_due_reconciliation_waits_for_the_sequential_collection_pass(monkeypatch, slow_nodes):
    spec = importlib.util.spec_from_file_location("a14_runtime", RUNTIME)
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)

    elapsed_ms = 0
    reads = []
    reconciliation_starts = []
    origin = datetime(2026, 12, 20, 12, tzinfo=UTC)
    slow_ids = {NODE_IDS[number - 1] for number in slow_nodes}

    def read_node(_collector, node_id):
        nonlocal elapsed_ms
        reads.append(node_id)
        elapsed_ms += SLOW_READ_MS if node_id in slow_ids else FAST_READ_MS

    def start_reconciliation(context):
        context.ensure_active()
        reconciliation_starts.append(elapsed_ms)

    monkeypatch.setattr(CollectionService, "collect_node", read_node)
    monkeypatch.setattr(runtime, "run_once", start_reconciliation)
    engine = create_engine("sqlite://")
    try:
        # Only the columns read by the collection's due-node SELECT are needed.
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE managed_nodes (id CHAR(32), enabled BOOLEAN)"))
            connection.execute(
                text(
                    "CREATE TABLE status_snapshots (node_id CHAR(32), scope TEXT, observed_at TEXT)"
                )
            )
            connection.execute(
                text("INSERT INTO managed_nodes (id, enabled) VALUES (:id, true)"),
                [{"id": node_id.hex} for node_id in NODE_IDS],
            )
        context = WorkerContext(
            settings=Settings(_env_file=None),
            database=SimpleNamespace(engine=engine, session=lambda: Session(engine)),
            clock=SimpleNamespace(now_utc=lambda: origin + timedelta(milliseconds=elapsed_ms)),
            adapters=None,
            folder_locks=None,
            _singleton=SimpleNamespace(ensure_held=lambda: None),
        )
        runtime.ApplicationRuntime(once=True, monotonic=lambda: elapsed_ms / 1000).run(context)
    finally:
        engine.dispose()

    expected_ms = len(slow_ids) * SLOW_READ_MS + (len(NODE_IDS) - len(slow_ids)) * FAST_READ_MS
    assert tuple(reads) == NODE_IDS
    assert elapsed_ms == expected_ms
    assert reconciliation_starts == [expected_ms]
    print(
        f"nodes={len(reads)} slow={len(slow_ids)} collection_ms={elapsed_ms} "
        f"ready_to_reconciliation_ms={reconciliation_starts[0]}"
    )
