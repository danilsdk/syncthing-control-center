"""Copy a rule once, in the same folder transaction that creates the version."""

from datetime import timedelta

from app.contracts.dto import DirectControlRule
from app.contracts.errors import AppError
from app.delivery import revisions
from app.models import DeliveryRecipient, DirectGoalRule
from sqlalchemy import select


def latest(db, mode):
    return db.scalar(
        select(DirectGoalRule)
        .where(DirectGoalRule.folder_id == mode.folder_id)
        .order_by(DirectGoalRule.revision.desc())
        .limit(1)
    )


def current(db, mode):
    rule = latest(db, mode)
    active = rule and rule.storage_revision == mode.revision
    return DirectControlRule(
        revision=rule.revision if rule else 0,
        storage_revision=mode.revision,
        required_device_ids=tuple(rule.required_device_ids) if active else (),
        minutes=rule.minutes if active else None,
    )


def save(db, mode, devices, rule, author_id, now):
    previous = current(db, mode)
    if rule.revision != previous.revision or rule.storage_revision != mode.revision:
        raise AppError(409, "delivery_rule_changed", "Reload the current storage and rule")
    allowed = {
        agent.device_id
        for agent in devices
        if agent.revoked_at is None and agent.confirmed_at is not None and agent.node_id is not None
    }
    if not set(rule.required_device_ids) <= allowed:
        raise AppError(
            422, "unknown_delivery_recipient", "Select registered members of this folder"
        )
    if previous.minutes == rule.minutes and set(previous.required_device_ids) == set(
        rule.required_device_ids
    ):
        return previous
    revision = previous.revision + 1
    db.add(
        DirectGoalRule(
            folder_id=mode.folder_id,
            revision=revision,
            storage_revision=mode.revision,
            required_device_ids=list(rule.required_device_ids),
            minutes=rule.minutes,
            author_id=author_id,
            created_at=now,
        )
    )
    db.flush()
    return rule.model_copy(update={"revision": revision})


def publication_rule(db, mode):
    rule = latest(db, mode)
    if rule and rule.storage_revision == mode.revision and rule.required_device_ids:
        return rule
    return None


def publish(db, row, devices, rule):
    if rule:
        row.goal_revision = rule.revision
        if rule.minutes is not None:
            row.deadline_at = row.discovered_at + timedelta(minutes=rule.minutes)
    db.add(row)
    db.flush()
    required = rule.required_device_ids if rule else ()
    if rule:
        revisions.assign(
            db, row, required, rule.author_id, row.discovered_at, rule_revision=rule.revision
        )
    for device in devices:
        db.add(
            DeliveryRecipient(
                version_id=row.id,
                device_id=device.device_id,
                required=device.device_id in required,
                state="waiting",
                observed_at=row.discovered_at,
            )
        )
