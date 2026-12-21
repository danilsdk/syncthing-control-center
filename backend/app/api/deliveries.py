"""Authenticated delivery history and observation goals for one approved copy."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request

from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER
from app.contracts.dto import DeliveryHistory, DeliveryPolicy, DeliveryVersionView, Error
from app.contracts.errors import AppError
from app.delivery import store

router = APIRouter(prefix="/deliveries", tags=["deliveries"])
READ_ERRORS = {code: {"model": Error} for code in (401, 404, 422, 503)}


def database(request):
    db = request.app.state.database
    if db.engine is None:
        raise AppError(503, "service_unavailable", "Database is unavailable")
    return db


def _context(request, folder_id, db):
    state = request.app.state
    target = state.settings.file_targets.get(folder_id)
    if target is None or store.target_node(db, folder_id, target) is None:
        raise store.unavailable()
    max_age = timedelta(
        seconds=max(
            state.settings.stale_after_seconds, 4 * state.settings.observation_interval_seconds
        )
    )
    return target, state.clock.now_utc(), max_age


@router.get(
    "/{folder_id}",
    response_model=DeliveryHistory,
    operation_id="delivery_history",
    responses=READ_ERRORS,
)
def history(
    request: Request,
    folder_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
):
    with database(request).session() as db:
        target, now, max_age = _context(request, folder_id, db)
        return store.history(db, folder_id, target, limit, offset, now, max_age)


@router.patch(
    "/{folder_id}/{version_id}",
    response_model=DeliveryVersionView,
    operation_id="delivery_policy",
    responses=READ_ERRORS | {403: {"model": Error}},
    openapi_extra={"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]},
)
def update(request: Request, folder_id: UUID, version_id: UUID, policy: DeliveryPolicy):
    with database(request).session() as db:
        target, now, max_age = _context(request, folder_id, db)
        result = store.update_policy(db, folder_id, target, version_id, policy, now, max_age)
        db.commit()
        return result
