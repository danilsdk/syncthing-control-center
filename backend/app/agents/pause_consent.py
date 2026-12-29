"""Permission for one registry copy on a confirmed LAN device."""

from uuid import UUID

from app.agents.local_control import enrolled
from app.models import Folder, ManagedNode


def matches(db, agent, item):
    if not enrolled(agent) or not agent.node_id:
        return False
    node = db.get(ManagedNode, agent.node_id)
    folder = db.get(Folder, UUID(item["copy"]))
    return bool(
        str(agent.id) == item["agent"]
        and agent.device_id == item["device"]
        and str(agent.node_id) == item["node"]
        and node
        and node.enabled
        and node.connection_ref is None
        and node.syncthing_device_id == agent.device_id
        and folder
        and folder.node_id == agent.node_id
        and folder.present
        and folder.syncthing_folder_id == item["folder"]
        and any(p["folder_id"] == item["folder"] for p in agent.folders)
    )


def observed(agent, folder_id, *, writable=False):
    return bool(
        agent.observation
        and agent.observation.get("source_session_id")
        and any(
            row["folder_id"] == folder_id and (not writable or row.get("can_pause"))
            for row in agent.observation["folders"]
        )
    )


def set_allowed(service, agent, folder_id, enabled):
    """Caller owns the device row lock. Leave all other folder rights intact."""
    if not enrolled(agent):
        raise ValueError
    policy = next((p for p in agent.folders if p["folder_id"] == folder_id), None)
    if not policy or policy.get("allow_pause", False) == enabled:
        return
    agent.folders = [
        dict(p, allow_pause=enabled) if p["folder_id"] == folder_id else p for p in agent.folders
    ]
    # A previous observation cannot authorize a new grant.
    if agent.observation:
        agent.observation = dict(
            agent.observation,
            folders=[
                dict(f, can_pause=False) if f["folder_id"] == folder_id else f
                for f in agent.observation["folders"]
            ],
        )
    now = service.clock.now_utc()
    command = service._active(agent.id, now)
    if command and command.folder_id == folder_id:
        command.status = "unknown" if command.started_at else "revoked"
        command.finished_at = now
