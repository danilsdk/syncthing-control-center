from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.agents.service import AgentService
from app.models import CommandExecution, Folder, SyncRule


@pytest.mark.parametrize(
    "change",
    [
        "current",
        "old_session",
        "expired",
        "replaced",
        "wrong_node",
        "old_agent",
        "late_receipt",
        "window_changed",
    ],
)
def test_schedule_requires_exact_binding_and_session(change):
    now = datetime(2026, 12, 21, 12, 0, 55, tzinfo=UTC)
    command = SimpleNamespace(
        command_id=uuid4(),
        created_at=now,
        folder_id="demo",
        paused=True,
        expires_at=now if change == "expired" else now + timedelta(seconds=20),
    )
    agent = SimpleNamespace(node_id=uuid4(), observation={"source_session_id": "a" * 64})
    execution = SimpleNamespace(
        status="pending",
        source="rule",
        desired_paused=True,
        folder_id=uuid4(),
        rule_id=uuid4(),
        node_id=uuid4() if change == "wrong_node" else agent.node_id,
        sent_at=now,
        rule_version=1,
        source_session_id="b" * 64 if change == "old_session" else "a" * 64,
    )
    execution.rule_snapshot = dict(
        rule_id=execution.rule_id,
        folder_id=execution.folder_id,
        version=1,
        enabled=True,
        timezone="UTC",
        days_of_week=[1],
        start_time="12:01",
        end_time="14:00",
    )
    if change == "window_changed":
        now += timedelta(seconds=5)
    folder = SimpleNamespace(id=execution.folder_id, present=True, syncthing_folder_id="demo")
    rule = SimpleNamespace(enabled=True, version=2 if change == "replaced" else 1)
    db = Mock()
    db.get.side_effect = lambda cls, key: {
        CommandExecution: execution,
        Folder: folder,
        SyncRule: rule,
    }[cls]
    db.scalar.return_value = None
    service = AgentService(db, Mock())
    receipt = SimpleNamespace(
        source_session_id={"old_agent": None, "late_receipt": "b" * 64}.get(change, "a" * 64)
    )
    assert service._valid_execution(agent, command, now, receipt) is (change == "current")
