"""Project one shared folder from reciprocal, current configuration observations."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, select, true

from app.config import Settings
from app.contracts.dto import FolderParticipant, FolderTopology, TopologyRelationship
from app.contracts.errors import AppError
from app.contracts.types import ApiStatus
from app.db import Database, DatabaseNotReady
from app.models import CommandExecution, Folder, ManagedNode, SyncRule
from app.registry.agents import expired
from app.registry.projections import stale


@dataclass(frozen=True)
class Member:
    node: ManagedNode
    folder: Folder | None
    status: ApiStatus
    online: bool
    topology_current: bool
    resume_allowed: bool
    files_available: bool

    @property
    def peers(self) -> set[str]:
        if self.folder is None:
            return set()
        return set(self.folder.topology_device_ids or ()) - {self.node.syncthing_device_id}


def _topology_covers_config(folder: Folder) -> bool:
    config_at, topology_at = folder.config_observed_at, folder.topology_observed_at
    return config_at is None or (topology_at is not None and topology_at >= config_at)


def _member(
    node: ManagedNode,
    folder: Folder | None,
    busy: bool,
    settings: Settings,
    now: datetime,
    files_target: tuple[UUID, UUID] | None,
) -> Member:
    configured = settings.connections.get(node.connection_ref)
    status = ApiStatus(node.api_status)
    if configured is None:
        if node.connection_ref is not None:
            status = ApiStatus.UNKNOWN
    elif configured.expected_device_id not in (None, node.syncthing_device_id):
        status = ApiStatus.IDENTITY_MISMATCH
    threshold = settings.stale_after_seconds
    online = (
        node.enabled
        and node.syncthing_device_id is not None
        and status == ApiStatus.OK
        and not expired(node, now)
        and not stale(node.last_seen_at, now, threshold)
    )
    present = online and folder is not None and folder.present
    topology_current = (
        present
        and folder.topology_device_ids is not None
        and not stale(folder.topology_observed_at, now, threshold)
        and _topology_covers_config(folder)
    )
    resume_allowed = (
        present
        and configured is not None
        and configured.allow_commands
        and not busy
        and not stale(folder.config_observed_at, now, threshold)
    )
    files_available = (
        node.enabled
        and folder is not None
        and folder.present
        and (node.id, folder.id) == files_target
    )
    return Member(node, folder, status, online, topology_current, resume_allowed, files_available)


def _group(anchor: Member, by_device: dict[str, list[Member]]) -> dict[UUID, Member]:
    group = {anchor.node.id: anchor}
    queue = deque([anchor])
    while queue:
        member = queue.popleft()
        local_id = member.node.syncthing_device_id
        if not member.topology_current or len(by_device.get(local_id, ())) != 1:
            continue
        for device_id in sorted(member.peers):
            matches = by_device.get(device_id, ())
            if len(matches) != 1:
                continue
            peer = matches[0]
            if peer.node.id not in group and peer.topology_current and local_id in peer.peers:
                group[peer.node.id] = peer
                queue.append(peer)
    return group


def _participant(
    member: Member | None,
    device_id: str | None,
    relationship: TopologyRelationship,
    now: datetime,
    threshold: int,
) -> FolderParticipant:
    node = member.node if member else None
    folder = member.folder if member else None
    observed_at = folder.topology_observed_at if folder else None
    runtime_error = None
    if (
        folder is not None
        and folder.runtime_error_at is not None
        and (
            folder.runtime_observed_at is None
            or folder.runtime_error_at >= folder.runtime_observed_at
        )
    ):
        runtime_error = folder.runtime_error_code
    current_runtime = (
        member is not None
        and member.online
        and folder is not None
        and folder.present
        and runtime_error is None
        and not stale(folder.runtime_observed_at, now, threshold)
        # A registry refresh can advance config while its runtime read fails.
        and (
            _topology_covers_config(folder)
            or folder.runtime_observed_at >= folder.config_observed_at
        )
    )
    allowed = (
        ("resume",)
        if member and member.resume_allowed and relationship in ("anchor", "confirmed")
        else ()
    )
    return FolderParticipant(
        relationship=relationship,
        device_id=device_id,
        node_id=node.id if node else None,
        folder_id=folder.id if folder else None,
        display_name=node.display_name if node else None,
        mode=folder.topology_mode if folder and _topology_covers_config(folder) else None,
        present=folder.present if folder else None,
        api_status=member.status if member else None,
        topology_observed_at=observed_at,
        observation_age_seconds=(
            int((now - observed_at).total_seconds())
            if observed_at is not None and observed_at <= now
            else None
        ),
        is_stale=member is None or not member.topology_current,
        actual_paused=folder.actual_paused if folder else None,
        config_observed_at=folder.config_observed_at if folder else None,
        runtime_observed_at=folder.runtime_observed_at if folder else None,
        runtime_state=folder.runtime_state if current_runtime else None,
        need_bytes=folder.need_bytes if current_runtime else None,
        pull_errors=folder.pull_errors if current_runtime else None,
        runtime_error_code=runtime_error,
        allowed_actions=allowed,
        files_available=member.files_available if member else False,
    )


def _participants(anchor: Member, members: list[Member], now: datetime, threshold: int):
    by_device: dict[str, list[Member]] = defaultdict(list)
    for member in members:
        if member.node.syncthing_device_id is not None:
            by_device[member.node.syncthing_device_id].append(member)

    group = _group(anchor, by_device)
    yield _participant(anchor, anchor.node.syncthing_device_id, "anchor", now, threshold)
    for member in group.values():
        if member is not anchor:
            yield _participant(member, member.node.syncthing_device_id, "confirmed", now, threshold)

    outgoing = set().union(*(member.peers for member in group.values()))
    current_outgoing = set().union(
        *(member.peers for member in group.values() if member.topology_current)
    )
    group_ids = {member.node.syncthing_device_id for member in group.values()}
    current_ids = {
        member.node.syncthing_device_id for member in group.values() if member.topology_current
    }
    incoming = {
        member.node.syncthing_device_id
        for member in members
        if member.node.syncthing_device_id is not None and member.peers & group_ids
    }
    # Include other registrations of a group identity explicitly, without picking one.
    duplicate_ids = {device for device in group_ids if len(by_device.get(device, ())) > 1}
    for device_id in sorted(outgoing | incoming | duplicate_ids):
        matches = by_device.get(device_id, ())
        if not matches:
            yield _participant(None, device_id, "incomplete", now, threshold)
        for member in matches:
            if member.node.id in group:
                continue
            contradictory = member.topology_current and (
                device_id in current_outgoing or bool(member.peers & current_ids)
            )
            relation = "ambiguous" if len(matches) > 1 or contradictory else "incomplete"
            yield _participant(member, device_id, relation, now, threshold)


def read_topology(
    database: Database,
    settings: Settings,
    now: datetime,
    node_id: UUID,
    folder_id: UUID,
    *,
    files_target: tuple[UUID, UUID] | None = None,
) -> FolderTopology:
    requested = (
        select(Folder.syncthing_folder_id)
        .where(Folder.id == folder_id, Folder.node_id == node_id)
        .subquery()
    )
    active_rule = (
        select(SyncRule.id)
        .where(SyncRule.folder_id == Folder.id, SyncRule.enabled.is_(True))
        .exists()
    )
    pending_command = (
        select(CommandExecution.id)
        .where(CommandExecution.folder_id == Folder.id, CommandExecution.status == "pending")
        .exists()
    )
    statement = (
        select(ManagedNode, Folder, active_rule | pending_command)
        .join_from(ManagedNode, requested, true())
        .outerjoin(
            Folder,
            and_(
                Folder.node_id == ManagedNode.id,
                Folder.syncthing_folder_id == requested.c.syncthing_folder_id,
            ),
        )
        .order_by(ManagedNode.id)
    )
    try:
        with database.session() as session:
            members = [
                _member(node, folder, busy, settings, now, files_target)
                for node, folder, busy in session.execute(statement)
            ]
    except DatabaseNotReady:
        raise AppError(503, "service_unavailable", "Database is unavailable") from None
    anchor = next((member for member in members if member.node.id == node_id), None)
    if anchor is None or anchor.folder is None:
        raise AppError(404, "folder_not_found", "Folder was not found")
    return FolderTopology(
        node_id=node_id,
        folder_id=folder_id,
        syncthing_folder_id=anchor.folder.syncthing_folder_id,
        label=anchor.folder.label,
        participants=tuple(_participants(anchor, members, now, settings.stale_after_seconds)),
    )
