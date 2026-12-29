"""Periodic detection from the delivery ledger, independent of browser and webhook."""

import asyncio
import logging
from contextlib import asynccontextmanager
from threading import Event

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.contracts.locks import AdvisoryLocks, LockBusy, LockLost
from app.db import DatabaseNotReady
from app.models import NotificationPreference

from .service import reconcile_folder

logger = logging.getLogger(__name__)


def observe_once(state, stop: Event) -> None:
    """Re-read subscriptions on every pass, including folders added since startup."""
    locks = AdvisoryLocks(state.database.engine)
    with state.database.session() as db:
        folders = db.scalars(
            select(NotificationPreference.folder_id)
            .where(NotificationPreference.enabled)
            .distinct()
            .order_by(NotificationPreference.folder_id)
        ).all()
    for folder_id in folders:
        if stop.is_set():
            return
        try:
            with locks.folder(folder_id, timeout_seconds=0) as lease, lease.session() as db:
                reconcile_folder(
                    db,
                    state.settings,
                    folder_id,
                    state.settings.file_targets.get(folder_id),
                    state.clock.now_utc(),
                    operators_enabled=state.auth.operators_enabled,
                )
                db.commit()
        except LockBusy:
            continue
        except (DatabaseNotReady, LockLost, SQLAlchemyError):
            logger.warning("Delivery alert observation deferred")


def observe(state, stop: Event) -> None:
    desktop = getattr(state, "desktop_alerts", None)
    interval = state.settings.observation_interval_seconds
    if desktop is not None:
        interval = min(5, interval)
    while not stop.is_set():
        try:
            observe_once(state, stop)
            if desktop is not None and not stop.is_set():
                desktop.dispatch(state, stop)
        except (DatabaseNotReady, SQLAlchemyError):
            logger.warning("Delivery alert pass deferred")
        stop.wait(interval)


@asynccontextmanager
async def alert_lifespan(app):
    state = app.state
    if getattr(state.database, "engine", None) is None:
        yield
        return
    stop = Event()
    observer = asyncio.create_task(asyncio.to_thread(observe, state, stop))
    try:
        yield
    finally:
        stop.set()
        await observer
