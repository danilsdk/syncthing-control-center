"""Transactional notification outbox. Detection of delivery incidents belongs to B16."""

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.models import NotificationDelivery, NotificationPreference
from app.registry.permissions import account_for_access, has_access


def cancel_pending(db, user_id, now, folder_id=None):
    query = update(NotificationDelivery).where(
        NotificationDelivery.user_id == user_id, NotificationDelivery.state == "pending"
    )
    if folder_id is not None:
        query = query.where(NotificationDelivery.folder_id == folder_id)
    db.execute(query.values(state="cancelled", finished_at=now))


def lock_preference(db, user_id, folder_id):
    return db.scalar(
        select(NotificationPreference)
        .where(
            NotificationPreference.user_id == user_id,
            NotificationPreference.folder_id == folder_id,
        )
        .with_for_update(read=True)
    )


def enqueue(db, *, user_id, folder_id, kind, event_id, now, operators_enabled):
    """Enqueue for a currently entitled, opted-in recipient in the caller's transaction."""
    user = account_for_access(db, user_id)
    if not has_access(db, user, folder_id, ("view_status",), operators_enabled=operators_enabled):
        return None
    preference = lock_preference(db, user_id, folder_id)
    if preference is None or not preference.enabled:
        return None
    statement = insert(NotificationDelivery).values(
        user_id=user_id,
        folder_id=folder_id,
        kind=kind,
        event_id=event_id,
        state="pending",
        attempts=0,
        created_at=now,
        next_attempt_at=now,
    )
    db.execute(
        statement.on_conflict_do_nothing(
            index_elements=["user_id", "folder_id", "kind", "event_id"]
        )
    )
    return db.scalar(
        select(NotificationDelivery).where(
            NotificationDelivery.user_id == user_id,
            NotificationDelivery.folder_id == folder_id,
            NotificationDelivery.kind == kind,
            NotificationDelivery.event_id == event_id,
        )
    )


def dispatch_due(database, clock, send, *, operators_enabled, limit=5):
    now = clock.now_utc()
    with database.session() as db:
        candidates = db.execute(
            select(
                NotificationDelivery.id,
                NotificationDelivery.user_id,
                NotificationDelivery.folder_id,
            )
            .where(
                NotificationDelivery.state == "pending", NotificationDelivery.next_attempt_at <= now
            )
            .order_by(NotificationDelivery.next_attempt_at, NotificationDelivery.id)
            .limit(limit)
        ).all()

    for delivery_id, user_id, folder_id in candidates:
        with database.session() as db:
            user = account_for_access(db, user_id)
            authorized = has_access(
                db, user, folder_id, ("view_status",), operators_enabled=operators_enabled
            )
            preference = lock_preference(db, user_id, folder_id) if authorized else None
            delivery = db.scalar(
                select(NotificationDelivery)
                .where(
                    NotificationDelivery.id == delivery_id,
                    NotificationDelivery.state == "pending",
                    NotificationDelivery.next_attempt_at <= now,
                )
                .with_for_update(skip_locked=True)
            )
            if delivery is None:
                continue
            if preference is None or not preference.enabled:
                delivery.state = "cancelled"
            else:
                delivery.attempts += 1
                if send(delivery):
                    delivery.state = "sent"
                elif delivery.attempts >= 8:
                    delivery.state = "failed"
                else:
                    delay = min(30 * 2 ** (delivery.attempts - 1), 3600)
                    delivery.next_attempt_at = clock.now_utc() + timedelta(seconds=delay)
            if delivery.state != "pending":
                delivery.finished_at = clock.now_utc()
            db.commit()
