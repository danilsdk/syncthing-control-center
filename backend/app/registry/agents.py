"""Registry binding and projection of locally observed folders, without REST credentials."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.protocol import STALE_SECONDS, AgentObservation
from app.contracts.dto import AgentAccess
from app.contracts.errors import AppError
from app.models import DeviceAgent, Folder, ManagedNode


def lock_identity(db: Session, device_id: str) -> None:
    # Also serialize the zero-match case with a concurrent direct registration.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(device_id, 0))))


def bind(db: Session, agent: DeviceAgent, selected: UUID | None = None) -> None:
    if agent.node_id is not None:
        if selected is not None and selected != agent.node_id:
            raise AppError(409, "agent_conflict", "This registration is already bound")
        return
    lock_identity(db, agent.device_id)
    matches = db.scalars(
        select(ManagedNode.id).where(ManagedNode.syncthing_device_id == agent.device_id)
    ).all()
    if selected is not None:
        if selected not in matches:
            raise AppError(409, "identity_mismatch", "The selected device identity does not match")
        agent.node_id = selected
    elif len(matches) == 1:
        agent.node_id = matches[0]
    elif not matches:
        node = ManagedNode(
            id=uuid4(),
            display_name=agent.display_name,
            syncthing_device_id=agent.device_id,
            connection_ref=None,
        )
        db.add(node)
        db.flush()
        agent.node_id = node.id
    # Multiple matches stay unbound until the owner selects a matching UUID.


def managed_by_agent(db: Session, agent: DeviceAgent) -> ManagedNode | None:
    if agent.node_id is None:
        return None
    return db.scalar(
        select(ManagedNode)
        .where(
            ManagedNode.id == agent.node_id,
            ManagedNode.connection_ref.is_(None),
            ManagedNode.syncthing_device_id == agent.device_id,
        )
        .with_for_update()
    )


def observe(
    db: Session, agent: DeviceAgent, observation: AgentObservation | None, now: datetime
) -> None:
    node = managed_by_agent(db, agent)
    if node is None or not node.enabled:
        return
    if node.last_checked_at is not None and now < node.last_checked_at:
        node.api_status = "unknown"
        return
    node.last_checked_at = now
    if observation is None:
        node.api_status = {
            "identity_mismatch": "identity_mismatch",
            "auth_error": "auth_error",
            "invalid_response": "invalid_response",
            "unreachable": "unreachable",
            "timeout": "unreachable",
        }.get(agent.error, "unknown")
        return

    node.api_status = "ok"
    node.last_seen_at = now
    existing = {
        f.syncthing_folder_id: f
        for f in db.scalars(select(Folder).where(Folder.node_id == node.id))
    }
    for item in observation.folders:
        folder = existing.pop(item.folder_id, None)
        if folder is None:
            folder = Folder(node_id=node.id, syncthing_folder_id=item.folder_id)
            db.add(folder)
        folder.present = True
        folder.label = item.label or folder.label or item.folder_id.strip()[:80]
        folder.actual_paused, folder.config_observed_at = item.paused, now
        folder.runtime_state, folder.need_bytes = item.runtime_state, item.need_bytes
        folder.runtime_observed_at = now if item.runtime_state is not None else None
        folder.topology_mode = item.mode
        folder.topology_device_ids = list(item.device_ids) if item.device_ids is not None else None
        folder.topology_observed_at = now if item.device_ids is not None or item.mode else None
    for missing in existing.values():
        missing.present = False


def expired(node: ManagedNode, now: datetime) -> bool:
    return node.connection_ref is None and (
        node.last_seen_at is None
        or not 0 <= (now - node.last_seen_at).total_seconds() < STALE_SECONDS
    )


def capabilities(db: Session, node: ManagedNode) -> dict[str, AgentAccess]:
    if node.connection_ref is not None or node.api_status != "ok" or not node.enabled:
        return {}
    agent = db.scalar(
        select(DeviceAgent).where(
            DeviceAgent.node_id == node.id,
            DeviceAgent.device_id == node.syncthing_device_id,
            DeviceAgent.confirmed_at.is_not(None),
            DeviceAgent.revoked_at.is_(None),
            DeviceAgent.error.is_(None),
            DeviceAgent.last_observed_at == node.last_seen_at,
        )
    )
    if agent is None or not agent.observation:
        return {}
    policies = {row["folder_id"]: row for row in agent.folders}
    result = {}
    for item in agent.observation["folders"]:
        policy = policies.get(item["folder_id"], {})
        files = bool(policy.get("allow_files") and item.get("can_verify_files"))
        result[item["folder_id"]] = AgentAccess(
            agent_id=agent.id,
            can_pause=bool(policy.get("allow_pause") and item["can_pause"]),
            can_verify_files=files,
            can_transfer_files=files and bool(item.get("can_transfer_files")),
        )
    return result
