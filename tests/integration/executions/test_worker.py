"""Recovery and ownership checks against real PostgreSQL locks/constraints."""

from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.config import Settings
from app.contracts.dto import RulePatch
from app.contracts.interfaces import AdapterError
from app.contracts.locks import AdvisoryLocks, LockBusy, LockLost
from app.db import Database
from app.models import (
    CommandExecution,
    DeviceAgent,
    DeviceAgentCommand,
    Folder,
    ManagedNode,
    SyncRule,
)
from app.reconciliation.service import ReconciliationService
from app.scheduling.rules import update_rule
from app.syncthing_adapter import WriteAborted
from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session, sessionmaker

NOW = datetime(2026, 10, 29, 10, tzinfo=UTC)
SESSION = "a" * 64


class Adapter:
    def __init__(self, *, paused=True):
        self.paused = paused
        self.writes = []
        self.on_read = lambda: None
        self.on_write = lambda: None
        self.on_prepare_write = lambda: None
        self.on_confirm = lambda: None

    def read_system(self):
        return SimpleNamespace(source_session_id=SESSION)

    def read_folder(self, _folder_id):
        if self.writes:
            self.on_confirm()
        else:
            self.on_read()
        return SimpleNamespace(paused=self.paused)

    def set_paused(self, folder_id, paused):
        self.on_write()
        self.writes.append((folder_id, paused))
        self.paused = paused

    def set_paused_guarded(self, folder_id, paused, *, can_write):
        self.on_prepare_write()
        if not can_write():
            raise WriteAborted()
        self.set_paused(folder_id, paused)

    def restart_required(self):
        return False


@pytest.fixture
def worker(postgres_engine, graph):
    database = Database(Settings())
    database.engine = postgres_engine
    database._sessions = sessionmaker(bind=postgres_engine, expire_on_commit=False)
    locks = AdvisoryLocks(postgres_engine)
    adapter = Adapter()
    service = ReconciliationService(
        database,
        SimpleNamespace(for_node=lambda _node: adapter),
        SimpleNamespace(now_utc=lambda: NOW),
        locks,
    )
    return service, adapter, locks


def add_intent(engine, graph, *, sent=False):
    admin_id, node_id, folder_id = graph
    identifier = uuid4()
    with engine.begin() as connection:
        connection.execute(
            insert(CommandExecution).values(
                id=identifier,
                node_id=node_id,
                folder_id=folder_id,
                source="manual",
                requested_by=admin_id,
                idempotency_key=uuid4(),
                desired_paused=False,
                status="pending",
                created_at=NOW - timedelta(seconds=2),
                sent_at=NOW - timedelta(seconds=1) if sent else None,
                source_session_id=SESSION if sent else None,
            )
        )
    return identifier


def add_rule(engine, graph):
    identifier = uuid4()
    with engine.begin() as connection:
        connection.execute(
            insert(SyncRule).values(
                id=identifier,
                folder_id=graph[2],
                days_mask=127,
                start_time=time(9),
                end_time=time(17),
                timezone="UTC",
                enabled=True,
                version=1,
            )
        )
    return identifier


def request_override(client, folder_id, rule_id, end):
    accepted = client.post(
        "/api/executions/manual",
        json={
            "folder_id": str(folder_id),
            "rule_id": str(rule_id),
            "expected_version": 1,
            "idempotency_key": str(uuid4()),
            "mode": "override",
            "desired_paused": True,
            "expires_at": end.isoformat().replace("+00:00", "Z"),
        },
    )
    assert accepted.status_code == 202, accepted.text
    return accepted.json()["id"]


def test_override_queued_after_rule_scan_does_not_create_second_pending(
    worker, client, graph, postgres_engine, monkeypatch
):
    service, adapter, _locks = worker
    adapter.paused = False
    rule_id = add_rule(postgres_engine, graph)
    original_scan = service._active_rule_ids
    ids = []

    def scan_with_queued_override():
        candidates = original_scan()
        assert candidates == [(graph[2], rule_id)]
        ids.append(request_override(client, graph[2], rule_id, NOW + timedelta(seconds=1)))
        return candidates

    monkeypatch.setattr(service, "_active_rule_ids", scan_with_queued_override)
    assert service.run_once() == 0
    assert adapter.writes == []
    assert client.get("/api/executions").json()["total"] == 1
    assert client.get(f"/api/executions/{ids[0]}").json()["status"] == "pending"

    monkeypatch.setattr(service, "_active_rule_ids", original_scan)
    assert service.run_once() == 1
    assert adapter.writes == [("shared", True)]
    assert client.get(f"/api/executions/{ids[0]}").json()["status"] == "applied"


@pytest.mark.parametrize(
    "expire",
    [
        "after",
        "during_observation",
        "before_send",
        "during_lease_check",
        "during_adapter_preflight",
    ],
)
def test_worker_applies_override_then_resumes_schedule(
    worker, client, graph, postgres_engine, expire
):
    service, adapter, _locks = worker
    rule_id = add_rule(postgres_engine, graph)
    end = NOW + timedelta(seconds=1)
    execution_id = request_override(client, graph[2], rule_id, end)
    adapter.paused = False
    instant = [NOW]
    service.clock = SimpleNamespace(now_utc=lambda: instant[0])

    def advance_clock():
        instant[0] = end

    if expire == "during_observation":
        adapter.on_confirm = advance_clock
    if expire == "before_send":
        adapter.on_read = advance_clock
    if expire == "during_adapter_preflight":
        adapter.on_prepare_write = advance_clock
    if expire == "during_lease_check":
        calls = 0

        def check_lease():
            nonlocal calls
            calls += 1
            if calls == 2:
                advance_clock()

        service.ensure_active = check_lease
    service.run_once()
    execution = client.get(f"/api/executions/{execution_id}").json()
    if expire in {"before_send", "during_lease_check", "during_adapter_preflight"}:
        assert adapter.writes == []
        assert execution["status"] == "cancelled" and execution["sent_at"] is None
        assert execution["error_code"] == "override_expired"
    else:
        if expire == "after":
            assert adapter.writes == [("shared", True)]
            assert execution["status"] == "applied"
            instant[0] = end
            service.run_once()
        else:
            assert execution["status"] == "unknown"
            assert execution["error_code"] == "override_expired"
            assert datetime.fromisoformat(execution["verified_at"]) == end
        assert adapter.writes == [("shared", True), ("shared", False)]


def test_lost_write_response_uses_separate_observation_without_replaying(worker, client, graph):
    service, adapter, _locks = worker
    adapter.paused = False
    accepted = client.post(
        "/api/executions/manual",
        json={
            "folder_id": str(graph[2]),
            "idempotency_key": str(uuid4()),
            "mode": "set",
            "desired_paused": True,
        },
    )
    assert accepted.status_code == 202, accepted.text
    write = adapter.set_paused

    def lose_response(folder_id, desired):
        write(folder_id, desired)
        raise AdapterError("timeout", operation="write", write_outcome="unknown")

    adapter.set_paused = lose_response
    assert service.run_once() == 1
    assert service.run_once() == 0
    execution = client.get(f"/api/executions/{accepted.json()['id']}").json()
    assert execution["status"] == "applied" and execution["verified_at"] is not None
    assert adapter.writes == [("shared", True)]


@pytest.mark.parametrize("paused", [False, True])
def test_sent_manual_recovers_without_replaying_or_overwriting_history(
    worker, graph, postgres_engine, paused
):
    service, adapter, _locks = worker
    identifier = add_intent(postgres_engine, graph, sent=True)
    adapter.paused = paused
    # Recovery must precede adapter resolution, regardless of observed state.
    service.adapters = SimpleNamespace(
        for_node=lambda _node: pytest.fail("Recovery must not contact the source")
    )

    assert service.run_once() == 1
    assert service.run_once() == 0
    assert adapter.writes == []
    with service.database.session() as session:
        row = session.get(CommandExecution, identifier)
        assert row.status == "unknown"
        assert row.error_code == "worker_interrupted"
        assert row.sent_at == NOW - timedelta(seconds=1)
        assert row.source_session_id == SESSION
        assert row.verified_at is None
        assert row.completed_at == NOW


@pytest.mark.parametrize("source", ["manual", "rule"])
def test_lost_singleton_during_read_prevents_external_write(worker, graph, postgres_engine, source):
    service, adapter, locks = worker
    if source == "manual":
        add_intent(postgres_engine, graph)
    else:
        add_rule(postgres_engine, graph)
    with pytest.raises(LockLost), locks.worker() as singleton:
        service.ensure_active = singleton.ensure_held

        def terminate_singleton():
            with postgres_engine.begin() as killer:
                assert (
                    killer.scalar(
                        text("SELECT pg_terminate_backend(:pid)"), {"pid": singleton.backend_pid}
                    )
                    is True
                )

        adapter.on_read = terminate_singleton
        service.run_once()

    assert adapter.writes == []
    # sent_at is conservative intent, never proof that an HTTP write occurred.
    with service.database.session() as session:
        row = session.scalar(select(CommandExecution))
        assert row.status == "pending"
        assert row.verified_at is None


@pytest.mark.parametrize("source", ["manual", "rule"])
def test_singleton_lost_during_write_leaves_recovery_for_the_next_worker(
    worker, graph, postgres_engine, source
):
    service, adapter, locks = worker
    if source == "manual":
        add_intent(postgres_engine, graph)
    else:
        add_rule(postgres_engine, graph)
    with pytest.raises(LockLost), locks.worker() as singleton:
        service.ensure_active = singleton.ensure_held

        def terminate_singleton():
            with postgres_engine.begin() as killer:
                killer.execute(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": singleton.backend_pid}
                )

        adapter.on_write = terminate_singleton
        service.run_once()

    assert adapter.writes == [("shared", False)]
    with service.database.session() as session:
        row = session.scalar(select(CommandExecution))
        assert row.status == "pending"
        assert row.verified_at is None
    with locks.worker() as successor:
        service.ensure_active = successor.ensure_held
        assert service.run_once() == 1
    assert adapter.writes == [("shared", False)]
    with service.database.session() as session:
        row = session.scalar(select(CommandExecution))
        assert row.status == "unknown"
        assert row.error_code == "worker_interrupted"
        assert row.sent_at == NOW


@pytest.mark.parametrize("source", ["manual", "rule"])
def test_folder_lock_serializes_write_and_allows_update_during_confirmation(
    worker, graph, postgres_engine, source
):
    service, adapter, locks = worker
    if source == "manual":
        add_intent(postgres_engine, graph)
        rule_id = None
    else:
        rule_id = add_rule(postgres_engine, graph)
    folder_id = graph[2]
    checks = []

    def check_write_is_serialized():
        with pytest.raises(LockBusy), locks.folder(folder_id, timeout_seconds=0):
            pytest.fail("A rule writer acquired the folder before the external write")
        checks.append("locked_at_write")

    def update_after_write():
        if rule_id is None:
            with locks.folder(folder_id, timeout_seconds=0):
                checks.append("released_for_observation")
        else:
            update_rule(rule_id, RulePatch(expected_version=1, enabled=False), locks)
            checks.append("disabled_during_observation")

    adapter.on_write = check_write_is_serialized
    adapter.on_confirm = update_after_write
    assert service.run_once() == 1
    assert adapter.writes == [("shared", False)]
    assert len(checks) == 2
    with service.database.session() as session:
        row = session.scalar(select(CommandExecution))
        assert row.sent_at == NOW
        if source == "manual":
            assert row.status == "applied"
        else:
            assert row.status == "unknown"
            assert row.error_code == "rule_changed_after_send"
            assert row.verified_at is None


def test_lost_folder_lease_after_sent_commit_prevents_external_write(
    worker, graph, postgres_engine
):
    service, adapter, locks = worker
    add_intent(postgres_engine, graph)

    class LostAtWriteLocks:
        @contextmanager
        def folder(self, folder_id):
            with locks.folder(folder_id) as lease:
                original = lease.ensure_held
                calls = 0

                def kill_before_send_check():
                    nonlocal calls
                    calls += 1
                    # First check opens lease.session; the next is at send.
                    if calls == 2:
                        with postgres_engine.begin() as killer:
                            killer.execute(
                                text("SELECT pg_terminate_backend(:pid)"),
                                {"pid": lease.backend_pid},
                            )
                    original()

                lease.ensure_held = kill_before_send_check
                yield lease

    service.folder_locks = LostAtWriteLocks()
    with pytest.raises(LockLost):
        service.run_once()
    assert adapter.writes == []
    with service.database.session() as session:
        row = session.scalar(select(CommandExecution))
        assert row.status == "pending"
        assert row.sent_at == NOW
        assert row.verified_at is None


@pytest.mark.parametrize("route", ["both", "agent", "observer", "old_client", "stale", "revoked"])
def test_worker_uses_one_authorized_route(worker, graph, postgres_engine, route):
    service, adapter, _locks = worker
    add_rule(postgres_engine, graph)
    seen = NOW - timedelta(seconds=45 if route == "stale" else 0)
    with Session(postgres_engine) as db, db.begin():
        node = db.get(ManagedNode, graph[1])
        node.syncthing_device_id = "-".join(["ABCDEFG"] * 8)
        node.api_status = "ok"
        node.last_checked_at = node.last_seen_at = seen
        if route != "both":
            node.connection_ref = None
        folder = db.get(Folder, graph[2])
        folder.actual_paused = True
        folder.config_observed_at = seen
        db.add(
            DeviceAgent(
                id=uuid4(),
                node_id=node.id,
                device_id=node.syncthing_device_id,
                display_name="Test agent",
                folders=[{"folder_id": "shared", "allow_pause": route != "observer"}],
                invitation_digest="c" * 64,
                credential_digest="b" * 64,
                created_at=seen - timedelta(seconds=5),
                confirmed_at=seen - timedelta(seconds=2),
                expires_at=seen + timedelta(seconds=30),
                revoked_at=NOW if route == "revoked" else None,
                last_observed_at=seen,
                last_contact_at=seen,
                observation={
                    "source_session_id": None if route == "old_client" else SESSION,
                    "folders": [{"folder_id": "shared", "paused": True, "can_pause": True}],
                },
            )
        )
    service.run_once()
    assert adapter.writes == ([("shared", False)] if route == "both" else [])
    with Session(postgres_engine) as db:
        offers = db.scalars(select(DeviceAgentCommand)).all()
        assert len(offers) == int(route == "agent")
        if offers:
            execution = db.get(CommandExecution, offers[0].command_id)
            assert execution.sent_at == offers[0].created_at
            assert execution.source_session_id == SESSION
            assert execution.status == "pending"
