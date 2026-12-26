"""Authorize direct transfers without accepting a body containing file data."""

import hashlib
import re
from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy import delete, select, update

from app.agents import files_protocol as wire
from app.agents.protocol import token_digest
from app.agents.service import AgentService
from app.contracts.errors import AppError
from app.demo_files import FORMATS, invalid
from app.file_gateway.mode import lock_mode
from app.file_gateway.source import require_detached
from app.models import (
    DeliveryRecipient,
    DeliveryVersion,
    DeviceAgent,
    DirectFolder,
    DirectTransfer,
    FileUpload,
    Folder,
)
from app.registry.permissions import account_for_access, folder_operators_enabled, has_access

TICKET_TTL = timedelta(minutes=2)


def unavailable():
    return AppError(503, "direct_file_unavailable", "No approved device is available for this file")


def missing():
    return AppError(404, "direct_file_missing", "Direct transfer or folder is unavailable")


def direct_binding(mode):
    return hashlib.sha256(f"scc:direct:{mode.folder_id}".encode()).hexdigest()


def members(mode):
    return {
        member.agent_id: member for member in map(wire.DirectMember.model_validate, mode.members)
    }


def file_agent(agent, folder_id, now, *, transfer=False):
    return (
        agent is not None
        and agent.confirmed_at is not None
        and AgentService._fresh(agent, now)
        and any(
            row["folder_id"] == folder_id
            and row.get("can_transfer_files" if transfer else "can_verify_files")
            for row in agent.observation["folders"]
        )
    )


def folder(db, folder_id):
    row = db.get(Folder, folder_id)
    if row is None:
        raise missing()
    return row


def storage(db, folder_id, settings):
    folder(db, folder_id)
    mode = db.get(DirectFolder, folder_id)
    configured = folder_id in settings.file_targets
    direct = mode is not None and mode.device_only
    return wire.StorageView(
        mode="device_only" if direct else "server_copy",
        revision=mode.revision if mode else 0,
        server_copy_configured=configured,
        must_detach_server_copy=not direct and configured,
        source_agent_id=mode.source_agent_id if direct else None,
        members=tuple(members(mode).values()) if direct else (),
    )


def change_storage(db, settings, folder_id, change, now):
    lock_mode(db, folder_id)
    current = storage(db, folder_id, settings)
    if not change.confirm or change.expected_revision != current.revision:
        raise AppError(409, "storage_confirmation_required", "Confirm the current storage revision")
    if change.mode == "server_copy" and not current.server_copy_configured:
        raise AppError(409, "server_copy_unconfigured", "Configure the approved VPS copy first")
    if (
        change.mode == current.mode
        and change.source_agent_id == current.source_agent_id
        and change.members == current.members
    ):
        return current

    row = folder(db, folder_id)
    if change.mode == "device_only":
        target = settings.file_targets.get(folder_id)
        if target is not None:
            require_detached(target, settings.connections[target.connection_ref], row.node_id)
        server_devices = {
            target.device_id
            for target in settings.file_targets.values()
            if target.syncthing_folder_id == row.syncthing_folder_id
        }
        for member in change.members:
            agent = db.get(DeviceAgent, member.agent_id)
            if (
                agent is None
                or agent.revoked_at is not None
                or agent.confirmed_at is None
                or agent.node_id is None
                or agent.device_id in server_devices
                or not any(
                    item["folder_id"] == row.syncthing_folder_id and item.get("allow_files")
                    for item in agent.folders
                )
            ):
                raise AppError(
                    422, "direct_member_invalid", "Select devices approved for this folder"
                )
        # A15 publication rows have empty data. Discard incomplete DB buffers;
        # any old files on the former mount require a separate administrator decision.
        db.execute(
            delete(FileUpload).where(
                FileUpload.folder_id == folder_id, FileUpload.published_at.is_(None)
            )
        )
    mode = db.get(DirectFolder, folder_id)
    if current.mode != change.mode:
        db.execute(
            update(DeliveryVersion)
            .where(DeliveryVersion.folder_id == folder_id, DeliveryVersion.ended_at.is_(None))
            .values(ended_at=now)
        )
    elif mode is not None and mode.device_only:
        _update_recipients(db, mode, change, now)
    if mode is None:
        mode = DirectFolder(folder_id=folder_id)
        db.add(mode)
    mode.revision = current.revision + 1
    mode.device_only = change.mode == "device_only"
    mode.source_agent_id = change.source_agent_id
    mode.members = [member.model_dump(mode="json") for member in change.members]
    db.flush()
    return storage(db, folder_id, settings)


def _update_recipients(db, mode, change, now):
    devices = [db.get(DeviceAgent, member.agent_id).device_id for member in change.members]
    versions = db.scalars(
        select(DeliveryVersion.id).where(
            DeliveryVersion.folder_id == mode.folder_id,
            DeliveryVersion.device_only.is_(True),
            DeliveryVersion.ended_at.is_(None),
        )
    )
    for version_id in versions:
        for device_id in devices:
            if db.get(DeliveryRecipient, (version_id, device_id)) is None:
                db.add(
                    DeliveryRecipient(
                        version_id=version_id,
                        device_id=device_id,
                        state="waiting",
                        observed_at=now,
                    )
                )


def active_mode(db, folder_id):
    mode = db.get(DirectFolder, folder_id)
    if mode is None or not mode.device_only:
        raise missing()
    return mode


def selected_devices(db, mode):
    return db.scalars(select(DeviceAgent).where(DeviceAgent.id.in_(tuple(members(mode))))).all()


def exact_version(version, mode):
    return (
        version is not None
        and version.ended_at is None
        and (version.folder_id == mode.folder_id and version.binding == direct_binding(mode))
    )


def upload_name(name, file_id):
    stem, sep, ext = name.rpartition(".")
    if (
        not sep
        or ext.lower() not in FORMATS
        or not stem
        or stem.startswith(".")
        or re.search(r"[/\\\x00-\x1f]", name)
    ):
        raise invalid()
    stem = re.sub(r"[^\w ()-]+", "_", stem)[:56].strip() or "file"
    return f"{stem}-{file_id}.{ext.lower()}"


def issue(
    db, clock, folder_id, user, browser_origin, *, upload=None, version_id=None, device_id=None
):
    lock_mode(db, folder_id)
    mode = active_mode(db, folder_id)
    now = clock.now_utc()
    row = folder(db, folder_id)
    selected = members(mode)
    if upload is not None:
        agent = db.get(DeviceAgent, mode.source_agent_id)
        version_id = uuid4()
        file = wire.FileVersion(
            filename=upload_name(upload.name, version_id.hex[:16]),
            size=upload.size,
            sha256=upload.sha256,
        )
    else:
        version = db.get(DeliveryVersion, version_id)
        if not exact_version(version, mode):
            raise missing()
        # A local observation is not a grant to download an arbitrary user filename.
        if version.source != "web":
            raise unavailable()
        file = wire.FileVersion.model_validate(version, from_attributes=True)
        agent = db.scalar(
            select(DeviceAgent).where(
                DeviceAgent.id.in_(tuple(selected)),
                DeviceAgent.device_id == device_id,
                DeviceAgent.revoked_at.is_(None),
            )
        )
    member = selected.get(agent.id) if agent is not None else None
    if (
        not member
        or not member.browser_origin
        or not file_agent(agent, row.syncthing_folder_id, now, transfer=True)
    ):
        raise unavailable()
    if upload is None:
        recipient = db.get(DeliveryRecipient, (version_id, agent.device_id))
        if not recent_match(recipient, agent, now):
            raise unavailable()
    token = token_urlsafe(32)
    expires_at = min(now + TICKET_TTL, user.expires_at)
    db.execute(delete(DirectTransfer).where(DirectTransfer.expires_at <= now))
    db.add(
        DirectTransfer(
            token_digest=token_digest(token),
            folder_id=folder_id,
            revision=mode.revision,
            agent_id=agent.id,
            user_id=user.user.id,
            version_id=version_id,
            origin=browser_origin,
            method="PUT" if upload is not None else "GET",
            filename=file.filename,
            size=file.size,
            sha256=file.sha256,
            expires_at=expires_at,
        )
    )
    return wire.TransferTicket(
        version_id=version_id,
        device_id=agent.device_id,
        browser_origin=member.browser_origin,
        method="PUT" if upload is not None else "GET",
        ticket=token,
        expires_at=expires_at,
    )


def recent_match(recipient, agent, now):
    return (
        recipient is not None
        and recipient.bytes_agent_id == agent.id
        and recipient.bytes_result == "match"
        and AgentService._recent(recipient.bytes_checked_at, now)
    )


def authorize(service, credential, use):
    agent = service._authenticated(credential)
    db = service.db
    ticket = db.get(DirectTransfer, token_digest(use.ticket))
    if ticket is None or ticket.agent_id != agent.id:
        raise missing()
    lock_mode(db, ticket.folder_id)
    mode = active_mode(db, ticket.folder_id)
    row = folder(db, ticket.folder_id)
    now = service.clock.now_utc()
    if (
        ticket.revision != mode.revision
        or ticket.method != use.method
        or ticket.origin != use.origin
        or ticket.expires_at <= now
        or agent.id not in members(mode)
        or not file_agent(agent, row.syncthing_folder_id, now, transfer=True)
    ):
        raise missing()
    capability = "upload_files" if use.method == "PUT" else "read_files"
    if not has_access(
        db,
        account_for_access(db, ticket.user_id),
        row.id,
        (capability,),
        operators_enabled=folder_operators_enabled(),
    ):
        raise missing()
    if use.method == "GET" and not exact_version(db.get(DeliveryVersion, ticket.version_id), mode):
        raise missing()
    peers = tuple(sorted(x.device_id for x in selected_devices(db, mode) if x.id != agent.id))
    return (
        ticket,
        mode,
        wire.TransferPlan(
            version_id=ticket.version_id,
            folder_id=row.syncthing_folder_id,
            filename=ticket.filename,
            size=ticket.size,
            sha256=ticket.sha256,
            device_id=agent.device_id,
            peer_ids=peers,
        ),
    )


def finish(service, credential, use):
    ticket, mode, plan = authorize(service, credential, use)
    if use.method != "PUT":
        raise missing()
    db = service.db
    if db.get(DeliveryVersion, plan.version_id) is not None:
        return
    now = service.clock.now_utc()
    db.add(
        DeliveryVersion(
            id=plan.version_id,
            folder_id=mode.folder_id,
            binding=direct_binding(mode),
            filename=plan.filename,
            size=plan.size,
            sha256=plan.sha256,
            source="web",
            upload_id=plan.version_id.hex[:16],
            discovered_at=now,
            device_only=True,
            required_evidence="device_bytes",
        )
    )
    db.flush()
    for device in selected_devices(db, mode):
        db.add(
            DeliveryRecipient(
                version_id=plan.version_id,
                device_id=device.device_id,
                state="waiting",
                observed_at=now,
            )
        )
