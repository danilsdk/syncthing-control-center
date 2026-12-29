"""Authenticated delivery history and observation goals for one approved copy."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import and_, or_

from app.agents import direct_files, local_inventory
from app.agents.inventory_protocol import InventoryView
from app.agents.protocol import STALE_SECONDS
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER, require_user
from app.api.dependencies import scoped_folder
from app.contracts.dto import (
    DeliveryHistory,
    DeliveryPolicy,
    DeliveryVersionView,
    DirectControlRule,
    Error,
)
from app.delivery import control, store
from app.file_gateway.mode import lock_mode, require_server_copy
from app.file_gateway.service import _binding
from app.models import DeliveryVersion, DirectFolder

router = APIRouter(prefix="/deliveries", tags=["deliveries"])
READ_ERRORS = {code: {"model": Error} for code in (401, 404, 422, 503)}


def _context(request, folder_id, db):
    require_server_copy(db, folder_id)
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
    with scoped_folder(request, folder_id, "delivery_history", "read_files") as db:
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
    with scoped_folder(request, folder_id, "delivery_policy", "manage_folder", "read_files") as db:
        lock_mode(db, folder_id)
        target, now, max_age = _context(request, folder_id, db)
        return store.update_policy(
            db,
            folder_id,
            target,
            version_id,
            policy,
            now,
            max_age,
            request.state.user_session.user.id,
        )


direct_history_router = APIRouter(
    prefix="/api/direct-files", tags=["Direct files"], dependencies=[Depends(require_user)]
)


@direct_history_router.get(
    "/{folder_id}/control", operation_id="direct_control_rule", responses=READ_ERRORS
)
def get_control(request: Request, folder_id: UUID) -> DirectControlRule:
    with scoped_folder(request, folder_id, "direct_delivery_history", "read_files") as db:
        return control.current(db, direct_files.active_mode(db, folder_id))


@direct_history_router.put(
    "/{folder_id}/control",
    operation_id="save_direct_control_rule",
    responses=READ_ERRORS | {403: {"model": Error}, 409: {"model": Error}},
    openapi_extra={"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]},
)
def save_control(request: Request, folder_id: UUID, rule: DirectControlRule) -> DirectControlRule:
    with scoped_folder(
        request, folder_id, "direct_delivery_policy", "manage_folder", "read_files"
    ) as db:
        lock_mode(db, folder_id)
        mode = direct_files.active_mode(db, folder_id)
        return control.save(
            db,
            mode,
            direct_files.selected_devices(db, mode),
            rule,
            request.state.user_session.user.id,
            request.app.state.clock.now_utc(),
        )


@direct_history_router.get(
    "/{folder_id}/inventory", operation_id="direct_inventory_status", responses=READ_ERRORS
)
def inventory_status(request: Request, folder_id: UUID) -> InventoryView:
    with scoped_folder(request, folder_id, "direct_delivery_history", "read_files") as db:
        return local_inventory.view(db, folder_id, request.app.state.clock.now_utc())


@direct_history_router.get(
    "/{folder_id}/history", operation_id="direct_delivery_history", responses=READ_ERRORS
)
def direct_history(
    request: Request,
    folder_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> DeliveryHistory:
    with scoped_folder(request, folder_id, "direct_delivery_history", "read_files") as db:
        direct_files.folder(db, folder_id)
        mode = db.get(DirectFolder, folder_id)
        target = request.app.state.settings.file_targets.get(folder_id)
        archived_server = (
            and_(DeliveryVersion.binding == _binding(target), DeliveryVersion.ended_at.is_not(None))
            if target is not None
            else False
        )
        return store.history_where(
            db,
            folder_id,
            (or_(DeliveryVersion.device_only.is_(True), archived_server),),
            limit,
            offset,
            request.app.state.clock.now_utc(),
            timedelta(seconds=STALE_SECONDS),
            direct_files.members(mode) if mode and mode.device_only else (),
        )


@direct_history_router.patch(
    "/{folder_id}/versions/{version_id}",
    operation_id="direct_delivery_policy",
    responses=READ_ERRORS | {403: {"model": Error}},
    openapi_extra={"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]},
)
def direct_policy(
    request: Request, folder_id: UUID, version_id: UUID, policy: DeliveryPolicy
) -> DeliveryVersionView:
    with scoped_folder(
        request, folder_id, "direct_delivery_policy", "manage_folder", "read_files"
    ) as db:
        lock_mode(db, folder_id)
        mode = direct_files.active_mode(db, folder_id)
        row = db.get(DeliveryVersion, version_id, with_for_update=True)
        if not direct_files.exact_version(row, mode):
            raise store.unavailable()
        return store.apply_policy(
            db,
            row,
            policy,
            request.app.state.clock.now_utc(),
            timedelta(seconds=STALE_SECONDS),
            request.state.user_session.user.id,
            direct_files.members(mode),
        )
