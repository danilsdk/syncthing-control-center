"""Registry A23 on the owned PostgreSQL cluster, using the real service transactions."""

from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from app.agents import protocol as wire
from app.agents import schemas as admin
from app.agents.service import AgentService
from app.contracts import dto
from app.contracts.errors import AppError
from app.models import DeviceAgent, ManagedNode
from app.topology.service import read_topology
from sqlalchemy import select, text

pytestmark = pytest.mark.postgres
A, B = ("-".join([part] * 8) for part in ("ABCDEFG", "BCDEFGH"))


def enroll(realm, device=A, *, manual=False):
    key = token_urlsafe(32)
    policy = wire.AgentFolderPolicy(folder_id="shared", allow_pause=True, allow_files=True)
    with realm.database.session() as db:
        service = AgentService(db, realm.clock)
        if manual:
            invite = service.invite(
                admin.AgentInvitationRequest(
                    display_name="Laptop", device_id=device, folders=(policy,)
                )
            )
            service.claim(
                wire.AgentClaim(
                    invitation_id=invite.agent_id,
                    invitation=invite.invitation,
                    device_id=device,
                    credential=key,
                )
            )
            assert service.status(invite.agent_id).node_id is None
            approval = admin.AgentApproval(fingerprint=wire.token_digest(key)[:16])
            status = service.confirm(invite.agent_id, approval)
            assert service.confirm(invite.agent_id, approval) == status
        else:
            session = wire.AgentSession(agent_id=uuid4(), device_id=device, folders=(policy,))
            service.register_lan_observer(session, key, "Laptop")
            status = service.status(session.agent_id)
    return status, key


def report(realm, key, device=A, *, peers=(), error=None, empty=False, **changes):
    folder = (
        dict(
            folder_id="shared",
            label="Photos",
            mode="sendreceive",
            device_ids=peers,
            paused=False,
            can_pause=False,
            runtime_state="idle",
            need_bytes=0,
        )
        | changes
    )
    payload = wire.AgentHeartbeat(
        device_id=device,
        version="1.1.0",
        error=error,
        observation=None if error else {"folders": [] if empty else [folder]},
    )
    with realm.database.session() as db:
        return AgentService(db, realm.clock).heartbeat(key, payload)


def copy(realm, status):
    (folder,) = realm.service.folders(status.node_id, 50, 0).items
    return folder


def test_two_observers_separate_copies_reciprocal_topology_and_no_implicit_access(realm):
    realm.settings.connections.clear()
    assert not realm.settings.file_targets
    first, key = enroll(realm)
    other, second = enroll(realm, B)
    assert realm.service.nodes(50, 0).total == 2
    assert realm.service.node(first.node_id).is_stale
    report(realm, key)
    report(realm, second, B)
    a, b = copy(realm, first), copy(realm, other)
    assert a.id != b.id and a.label == b.label == "Photos"
    assert a.node_id != b.node_id and a.syncthing_folder_id == b.syncthing_folder_id
    assert a.agent_access == dto.AgentAccess(
        agent_id=first.agent_id, can_pause=False, can_verify_files=False, can_transfer_files=False
    )
    assert all(
        n.via_agent and not n.allow_commands and not n.is_stale
        for n in realm.service.nodes(50, 0).items
    )

    def members():
        return read_topology(
            realm.database, realm.settings, realm.clock.now, a.node_id, a.id
        ).participants

    assert len(members()) == 1
    report(realm, key, peers=(B,))
    assert not any(m.relationship == "confirmed" for m in members())
    report(realm, second, B, peers=(A,))
    assert [m.relationship for m in members()] == ["anchor", "confirmed"]
    assert all(not m.files_available and not m.allowed_actions for m in members())
    for forbidden in ({"can_pause": True}, {"can_verify_files": True}, {"folder_id": "other"}):
        with pytest.raises(AppError, match="permissions"):
            report(realm, key, **forbidden)
    assert copy(realm, first).id == a.id
    realm.clock.advance(wire.STALE_SECONDS)
    assert realm.service.node(a.node_id).is_stale and copy(realm, first).is_stale
    assert copy(realm, first).agent_access is None
    assert not any(m.relationship == "confirmed" for m in members())
    assert realm.calls == []


def test_failure_revocation_reconnect_and_device_change_do_not_reassign_history(realm):
    first, key = enroll(realm)
    report(realm, key)
    a = copy(realm, first)
    with pytest.raises(AppError, match="identity"):
        report(realm, key, B)
    report(realm, key, error="identity_mismatch")
    assert realm.service.node(a.node_id).api_status == "identity_mismatch"
    assert copy(realm, first).is_stale
    report(realm, key, empty=True)
    assert not copy(realm, first).present
    report(realm, key, label=None, mode=None, device_ids=None)
    assert copy(realm, first).id == a.id
    with realm.database.session() as db:
        AgentService(db, realm.clock).revoke(first.agent_id)
    assert realm.service.node(a.node_id).is_stale
    assert copy(realm, first).agent_access is None
    with pytest.raises(AppError, match="credential"):
        report(realm, key)
    new, replacement = enroll(realm)
    assert new.node_id == first.node_id and first.agent_id != new.agent_id
    report(realm, replacement)
    assert copy(realm, new).id == a.id
    changed, _ = enroll(realm, B)
    assert changed.node_id != a.node_id and realm.service.nodes(50, 0).total == 2


def test_agent_command_requires_both_permissions_and_enabled_binding(realm):
    agent, key = enroll(realm, manual=True)
    request = wire.AgentPauseRequest(command_id=uuid4(), folder_id="shared", paused=True)
    with realm.database.session() as db:
        AgentService(db, realm.clock).queue(agent.agent_id, request)
    assert report(realm, key).command is None
    assert not copy(realm, agent).agent_access.can_pause
    offer = report(realm, key, can_pause=True, can_verify_files=True)
    assert offer.command.command_id == request.command_id
    access = copy(realm, agent).agent_access
    assert access.can_pause and access.can_verify_files and not access.can_transfer_files
    realm.service.patch(agent.node_id, dto.NodePatch(enabled=False))
    assert report(realm, key, can_pause=True).command is None
    with realm.database.session() as db, pytest.raises(AppError, match="no longer available"):
        AgentService(db, realm.clock).start(key, request.command_id, A)
    realm.service.patch(agent.node_id, dto.NodePatch(enabled=True))
    with realm.database.session() as db, pytest.raises(AppError, match="no longer available"):
        AgentService(db, realm.clock).start(key, request.command_id, A)
    assert report(realm, key, can_pause=True).command.command_id == request.command_id
    with realm.database.session() as db:
        assert AgentService(db, realm.clock).start(key, request.command_id, A).valid_seconds > 0


@pytest.mark.parametrize("ambiguous", [False, True])
def test_direct_connection_has_one_command_route_and_preserves_its_observations(realm, ambiguous):
    for source in realm.sources.values():
        source.device = A
    first = realm.service.register(dto.NodeCreate(connection_ref="node-a", display_name="Home"))
    if ambiguous:
        realm.service.register(dto.NodeCreate(connection_ref="node-b", display_name="Office"))
    agent, key = enroll(realm, manual=True)
    if ambiguous:
        assert agent.requires_node_selection and agent.node_id is None
        with realm.database.session() as db:
            service = AgentService(db, realm.clock)
            with pytest.raises(AppError, match="identity"):
                service.confirm(
                    agent.agent_id,
                    admin.AgentApproval(fingerprint=agent.fingerprint, node_id=uuid4()),
                )
            agent = service.confirm(
                agent.agent_id, admin.AgentApproval(fingerprint=agent.fingerprint, node_id=first.id)
            )
    assert agent.node_id == first.id and not agent.requires_node_selection
    report(realm, key, paused=True, can_pause=True)
    assert realm.service.nodes(50, 0).total == (2 if ambiguous else 1)
    assert not realm.service.node(first.id).via_agent
    assert all(not f.actual_paused for f in realm.service.folders(first.id, 50, 0).items)
    with realm.database.session() as db, pytest.raises(AppError, match="cannot receive"):
        AgentService(db, realm.clock).queue(
            agent.agent_id,
            wire.AgentPauseRequest(command_id=uuid4(), folder_id="shared", paused=True),
        )


def test_upgrade_links_old_confirmed_agents_and_ignores_pending_or_revoked(realm):
    config = Config(str(Path(__file__).resolve().parents[3] / "backend/alembic.ini"))
    with realm.database.engine.begin() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "a190_direct_files")
        for device, confirmed, revoked in [(A, True, False), (B, False, False), (B, True, True)]:
            conn.execute(
                text("""
                INSERT INTO device_agents
                    (id,device_id,display_name,folders,invitation_digest,credential_digest,
                     created_at,expires_at,confirmed_at,revoked_at)
                VALUES (:id,:device,'Laptop','[]',:invite,:credential,now(),now(),
                        CASE WHEN :confirmed THEN now() END,CASE WHEN :revoked THEN now() END)
            """),
                dict(
                    id=uuid4(),
                    device=device,
                    confirmed=confirmed,
                    revoked=revoked,
                    invite=wire.token_digest(token_urlsafe(32)),
                    credential=wire.token_digest(token_urlsafe(32)),
                ),
            )
        command.upgrade(config, "head")
        (node,) = conn.execute(select(ManagedNode.id, ManagedNode.connection_ref)).all()
        assert node.connection_ref is None
        assert conn.scalars(
            select(DeviceAgent.node_id).where(DeviceAgent.node_id.is_not(None))
        ).all() == [node.id]
        command.downgrade(config, "a190_direct_files")
        assert conn.scalar(select(ManagedNode.enabled).where(ManagedNode.id == node.id)) is False
        command.upgrade(config, "head")
