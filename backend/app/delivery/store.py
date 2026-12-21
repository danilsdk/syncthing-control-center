"""State transitions for delivery versions, observations and deadlines."""

from collections import defaultdict
from datetime import timedelta

from app.contracts.dto import DeliveryDevice, DeliveryHistory, DeliveryVersionView
from app.contracts.errors import AppError
from app.file_gateway.events import published_uploads
from app.file_gateway.service import _binding
from app.models import DeliveryRecipient, DeliveryVersion, Folder, ManagedNode
from sqlalchemy import func, select


def unavailable():
    return AppError(404, "delivery_unavailable", "Delivery history is unavailable")


def target_node(db, folder_id, target):
    return db.scalar(
        select(ManagedNode.id)
        .join(Folder, Folder.node_id == ManagedNode.id)
        .where(
            Folder.id == folder_id,
            Folder.present.is_(True),
            Folder.syncthing_folder_id == target.syncthing_folder_id,
            ManagedNode.enabled.is_(True),
            ManagedNode.connection_ref == target.connection_ref,
            ManagedNode.syncthing_device_id == target.device_id,
        )
    )


def current_versions(folder_id, target):
    return select(DeliveryVersion).where(
        DeliveryVersion.folder_id == folder_id,
        DeliveryVersion.binding == _binding(target),
        DeliveryVersion.ended_at.is_(None),
    )


def _parties(db, versions):
    groups = defaultdict(list)
    if versions:
        for device in db.scalars(
            select(DeliveryRecipient)
            .where(DeliveryRecipient.version_id.in_([version.id for version in versions]))
            .order_by(DeliveryRecipient.device_id)
        ):
            groups[device.version_id].append(device)
    return groups


def observe_inventory(db, folder_id, target, files, now):
    current = {
        row.filename: row
        for row in db.scalars(current_versions(folder_id, target).with_for_update())
    }
    receipts = {
        (item.filename, item.size, item.sha256): item
        for item in published_uploads(db, folder_id, target, limit=200)
    }
    gone = defaultdict(list)
    added = defaultdict(list)
    for name in current.keys() - files.keys():
        gone[current[name].sha256].append(current[name])
    for name in files.keys() - current.keys():
        if files[name] is not None:
            added[files[name].sha256].append(name)
    for name, row in current.items():
        snapshot = files.get(name)
        if name not in files or (snapshot is not None and row.sha256 != snapshot.sha256):
            row.ended_at = now
    db.flush()

    for name, snapshot in files.items():
        if snapshot is None:
            continue
        receipt = receipts.pop((name, snapshot.size, snapshot.sha256), None)
        prior = current.get(name)
        if prior is not None and prior.ended_at is None:
            if receipt is not None and prior.source == "local":
                prior.source = "web"
                prior.upload_id = receipt.id
                prior.discovered_at = min(receipt.published_at, prior.discovered_at)
            continue
        if prior is None and len(added[snapshot.sha256]) == len(gone[snapshot.sha256]) == 1:
            prior = gone[snapshot.sha256][0]
        db.add(
            DeliveryVersion(
                folder_id=folder_id,
                binding=_binding(target),
                filename=name,
                previous_id=prior.id if prior else None,
                size=snapshot.size,
                sha256=snapshot.sha256,
                source="web" if receipt else "local",
                upload_id=receipt.id if receipt else None,
                discovered_at=min(now, receipt.published_at) if receipt else now,
            )
        )
    for receipt in receipts.values():
        if receipt.filename in files and files[receipt.filename] is None:
            continue
        db.add(
            DeliveryVersion(
                folder_id=folder_id,
                binding=_binding(target),
                filename=receipt.filename,
                size=receipt.size,
                sha256=receipt.sha256,
                source="web",
                upload_id=receipt.id,
                discovered_at=min(now, receipt.published_at),
                ended_at=now,
            )
        )
    db.flush()


def remote_pauses(db, target, peers, threshold):
    return set(
        db.scalars(
            select(ManagedNode.syncthing_device_id)
            .join(Folder, Folder.node_id == ManagedNode.id)
            .where(
                ManagedNode.syncthing_device_id.in_(tuple(peers)),
                ManagedNode.enabled.is_(True),
                ManagedNode.api_status == "ok",
                ManagedNode.last_seen_at >= threshold,
                Folder.present.is_(True),
                Folder.syncthing_folder_id == target.syncthing_folder_id,
                Folder.actual_paused.is_(True),
                Folder.config_observed_at >= threshold,
                Folder.topology_observed_at >= Folder.config_observed_at,
                Folder.topology_device_ids.any(target.device_id),
            )
        )
    )


def record_observations(db, versions, states, proofs, now):
    parties = _parties(db, versions)
    for version in versions:
        existing = {device.device_id: device for device in parties[version.id]}
        proof = proofs.get(version.id)
        if proof is not None:
            version.checked_at = proof[1]
        for device_id in existing.keys() | states.keys():
            row = existing.get(device_id)
            state = states.get(device_id, "stale")
            if (
                state == "waiting"
                and proof is None
                and row is not None
                and row.state in {"waiting", "available"}
            ):
                continue
            if state == "waiting" and proof is not None and device_id in proof[0]:
                state = "available"
            if row is None:
                row = DeliveryRecipient(version_id=version.id, device_id=device_id)
                db.add(row)
            if row.observed_at is not None and row.observed_at > now:
                continue
            row.state = state
            row.observed_at = now
            if state == "available" and row.confirmed_at is None:
                row.confirmed_at = proof[1]


def history(db, folder_id, target, limit, offset, now, max_age):
    where = (
        DeliveryVersion.folder_id == folder_id,
        DeliveryVersion.binding == _binding(target),
    )
    versions = db.scalars(
        select(DeliveryVersion)
        .where(*where)
        .order_by(DeliveryVersion.discovered_at.desc(), DeliveryVersion.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    parties = _parties(db, versions)
    return DeliveryHistory(
        items=tuple(view(row, parties[row.id], now, max_age) for row in versions),
        limit=limit,
        offset=offset,
        total=db.scalar(select(func.count()).select_from(DeliveryVersion).where(*where)),
    )


def update_policy(db, folder_id, target, version_id, policy, now, max_age):
    row = db.scalar(
        current_versions(folder_id, target)
        .where(DeliveryVersion.id == version_id)
        .with_for_update()
    )
    if row is None:
        raise unavailable()
    parties = _parties(db, [row])[row.id]
    required = set(policy.required_device_ids)
    if not required <= {device.device_id for device in parties}:
        raise AppError(
            422, "unknown_delivery_recipient", "Select devices from the known recipients"
        )
    row.deadline_at = policy.deadline_at
    row.required_evidence = policy.required_evidence
    for device in parties:
        device.required = device.device_id in required
    return view(row, parties, now, max_age)


def view(row, parties, now, max_age: timedelta):
    deadline = row.deadline_at
    supported = row.required_evidence == "syncthing"
    missed = (
        deadline is not None
        and deadline <= now
        and any(
            p.required and (not supported or p.confirmed_at is None or p.confirmed_at > deadline)
            for p in parties
        )
    )
    return DeliveryVersionView(
        id=row.id,
        previous_id=row.previous_id,
        filename=row.filename,
        size=row.size,
        sha256=row.sha256,
        source=row.source,
        discovered_at=row.discovered_at,
        ended_at=row.ended_at,
        deadline_at=deadline,
        deadline_missed=missed,
        required_evidence=row.required_evidence,
        evidence_supported=supported,
        recipients=tuple(
            DeliveryDevice(
                device_id=p.device_id,
                required=p.required,
                observed_at=p.observed_at,
                state="stale"
                if row.ended_at is None and p.observed_at + max_age < now
                else p.state,
                confirmed_at=p.confirmed_at,
                evidence="syncthing" if p.confirmed_at else None,
            )
            for p in parties
        ),
    )
