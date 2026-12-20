"""Verify B14 acceptance and idempotency against the disposable PostgreSQL cluster."""

from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from app.models import CommandExecution, SyncRule
from sqlalchemy import func, insert, select

from .conftest import NOW

ROUTE = "/api/executions/manual"


def command(folder_id, **fields):
    return {
        "folder_id": str(folder_id),
        "idempotency_key": str(uuid4()),
        "mode": "set",
        "desired_paused": True,
        **fields,
    }


def add_rule(engine, folder_id):
    rule_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            insert(SyncRule).values(
                id=rule_id,
                folder_id=folder_id,
                timezone="UTC",
                days_mask=127,
                start_time=time(9),
                end_time=time(17),
                enabled=True,
                version=1,
            )
        )
    return rule_id


def test_override_replays_after_expiry(client, graph, postgres_engine):
    rule_id = add_rule(postgres_engine, graph[2])
    expiry = NOW + timedelta(seconds=30)
    body = command(
        graph[2],
        mode="override",
        rule_id=str(rule_id),
        expected_version=1,
        desired_paused=True,
        expires_at=expiry.isoformat().replace("+00:00", "Z"),
    )
    stale = client.post(ROUTE, json=body | {"expires_at": NOW.isoformat().replace("+00:00", "Z")})
    assert stale.status_code == 422 and stale.json()["error"]["code"] == "invalid_expiry"
    accepted = client.post(ROUTE, json=body)
    assert accepted.status_code == 202, accepted.text
    execution = accepted.json()
    assert execution["manual_mode"] == "override"
    rule = client.get(f"/api/rules/{rule_id}").json()
    assert rule["version"] == 2 and rule["enabled"]
    assert rule["pause_override"]["execution_id"] == execution["id"]
    assert client.get("/api/rules").json()["items"][0]["pause_override"] == rule["pause_override"]

    client.app.state.clock = SimpleNamespace(now_utc=lambda: expiry)
    assert "pause_override" not in client.get(f"/api/rules/{rule_id}").json()
    retry = client.post(ROUTE, json=body)
    assert retry.status_code == 200 and retry.json() == execution
    conflict = client.post(ROUTE, json=body | {"desired_paused": False})
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_disable_is_atomic_with_queued_command(client, graph, postgres_engine):
    rule_id = add_rule(postgres_engine, graph[2])
    body = command(graph[2], mode="disable_rule", rule_id=str(rule_id), expected_version=1)
    wrong_version = client.post(ROUTE, json=body | {"expected_version": 2})
    assert wrong_version.status_code == 409 and wrong_version.json()["error"]["code"] == (
        "version_conflict"
    )
    assert client.get(f"/api/rules/{rule_id}").json()["enabled"]
    assert client.get("/api/executions").json()["total"] == 0
    accepted = client.post(ROUTE, json=body)
    assert accepted.status_code == 202, accepted.text
    rule = client.get(f"/api/rules/{rule_id}").json()
    assert rule["version"] == 2 and not rule["enabled"]
    mistaken_resume = client.post(
        "/api/executions/resume",
        json={key: body[key] for key in ("folder_id", "idempotency_key")},
    )
    assert mistaken_resume.status_code == 409
    assert mistaken_resume.json()["error"]["code"] == "idempotency_conflict"


def test_manual_requests_serialize_and_block_readonly_nodes(client, graph, postgres_engine):
    settings = client.app.state.settings
    settings.connections["demo-node"].allow_commands = False
    forbidden = client.post(ROUTE, json=command(graph[2]))
    assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "commands_disabled"
    settings.connections["demo-node"].allow_commands = True
    ready = Barrier(2, timeout=4)

    def send():
        body = command(graph[2])
        ready.wait()
        return client.post(ROUTE, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(send), pool.submit(send)]
        assert sorted(item.result(timeout=12).status_code for item in results) == [202, 409]
    with postgres_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(CommandExecution)) == 1
