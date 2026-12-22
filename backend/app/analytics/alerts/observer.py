"""Periodic detection from the delivery ledger, independent of browser and webhook."""

import asyncio
import logging
from contextlib import asynccontextmanager
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from app.contracts.locks import AdvisoryLocks, LockBusy, LockLost
from app.db import DatabaseNotReady

from .service import reconcile_folder

logger = logging.getLogger(__name__)


def _observe(state, stop: Event) -> None:
    locks = AdvisoryLocks(state.database.engine)
    while not stop.is_set():
        for folder_id, target in state.settings.file_targets.items():
            if stop.is_set():
                break
            try:
                with locks.folder(folder_id, timeout_seconds=0) as lease, lease.session() as db:
                    reconcile_folder(
                        db,
                        state.settings,
                        folder_id,
                        target,
                        state.clock.now_utc(),
                        operators_enabled=state.auth.operators_enabled,
                    )
                    db.commit()
            except LockBusy:
                continue
            except (DatabaseNotReady, LockLost, SQLAlchemyError):
                logger.warning("Delivery alert observation deferred")
        stop.wait(state.settings.observation_interval_seconds)


@asynccontextmanager
async def alert_lifespan(app):
    state = app.state
    if not state.settings.file_targets or state.database.engine is None:
        yield
        return
    stop = Event()
    observer = asyncio.create_task(asyncio.to_thread(_observe, state, stop))
    try:
        yield
    finally:
        stop.set()
        await observer
