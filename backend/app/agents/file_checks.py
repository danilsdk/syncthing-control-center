"""Issue short verification leases for exact versions on individual recipients."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, or_, select, tuple_

from app.agents import direct_files as direct
from app.agents import files_protocol as wire
from app.file_gateway.mode import lock_mode
from app.file_gateway.service import _binding
from app.models import DeliveryRecipient, DeliveryVersion, DirectFolder, Folder

CHECK_TTL = timedelta(seconds=35)
CHECK_BATCH = 10


def scope(db, agent, version, settings, now):
    if version.ended_at is not None:
        return None
    folder = db.get(Folder, version.folder_id)
    if not direct.file_agent(agent, folder.syncthing_folder_id, now):
        return None
    mode = db.get(DirectFolder, version.folder_id)
    peers = None
    if mode is not None and mode.device_only:
        if not direct.exact_version(version, mode) or agent.id not in direct.members(mode):
            return None
        peers = tuple(
            sorted(x.device_id for x in direct.selected_devices(db, mode) if x.id != agent.id)
        )
    else:
        target = settings.file_targets.get(folder.id)
        if target is None or version.device_only or version.binding != _binding(target):
            return None
    return wire.FileScope(
        folder_id=folder.syncthing_folder_id, device_id=agent.device_id, peer_ids=peers
    )


def offer(service, credential, settings):
    agent = service._authenticated(credential)
    db = service.db
    now = service.clock.now_utc()
    if not service._fresh(agent, now):
        return ()
    folders = tuple(
        row["folder_id"] for row in agent.observation["folders"] if row.get("can_verify_files")
    )
    if not folders:
        return ()
    configured = [
        (folder_id, _binding(target))
        for folder_id, target in settings.file_targets.items()
        if target.syncthing_folder_id in folders
    ]
    eligible = or_(
        and_(
            DeliveryVersion.device_only.is_(True),
            DirectFolder.device_only.is_(True),
            DirectFolder.members.contains([{"agent_id": str(agent.id)}]),
        ),
        and_(
            or_(DirectFolder.device_only.is_(None), DirectFolder.device_only.is_(False)),
            tuple_(DeliveryVersion.folder_id, DeliveryVersion.binding).in_(configured),
        ),
    )
    rows = db.execute(
        select(DeliveryVersion, DeliveryRecipient)
        .join(DeliveryRecipient, DeliveryRecipient.version_id == DeliveryVersion.id)
        .join(Folder, Folder.id == DeliveryVersion.folder_id)
        .outerjoin(DirectFolder, DirectFolder.folder_id == Folder.id)
        .where(
            DeliveryRecipient.device_id == agent.device_id,
            Folder.syncthing_folder_id.in_(folders),
            DeliveryVersion.ended_at.is_(None),
            eligible,
            or_(
                DeliveryRecipient.bytes_lease_until.is_(None),
                DeliveryRecipient.bytes_lease_until <= now,
            ),
        )
        .order_by(DeliveryRecipient.bytes_checked_at.asc().nulls_first(), DeliveryVersion.id)
        .limit(CHECK_BATCH)
        .with_for_update(of=DeliveryRecipient, skip_locked=True)
    )
    plans = []
    for version, recipient in rows:
        binding = scope(db, agent, version, settings, now)
        try:
            wire.visible_name(version.filename)
        except (ValueError, UnicodeError):
            recipient.bytes_result = "unavailable"
            recipient.bytes_checked_at = now
            continue
        if binding is None:
            continue
        recipient.bytes_check_id = uuid4()
        recipient.bytes_lease_until = now + CHECK_TTL
        plans.append(
            wire.VerificationPlan(
                **binding.model_dump(),
                version_id=version.id,
                check_id=recipient.bytes_check_id,
                filename=version.filename,
                size=version.size,
                sha256=version.sha256,
            )
        )
    return tuple(plans)


def receipt(service, credential, settings, payload):
    agent = service._authenticated(credential)
    db = service.db
    version = db.get(DeliveryVersion, payload.version_id)
    if version is None:
        raise direct.missing()
    lock_mode(db, version.folder_id)
    db.refresh(version)
    recipient = db.get(DeliveryRecipient, (version.id, agent.device_id), with_for_update=True)
    now = service.clock.now_utc()
    if (
        recipient is None
        or recipient.bytes_check_id != payload.check_id
        or recipient.bytes_lease_until is None
        or recipient.bytes_lease_until <= now
        or scope(db, agent, version, settings, now) is None
    ):
        raise direct.missing()
    recipient.bytes_check_id = None
    recipient.bytes_lease_until = None
    recipient.bytes_result = payload.result
    recipient.bytes_checked_at = now
    if payload.result == "match":
        recipient.bytes_agent_id = agent.id
        recipient.bytes_verified_at = now
        if recipient.bytes_first_verified_at is None:
            recipient.bytes_first_verified_at = now
