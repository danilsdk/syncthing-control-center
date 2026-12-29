"""Local offers must not turn a file consent into unscoped access."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.agents import local_control as control


def test_lan_origin_requires_immediate_confirmation_and_no_revocation():
    now = datetime.now(UTC)
    agent = SimpleNamespace(confirmed_at=now, created_at=now, expires_at=now, revoked_at=None)
    assert control.enrolled(agent)
    agent.expires_at += timedelta(minutes=5)
    assert not control.enrolled(agent)
    agent.expires_at = now
    agent.revoked_at = now
    assert not control.enrolled(agent)


def test_second_folder_does_not_inherit_grant_or_lose_pause_on_revoke():
    agent = SimpleNamespace(
        folders=[
            dict(folder_id="first", allow_pause=True, allow_files=False),
            dict(folder_id="other", allow_pause=False, allow_files=False),
        ],
        observation=None,
    )
    control.permission(agent, "first", True)
    control.permission(agent, "first", True)
    first, other = agent.folders
    assert first["allow_pause"] and first["allow_files"]
    assert not other["allow_files"] and not other["allow_pause"]
    agent.observation = {"folders": [dict(folder_id="first", can_verify_files=True)]}
    control.permission(agent, "first", False)
    first, other = agent.folders
    assert first["allow_pause"] and not first["allow_files"]
    assert not agent.observation["folders"][0]["can_verify_files"]


@pytest.mark.parametrize(
    ("op", "fields"),
    [
        ("inventory", {"folders": ["unknown"]}),
        ("inventory", {"folders": ["known"], "path": "/tmp/another"}),
        (
            "inventory_report",
            {"folder_uuid": str(uuid4()), "request_id": str(uuid4()), "status": "initial"},
        ),
        ("upload", {}),
        ("download", {}),
    ],
)
def test_invalid_requests_never_reach_file_services(op, fields):
    with pytest.raises(ValueError):
        control.metadata(None, None, "test", op, fields, {"known": str(uuid4())})


@pytest.mark.parametrize(
    "changed", ["agent", "target", "source", "copy", "revoked", "disabled", "none"]
)
def test_mapping_requires_both_original_registrations_and_folder_uuid(changed):
    now = datetime.now(UTC)
    records = {}
    agents = []
    binding = {"folder": "shared"}
    for key in ("source", "target"):
        node = SimpleNamespace(
            id=uuid4(),
            syncthing_device_id=key,
            enabled=True,
            connection_ref="local" if key == "source" else None,
        )
        agent = SimpleNamespace(
            id=uuid4(),
            node_id=node.id,
            device_id=key,
            created_at=now,
            confirmed_at=now,
            expires_at=now,
            revoked_at=None,
        )
        agents.append(agent)
        records[node.id] = node
        records[agent.id] = agent
        binding[key] = {"node_id": str(node.id), "device_id": key}
    folder = SimpleNamespace(id=uuid4())
    local, peer = agents
    binding.update(copy=str(folder.id), agent=str(peer.id))
    db = SimpleNamespace(get=lambda _, key, **kw: records.get(key), scalar=lambda query: folder)
    if changed in ("source", "target"):
        binding[changed]["device_id"] = "stranger"
    elif changed == "copy":
        binding["copy"] = str(uuid4())
    elif changed == "agent":
        binding["agent"] = str(uuid4())
    elif changed == "revoked":
        peer.revoked_at = now
    elif changed == "disabled":
        records[peer.node_id].enabled = False
    assert bool(control.resolve(db, local.id, binding)) == (changed == "none")
