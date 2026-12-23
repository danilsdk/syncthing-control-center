"""Measure a due schedule command through the shared worker and PostgreSQL."""

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from app.collection import CollectionService
from app.config import ConnectionSettings, Settings
from app.contracts.locks import AdvisoryLocks
from app.contracts.worker import WorkerContext
from app.models import CommandExecution, Folder, ManagedNode, SyncRule
from sqlalchemy import select

pytestmark = pytest.mark.postgres

ORIGIN = datetime(2026, 12, 20, 12, tzinfo=UTC)
FAST_READ_MS = 50
SLOW_READ_MS = 1_000
NODE_IDS = tuple(UUID(int=index) for index in range(1, 11))


class SimulatedClock:
    def __init__(self):
        self.ms = 0

    def now_utc(self):
        return ORIGIN + timedelta(milliseconds=self.ms)

    def monotonic(self):
        return self.ms / 1_000


class SimulatedAdapter:
    def __init__(self, clock):
        self.clock = clock
        self.writes = []
        self.paused = False

    def read_system(self):
        self.clock.ms += 10
        return SimpleNamespace(source_session_id="a" * 64)

    def read_folder(self, folder_id):
        assert folder_id == "pilot"
        self.clock.ms += 10
        return SimpleNamespace(paused=self.paused)

    def set_paused(self, folder_id, paused):
        self.writes.append((self.clock.ms, folder_id, paused))
        self.clock.ms += 20
        self.paused = paused

    def restart_required(self):
        self.clock.ms += 10
        return False


@pytest.mark.parametrize("slow_nodes", [(), (2, 8)], ids=["baseline", "two-slow"])
def test_due_command_after_sequential_collection(
    monkeypatch, slow_nodes, private_database, worker_runtime
):
    database = private_database
    clock = SimulatedClock()
    reads = []
    slow_ids = {NODE_IDS[number - 1] for number in slow_nodes}
    adapter = SimulatedAdapter(clock)
    target_node = NODE_IDS[0]
    target_folder = uuid4()
    settings = Settings(
        _env_file=None,
        connections={
            "sim-1": ConnectionSettings(
                display_name="Simulated target",
                base_url="http://127.0.0.1:1",
                api_key="fixture",
                allow_commands=True,
            ),
        },
    )
    with database.session() as session:
        session.add_all(
            ManagedNode(id=node_id, display_name=f"Sim {number}", connection_ref=f"sim-{number}")
            for number, node_id in enumerate(NODE_IDS, 1)
        )
        session.flush()
        session.add(
            Folder(
                id=target_folder, node_id=target_node, syncthing_folder_id="pilot", label="Pilot"
            )
        )
        session.flush()
        session.add(
            SyncRule(
                folder_id=target_folder,
                timezone="UTC",
                days_mask=127,
                start_time=time(13),
                end_time=time(14),
            )
        )
        session.commit()

    def read_node(_collector, node_id):
        reads.append(node_id)
        clock.ms += SLOW_READ_MS if node_id in slow_ids else FAST_READ_MS

    def for_node(node_id):
        assert node_id == target_node
        return adapter

    monkeypatch.setattr(CollectionService, "collect_node", read_node)
    locks = AdvisoryLocks(database.engine)
    with locks.worker() as singleton:
        context = WorkerContext(
            settings, database, clock, SimpleNamespace(for_node=for_node), locks, singleton
        )
        worker_runtime.ApplicationRuntime(once=True, monotonic=clock.monotonic).run(context)

    with database.session() as session:
        record = session.scalars(select(CommandExecution)).one()
    collection_ms = len(slow_ids) * SLOW_READ_MS + (len(NODE_IDS) - len(slow_ids)) * FAST_READ_MS
    send_ms = collection_ms + 20
    verified_ms = send_ms + 50
    assert tuple(reads) == NODE_IDS
    assert record.node_id == target_node and record.folder_id == target_folder
    assert record.source == "rule" and record.status == "applied"
    assert record.sent_at == ORIGIN + timedelta(milliseconds=send_ms)
    assert record.verified_at == ORIGIN + timedelta(milliseconds=verified_ms)
    assert adapter.writes == [(send_ms, "pilot", True)]
    assert clock.ms == verified_ms
    print(
        f"nodes={len(reads)} slow={len(slow_ids)} collection_ms={collection_ms} "
        f"cycle_ms={clock.ms} ready_to_send_ms={send_ms} ready_to_verified_ms={verified_ms}"
    )
