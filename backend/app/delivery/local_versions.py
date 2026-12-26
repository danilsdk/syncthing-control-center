"""Reconcile local snapshots under the same per-folder lock as web publication."""

from collections import defaultdict

from app.agents import direct_files as direct
from app.models import DeliveryRecipient, DeliveryVersion, DirectTransfer
from sqlalchemy import select


def changes(current, snapshots, member_ids, uploading):
    """Absence is authoritative only across complete, fresh inventories of all members."""
    observations = defaultdict(set)
    pending = set()
    for sample in snapshots.values():
        for name, version in sample.files.items():
            if version is None:
                pending.add(name)
            else:
                observations[name].add(tuple(version))
    ready = set(snapshots) == member_ids and all(
        sample.status in {"complete", "settling"} for sample in snapshots.values()
    )
    removed = {}
    added = {}
    for name in (current.keys() | observations.keys()) - uploading - pending:
        before = current.get(name)
        versions = observations.get(name, set())
        if before is not None:
            if not ready or any(
                sample.observed_at < before.discovered_at for sample in snapshots.values()
            ):
                continue
            if not versions:
                removed[name] = before
                continue
        if len(versions) != 1:
            continue
        (version,) = versions
        if before and version == (before.size, before.sha256):
            continue
        if before:
            removed[name] = before
        added[name] = version
    return removed, added


def _invalidate(db, current, agent, report, now):
    # A late check issued before a mismatch must not resurrect stale evidence.
    ids = [
        v.id
        for v in current.values()
        if v.discovered_at <= report.observed_at
        and report.files.get(v.filename) != [v.size, v.sha256]
    ]
    if not ids:
        return
    for copy in db.scalars(
        select(DeliveryRecipient)
        .where(
            DeliveryRecipient.version_id.in_(ids),
            DeliveryRecipient.device_id == agent.device_id,
        )
        .with_for_update()
    ):
        copy.bytes_check_id = copy.bytes_lease_until = None
        if copy.bytes_result == "match":
            copy.bytes_result = "unavailable"
            copy.bytes_checked_at = now


def reconcile(db, mode, devices, snapshots, agent, report, now):
    binding = direct.direct_binding(mode)
    current = {
        v.filename: v
        for v in db.scalars(
            select(DeliveryVersion)
            .where(
                DeliveryVersion.folder_id == mode.folder_id,
                DeliveryVersion.binding == binding,
                DeliveryVersion.ended_at.is_(None),
            )
            .with_for_update()
        )
    }
    _invalidate(db, current, agent, report, now)
    # A web PUT may be on disk before /finish commits. Its ticket owns the name.
    uploading = set(
        db.scalars(
            select(DirectTransfer.filename).where(
                DirectTransfer.folder_id == mode.folder_id,
                DirectTransfer.method == "PUT",
                DirectTransfer.revision == mode.revision,
                DirectTransfer.expires_at > now,
                ~select(DeliveryVersion.id)
                .where(DeliveryVersion.id == DirectTransfer.version_id)
                .exists(),
            )
        )
    )
    removed, added = changes(current, snapshots, set(direct.members(mode)), uploading)
    old_names, new_names = defaultdict(list), defaultdict(list)
    for name, previous in removed.items():
        previous.ended_at = now
        if name not in added:
            old_names[(previous.size, previous.sha256)].append(previous)
    for name, version in added.items():
        if name not in removed:
            new_names[version].append(name)
    db.flush()
    for name, version in sorted(added.items()):
        prior = removed.get(name)
        # A digest alone cannot distinguish multiple equal files.
        if not prior and len(old_names[version]) == len(new_names[version]) == 1:
            prior = old_names[version][0]
        size, digest = version
        row = DeliveryVersion(
            folder_id=mode.folder_id,
            binding=binding,
            filename=name,
            size=size,
            sha256=digest,
            previous_id=prior.id if prior else None,
            source="local",
            discovered_at=now,
            device_only=True,
            required_evidence="device_bytes",
        )
        db.add(row)
        db.flush()
        for device in devices:
            db.add(
                DeliveryRecipient(
                    version_id=row.id, device_id=device.device_id, state="waiting", observed_at=now
                )
            )
