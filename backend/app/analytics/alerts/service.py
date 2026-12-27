"""Read delivery diagnostics and write lifecycle notices through the A17 outbox."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, aliased, load_only

from app.contracts.dto import (
    DeliveryOriginalResult,
    NotificationReceipt,
    NotificationSettings,
    RuleFields,
)
from app.contracts.types import DTO, UtcDateTime, mask_to_days, time_to_hhmm
from app.delivery import revisions, store
from app.file_gateway.service import _binding
from app.models import (
    AppUser,
    CommandExecution,
    DeliveryRecipient,
    DeliveryVersion,
    DirectFolder,
    Folder,
    ManagedNode,
    NotificationDelivery,
    NotificationPreference,
    SyncRule,
)
from app.notifications.queue import enqueue, lock_preference
from app.registry.permissions import account_for_access, has_access
from app.scheduling.engine import calculate_desired_paused

from . import devices
from .diagnosis import Diagnosis, Reason, State, diagnose, event_id


class Alert(DTO):
    id: UUID
    device_id: str | None
    device_name: str | None
    state: State
    reason: Reason
    elapsed_seconds: int | None
    deadline_at: UtcDateTime | None


class FolderAlerts(DTO):
    folder_id: UUID
    items: tuple[Alert, ...]
    journal: tuple[NotificationReceipt, ...]


class OwnerAlert(Alert):
    detail: devices.Detail | None
    version_id: UUID | None
    original_result: DeliveryOriginalResult | None
    overdue: bool


class OwnerAlerts(FolderAlerts):
    items: tuple[OwnerAlert, ...]
    desktop_enabled: bool | None = None


@dataclass(frozen=True)
class Observation:
    id: UUID
    device_id: str
    device_name: str | None
    discovered_at: datetime
    deadline_at: datetime | None
    reason: Reason | None
    version: DeliveryVersion | None = None
    detail: devices.Detail | None = None
    overdue: bool = False

    def assess(self, now: datetime, delay_seconds: int) -> Diagnosis | None:
        if self.reason is None:
            return None
        if self.overdue:
            elapsed = max(0, int((now - self.discovered_at).total_seconds()))
            return Diagnosis(self.reason, "delayed", elapsed)
        return diagnose(
            reason=self.reason,
            discovered_at=self.discovered_at,
            deadline_at=self.deadline_at,
            now=now,
            delay_seconds=delay_seconds,
        )


def _scheduled_pauses(db: Session, copy_ids: set[UUID], now: datetime) -> set[UUID]:
    overrides = aliased(CommandExecution)
    actor_active = (
        select(AppUser.id)
        .where(AppUser.id == overrides.requested_by, AppUser.is_active.is_(True))
        .exists()
    )
    planned = set()
    for rule in db.scalars(
        select(SyncRule).where(
            SyncRule.folder_id.in_(copy_ids),
            SyncRule.enabled.is_(True),
            ~select(overrides.id)
            .where(
                overrides.folder_id == SyncRule.folder_id,
                overrides.manual_rule_id == SyncRule.id,
                overrides.manual_rule_version == SyncRule.version - 1,
                overrides.manual_mode == "override",
                overrides.created_at <= now,
                overrides.override_expires_at > now,
                actor_active,
            )
            .exists(),
        )
    ):
        fields = RuleFields(
            timezone=rule.timezone,
            days_of_week=mask_to_days(rule.days_mask),
            start_time=time_to_hhmm(rule.start_time),
            end_time=time_to_hhmm(rule.end_time),
            enabled=True,
        )
        if calculate_desired_paused(fields, now):
            planned.add(rule.folder_id)
    return planned


def _current(db, folder_id, target):
    return db.scalars(
        store.current_versions(folder_id, target)
        .options(
            load_only(
                DeliveryVersion.id,
                DeliveryVersion.discovered_at,
                DeliveryVersion.deadline_at,
                DeliveryVersion.checked_at,
                DeliveryVersion.required_evidence,
            )
        )
        .order_by(DeliveryVersion.discovered_at, DeliveryVersion.id)
    ).all()


def _observations(db, versions):
    groups = defaultdict(dict)
    for row in db.scalars(
        select(DeliveryRecipient)
        .where(DeliveryRecipient.version_id.in_([version.id for version in versions]))
        .order_by(DeliveryRecipient.device_id)
    ):
        groups[row.version_id][row.device_id] = row
    return groups


def _peers(db, folder_id, target, device_ids, cutoff, now):
    # A same-name folder on another node is relevant only with fresh reciprocal topology.
    anchor = db.get(Folder, folder_id)
    source_name = db.scalar(
        select(ManagedNode.display_name).where(ManagedNode.id == anchor.node_id)
    )
    members = (
        set(anchor.topology_device_ids or ())
        if anchor.topology_observed_at and cutoff <= anchor.topology_observed_at <= now
        else set()
    )
    copies = defaultdict(list)
    for folder, node in db.execute(
        select(Folder, ManagedNode)
        .join(ManagedNode, ManagedNode.id == Folder.node_id)
        .where(
            ManagedNode.syncthing_device_id.in_(device_ids & members - {target.device_id}),
            ManagedNode.enabled.is_(True),
            Folder.present.is_(True),
            Folder.syncthing_folder_id == target.syncthing_folder_id,
            Folder.topology_device_ids.any(target.device_id),
            Folder.topology_observed_at.between(cutoff, now),
        )
    ):
        copies[node.syncthing_device_id].append((folder.id, node.display_name))
    unique = {device: matches[0] for device, matches in copies.items() if len(matches) == 1}
    unique[target.device_id] = (folder_id, source_name)
    return unique


def _state(row, cutoff, now):
    if row is None or not cutoff <= row.observed_at <= now:
        return "stale"
    return row.state


def _reason(version, recipient, source_state, scheduled, cutoff, now) -> Reason:
    if recipient.required and version.required_evidence != "syncthing":
        return "evidence_unavailable"
    if source_state == "offline":
        return "source_offline"
    if source_state == "paused":
        return "scheduled_pause" if scheduled[0] else "paused"
    state = _state(recipient, cutoff, now)
    if state == "paused":
        return "scheduled_pause" if scheduled[1] else "paused"
    if state == "offline":
        return "offline"
    if state == "waiting" and version.checked_at and cutoff <= version.checked_at <= now:
        return "waiting"
    return "unknown"


def _diagnoses(db, folder_id, target, now, max_age):
    versions = _current(db, folder_id, target)
    observations = _observations(db, versions)
    cutoff = now - max_age
    devices = {device for group in observations.values() for device in group}
    peers = _peers(db, folder_id, target, devices, cutoff, now)
    planned = _scheduled_pauses(db, {copy_id for copy_id, _ in peers.values()}, now)
    for version in versions:
        group = observations[version.id]
        source_state = _state(group.get(target.device_id), cutoff, now)
        for device_id, recipient in group.items():
            copy_id, name = peers.get(device_id, (None, None))
            confirmed = (
                recipient.confirmed_at
                if (not recipient.required or version.required_evidence == "syncthing")
                and recipient.confirmed_at is not None
                and recipient.confirmed_at <= now
                else None
            )
            reason = (
                None
                if confirmed
                else _reason(
                    version,
                    recipient,
                    source_state,
                    (folder_id in planned, copy_id in planned),
                    cutoff,
                    now,
                )
            )
            yield Observation(
                event_id(version.id, device_id),
                device_id,
                name,
                version.discovered_at,
                version.deadline_at if recipient.required else None,
                reason,
            )
        if not group:
            yield Observation(
                event_id(version.id, target.device_id),
                target.device_id,
                peers[target.device_id][1],
                version.discovered_at,
                None,
                "unknown",
            )


def _direct(db, mode, now):
    for version, recipient, agent, evidence in devices.observations(
        db, mode, now, _scheduled_pauses
    ):
        deadline = version.deadline_at
        first = recipient.bytes_first_verified_at
        if deadline and first and first <= deadline and first <= now:
            deadline = None
        yield Observation(
            id=event_id(version.id, recipient.device_id),
            device_id=recipient.device_id,
            device_name=agent.display_name if agent else None,
            discovered_at=version.discovered_at,
            deadline_at=deadline,
            reason=evidence.reason,
            version=version,
            detail=evidence.detail,
            overdue=deadline is not None and deadline <= now,
        )


def _age(settings):
    return timedelta(
        seconds=max(settings.stale_after_seconds, 4 * settings.observation_interval_seconds)
    )


def _journal(db, user_id, folder_id):
    return db.scalars(
        select(NotificationDelivery)
        .where(
            NotificationDelivery.user_id == user_id,
            NotificationDelivery.folder_id == folder_id,
            NotificationDelivery.kind.in_(("delivery_delayed", "delivery_recovered")),
        )
        .order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())
        .limit(20)
    ).all()


def read_folder(db, settings, folder_id, user_id, now, *, include_devices=True) -> FolderAlerts:
    preference = db.get(NotificationPreference, (user_id, folder_id))
    threshold = preference.delay_seconds if preference else NotificationSettings().delay_seconds
    target = settings.file_targets.get(folder_id)
    mode = db.get(DirectFolder, folder_id)
    if mode and mode.device_only:
        observations = _direct(db, mode, now)
    elif target is not None and store.target_node(db, folder_id, target) is not None:
        observations = _diagnoses(db, folder_id, target, now, _age(settings))
    else:
        observations = [Observation(folder_id, "", None, now, None, "unknown")]
    active = [(o, d) for o in observations if (d := o.assess(now, threshold))]
    versions = {o.version.id: o.version for o, _ in active if o.version and include_devices}
    histories = revisions.histories(db, list(versions.values()), now) if versions else {}
    items = []
    for observation, item in active:
        fields = dict(
            id=observation.id,
            device_id=(observation.device_id or None) if include_devices else None,
            device_name=observation.device_name if include_devices else None,
            state=item.state,
            reason=item.reason,
            elapsed_seconds=item.elapsed_seconds if observation.device_id else None,
            deadline_at=observation.deadline_at,
        )
        if include_devices:
            version_id = observation.version.id if observation.version else None
            fields.update(
                version_id=version_id,
                detail=observation.detail,
                original_result=histories.get(version_id, {}).get("original_result"),
                overdue=observation.overdue,
            )
        items.append(OwnerAlert(**fields) if include_devices else Alert(**fields))
    response = OwnerAlerts if include_devices else FolderAlerts
    return response(
        folder_id=folder_id,
        items=tuple(items),
        journal=tuple(
            NotificationReceipt.model_validate(row, from_attributes=True)
            for row in _journal(db, user_id, folder_id)
        ),
    )


def _recoverable_delays(db, folder_id, target, users, now, current_matches=None):
    recovery = aliased(NotificationDelivery)
    delays = db.scalars(
        select(NotificationDelivery).where(
            NotificationDelivery.folder_id == folder_id,
            NotificationDelivery.user_id.in_(users),
            NotificationDelivery.kind == "delivery_delayed",
            or_(
                NotificationDelivery.state == "pending",
                ~select(recovery.id)
                .where(
                    recovery.folder_id == folder_id,
                    recovery.user_id == NotificationDelivery.user_id,
                    recovery.event_id == NotificationDelivery.event_id,
                    recovery.kind == "delivery_recovered",
                )
                .exists(),
            ),
        )
    ).all()
    result = defaultdict(list)
    if not delays:
        return result

    if current_matches is not None:
        for delay in delays:
            if delay.event_id in current_matches:
                result[delay.user_id].append(delay)
        return result

    delay_event_ids = {delay.event_id for delay in delays}
    oldest = min(delay.created_at for delay in delays)
    # A16's first proof can survive version replacement or a gap in observer runs.
    confirmations = db.execute(
        select(DeliveryVersion.id, DeliveryRecipient.device_id)
        .join(DeliveryRecipient, DeliveryRecipient.version_id == DeliveryVersion.id)
        .where(
            DeliveryVersion.folder_id == folder_id,
            DeliveryVersion.binding == _binding(target),
            or_(DeliveryVersion.ended_at.is_(None), DeliveryVersion.ended_at >= oldest),
            DeliveryRecipient.confirmed_at <= now,
            or_(
                DeliveryRecipient.required.is_(False),
                DeliveryVersion.required_evidence == "syncthing",
            ),
        )
        .execution_options(yield_per=1000)
    )
    confirmed_ids = set()
    for version_id, device_id in confirmations:
        identifier = event_id(version_id, device_id)
        if identifier in delay_event_ids:
            confirmed_ids.add(identifier)
    for delay in delays:
        if delay.event_id in confirmed_ids:
            result[delay.user_id].append(delay)
    return result


def reconcile_folder(db, settings, folder_id, target, now, *, operators_enabled):
    """Run under the existing folder lock. A version/recipient has at most one lifecycle."""
    mode = db.get(DirectFolder, folder_id)
    direct = mode and mode.device_only
    if not direct and (target is None or store.target_node(db, folder_id, target) is None):
        return
    users = db.scalars(
        select(NotificationPreference.user_id)
        .where(NotificationPreference.folder_id == folder_id, NotificationPreference.enabled)
        .order_by(NotificationPreference.user_id)
    ).all()
    if not users:
        return
    if direct:
        observations = list(_direct(db, mode, now))
        matches = {o.id for o in observations if o.reason is None}
    else:
        observations = list(_diagnoses(db, folder_id, target, now, _age(settings)))
        matches = None
    recoveries = _recoverable_delays(db, folder_id, target, users, now, matches)
    if not observations and not recoveries:
        return
    for user_id in users:
        user = account_for_access(db, user_id)
        if not has_access(
            db, user, folder_id, ("view_status",), operators_enabled=operators_enabled
        ):
            continue
        preference = lock_preference(db, user_id, folder_id)
        if preference is None or not preference.enabled:
            continue
        for delay in recoveries.get(user_id, ()):
            recovery = enqueue(
                db,
                user_id=user_id,
                folder_id=folder_id,
                kind="delivery_recovered",
                event_id=delay.event_id,
                now=now,
                operators_enabled=operators_enabled,
            )
            if recovery is not None:
                # The dispatcher's row lock serializes this with any send in progress.
                db.execute(
                    update(NotificationDelivery)
                    .where(
                        NotificationDelivery.id == delay.id,
                        NotificationDelivery.state == "pending",
                    )
                    .values(state="cancelled", finished_at=now)
                )

        due_ids = []
        for observation in observations:
            result = observation.assess(now, preference.delay_seconds)
            if result and result.state == "delayed":
                due_ids.append(observation.id)
        if not due_ids:
            continue
        existing_ids = set(
            db.scalars(
                select(NotificationDelivery.event_id).where(
                    NotificationDelivery.user_id == user_id,
                    NotificationDelivery.folder_id == folder_id,
                    NotificationDelivery.kind == "delivery_delayed",
                    NotificationDelivery.event_id.in_(due_ids),
                )
            )
        )
        for identifier in due_ids:
            if identifier in existing_ids:
                continue
            enqueue(
                db,
                user_id=user_id,
                folder_id=folder_id,
                kind="delivery_delayed",
                event_id=identifier,
                now=now,
                operators_enabled=operators_enabled,
            )
