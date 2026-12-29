"""The two local panels must agree on one live registration and directory."""

import importlib.util
import sys
import threading
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as Record
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.agents import pause_consent as policy
from app.models import Folder, ManagedNode


@pytest.fixture
def pair(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[4]
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.syspath_prepend(str(root / "deploy/installer"))
    monkeypatch.setitem(sys.modules, "local_stack", Record(write_private=Path.write_bytes))
    spec = importlib.util.spec_from_file_location(
        "installer_consent", root / "deploy/installer/pause_consent.py"
    )
    local = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(local)
    now = datetime.now(UTC)
    agent = Record(
        id=uuid4(),
        node_id=uuid4(),
        device_id="device",
        created_at=now,
        confirmed_at=now,
        expires_at=now,
        revoked_at=None,
        folders=[
            dict(folder_id="one", allow_pause=False, allow_files=True),
            dict(folder_id="two", allow_pause=False, allow_files=False),
        ],
        observation=dict(
            source_session_id="session", folders=[dict(folder_id="one", can_pause=False)]
        ),
    )
    folder = Record(id=uuid4(), node_id=agent.node_id, present=True, syncthing_folder_id="one")
    node = Record(id=agent.node_id, syncthing_device_id="device", connection_ref=None, enabled=True)
    records = {(ManagedNode, node.id): node, (Folder, folder.id): folder}
    service = Mock()
    service.db.get.side_effect = lambda table, key: records.get((table, key))
    service.clock.now_utc.return_value = now
    service._active.return_value = None
    service._agent.return_value = service._authenticated.return_value = agent
    service._fresh.return_value = True
    hub = Record(listener=True, control=Record(data={}), service=lambda: nullcontext(service))
    directory = tmp_path.resolve() / "one"
    directory.mkdir()
    target = Record(folder_id="one", basic=True, path=str(directory))
    view = Record(device_id=agent.device_id, folders=[target], session="session")
    device = Record(
        adapter=Record(local_inventory=lambda: view),
        status="online",
        record={"agent_id": str(agent.id), "watch": ["one", "two"], "device_id": "device"},
        stop=threading.Event(),
        wake=threading.Event(),
    )
    state = Record(home=tmp_path)
    return Record(
        local=local,
        state=state,
        hub=hub,
        device=device,
        service=service,
        node=node,
        agent=agent,
        folder=folder,
        requests=local.Requests(state, hub),
        choices=local.LocalChoices(state, device),
        fields=dict(copy=str(folder.id), agent=str(agent.id)),
        target=target,
        session=Record(agent_id=agent.id, device_id=agent.device_id),
    )


def sync(pair):
    decisions = pair.choices.decisions()
    rows = pair.requests.sync(pair.service, "credential", decisions)
    pair.choices.sync(pair.session, rows, decisions)


def offer(pair):
    result = pair.requests.action("pause-request", pair.fields)
    assert result["status"] == "waiting"
    sync(pair)
    assert not pair.choices.allowed("one", None)
    assert not pair.agent.folders[0]["allow_pause"]
    return result["operation"]


def grant(pair):
    operation = offer(pair)
    pair.choices.decide("pause-allow", operation)
    assert not pair.choices.allowed("one", None)
    sync(pair)
    assert pair.choices.allowed("one", "session")
    assert pair.requests.action("pause-status", pair.fields)["status"] == "confirming"
    pair.agent.observation["folders"][0]["can_pause"] = True
    assert pair.requests.action("pause-status", pair.fields)["status"] == "granted"
    assert not pair.choices.allowed("two", None)
    return operation


@pytest.mark.parametrize(
    "change", ["foreign", "device", "moved", "missing", "disabled", "expired", "stale", "self"]
)
def test_cannot_request_for_another_or_stale_copy(pair, change):
    if change == "foreign":
        pair.agent.expires_at += timedelta(seconds=30)
    elif change == "device":
        pair.node.syncthing_device_id = "other"
    elif change == "moved":
        pair.folder.node_id = uuid4()
    elif change == "missing":
        pair.folder.present = False
    elif change == "disabled":
        pair.node.enabled = False
    elif change == "expired":
        pair.agent.revoked_at = datetime.now(UTC)
    elif change == "stale":
        pair.service._fresh.return_value = False
    else:
        pair.hub.control.data["agent"] = pair.fields["agent"]
    with pytest.raises(ValueError):
        pair.requests.action("pause-request", pair.fields)


@pytest.mark.parametrize("where", ["center", "device"])
@pytest.mark.parametrize("started", [True, False])
def test_revoke_after_restart_preserves_files_and_invalidates_command(pair, where, started):
    op = grant(pair)
    pair.requests = pair.local.Requests(pair.state, pair.hub)
    pair.choices = pair.local.LocalChoices(pair.state, pair.device)
    assert not pair.choices.allowed("one", None)
    sync(pair)
    assert pair.choices.allowed("one", "session")
    assert not pair.choices.allowed("one", "other")
    command = Record(folder_id="one", started_at=started)
    pair.service._active.return_value = command
    if where == "center":
        pair.requests.action("pause-stop", dict(pair.fields, operation=op))
    else:
        pair.choices.decide("pause-deny", op)
        assert not pair.choices.allowed("one", None)
    sync(pair)
    assert command.status == ("unknown" if started else "revoked")
    assert not pair.choices.allowed("one", None)
    assert pair.agent.folders == [
        dict(folder_id="one", allow_files=True, allow_pause=False),
        dict(folder_id="two", allow_files=False, allow_pause=False),
    ]
    assert not policy.observed(pair.agent, "one", writable=True)
    assert pair.choices.view() == []


def test_late_answer_cannot_grant_new_request(pair):
    old = offer(pair)
    pair.choices.decide("pause-allow", old)
    pair.requests.entries[pair.fields["copy"]]["deadline"] = 0
    sync(pair)
    assert not pair.choices.allowed("one", None)
    new = offer(pair)
    assert old != new
    with pytest.raises(ValueError):
        pair.choices.decide("pause-allow", old)
    with pytest.raises(ValueError):
        pair.requests.action("pause-stop", dict(pair.fields, operation=old))
    pair.choices.decide("pause-deny", new)
    sync(pair)
    assert pair.requests.action("pause-status", pair.fields)["status"] == "declined"


def test_reconnect_waits_for_current_observation(pair):
    op = offer(pair)
    pair.choices.decide("pause-allow", op)
    pair.service._fresh.return_value = False
    sync(pair)
    assert not pair.choices.allowed("one", None)
    pair.service._fresh.return_value = True
    sync(pair)
    assert pair.choices.allowed("one", "session")


@pytest.mark.parametrize(
    "change", ["path", "directory", "agent", "device", "copy", "device_file", "center_file"]
)
def test_replaced_identity_cannot_reuse_permission(pair, change):
    grant(pair)
    path = Path(pair.target.path)
    if change == "directory":
        path.rename(path.with_name("previous"))
        path.mkdir()
        assert not pair.choices.allowed("one", None)
    elif change == "path":
        pair.target.path = str(path.parent)
        assert not pair.choices.allowed("one", "session")
    elif change == "agent":
        pair.device.record["agent_id"] = str(uuid4())
    elif change == "device":
        pair.node.syncthing_device_id = "new"
    elif change == "copy":
        pair.folder.syncthing_folder_id = "two"
    elif change == "device_file":
        pair.choices.path.unlink()
        pair.choices = pair.local.LocalChoices(pair.state, pair.device)
    else:
        pair.requests.path.unlink()
        pair.requests = pair.local.Requests(pair.state, pair.hub)
    sync(pair)
    assert not pair.choices.allowed("one", None)
    assert not pair.agent.folders[0]["allow_pause"]
