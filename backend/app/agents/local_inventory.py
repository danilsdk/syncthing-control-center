"""One-use metadata grants tied to an approved registration and direct storage revision."""

from collections import Counter
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.agents import direct_files as direct
from app.agents import inventory_protocol as wire
from app.agents.service import AgentService
from app.delivery.local_versions import reconcile
from app.file_gateway.mode import lock_mode
from app.models import DeviceInventory, DirectFolder, Folder

GRANT_TTL = timedelta(seconds=35)


def _allowed(agent, folder, now):
    return (
        folder.present
        and direct.file_agent(agent, folder.syncthing_folder_id, now)
        and any(
            row["folder_id"] == folder.syncthing_folder_id and row.get("allow_files")
            for row in agent.folders
        )
    )


def offer(service, credential, request):
    agent = service._authenticated(credential)
    db = service.db
    modes = db.execute(
        select(DirectFolder, Folder)
        .join(Folder, Folder.id == DirectFolder.folder_id)
        .where(
            DirectFolder.device_only.is_(True),
            DirectFolder.members.contains([{"agent_id": str(agent.id)}]),
            Folder.syncthing_folder_id.in_(request.folders),
        )
        .order_by(DirectFolder.folder_id)
    ).all()
    counts = Counter(folder.syncthing_folder_id for _, folder in modes)
    plans = []
    for mode, folder in modes:
        # Never choose between ambiguous registrations by name or external ID.
        if counts[folder.syncthing_folder_id] != 1:
            continue
        lock_mode(db, folder.id)
        db.refresh(mode)
        now = service.clock.now_utc()
        if not (
            mode.device_only and agent.id in direct.members(mode) and _allowed(agent, folder, now)
        ):
            continue
        devices = direct.selected_devices(db, mode)
        if len(devices) != len(mode.members):
            continue
        peers = tuple(sorted(d.device_id for d in devices if d.id != agent.id))
        row = db.get(DeviceInventory, (folder.id, agent.id))
        if row is None:
            row = DeviceInventory(folder_id=folder.id, agent_id=agent.id)
            db.add(row)
        if row.revision != mode.revision:
            row.revision = mode.revision
            row.files, row.status, row.observed_at = {}, "unknown", None
        row.request_id, row.requested_at = uuid4(), now
        plans.append(
            wire.InventoryPlan(
                device_id=agent.device_id,
                folder_id=folder.syncthing_folder_id,
                folder_uuid=folder.id,
                peer_ids=peers,
                revision=mode.revision,
                request_id=row.request_id,
            )
        )
    return tuple(plans)


def samples(db, mode, folder, now):
    rows = {
        row.agent_id: row
        for row in db.scalars(
            select(DeviceInventory).where(
                DeviceInventory.folder_id == mode.folder_id,
                DeviceInventory.revision == mode.revision,
            )
        )
    }
    devices = direct.selected_devices(db, mode)
    valid = {}
    for agent in devices:
        row = rows.get(agent.id)
        if (
            row is not None
            and AgentService._recent(row.observed_at, now)
            and _allowed(agent, folder, now)
        ):
            valid[agent.id] = row
    return devices, valid


def report(service, credential, payload):
    agent = service._authenticated(credential)
    db = service.db
    lock_mode(db, payload.folder_uuid)
    mode = direct.active_mode(db, payload.folder_uuid)
    folder = direct.folder(db, payload.folder_uuid)
    row = db.get(DeviceInventory, (folder.id, agent.id), with_for_update=True)
    now = service.clock.now_utc()
    if (
        row is None
        or row.request_id != payload.request_id
        or row.revision != mode.revision
        or not row.requested_at <= now < row.requested_at + GRANT_TTL
        or agent.id not in direct.members(mode)
        or not _allowed(agent, folder, now)
    ):
        raise direct.missing()
    row.request_id = None
    # The scan started no earlier than this server-issued grant. Never trust a client clock.
    row.observed_at = row.requested_at
    row.status = payload.status
    row.files = {f.filename: [f.size, f.sha256] for f in payload.files} | dict.fromkeys(
        payload.pending
    )
    db.flush()
    devices, valid = samples(db, mode, folder, now)
    reconcile(db, mode, devices, valid, agent, row, now)


def view(db, folder_id, now):
    mode = direct.active_mode(db, folder_id)
    devices, valid = samples(db, mode, direct.folder(db, folder_id), now)
    states = []
    distinct = {}
    for agent in sorted(devices, key=lambda a: a.id):
        sample = valid.get(agent.id)
        pending = []
        if sample:
            for name, info in sample.files.items():
                if info is None:
                    pending.append(name)
                else:
                    distinct.setdefault(name, set()).add(tuple(info))
        states.append(
            wire.InventoryState(
                agent_id=agent.id,
                status=sample.status if sample else "unknown",
                observed_at=sample.observed_at if sample else None,
                pending=tuple(sorted(pending)),
            )
        )
    return wire.InventoryView(
        devices=tuple(states),
        conflicts=tuple(sorted(name for name, hashes in distinct.items() if len(hashes) > 1)),
    )
