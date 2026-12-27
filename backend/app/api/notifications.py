"""Manage per-folder settings and monitor the opt-in test notification."""

from uuid import UUID

from fastapi import APIRouter, Request
from sqlalchemy.dialects.postgresql import insert

from app.access.service import hidden_folder
from app.analytics.alerts.service import FolderAlerts, read_folder
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER
from app.api.dependencies import scoped_folder
from app.contracts import dto
from app.contracts.errors import AppError
from app.models import Folder, NotificationDelivery, NotificationPreference
from app.notifications.queue import cancel_pending, enqueue

router = APIRouter(prefix="/notifications", tags=["notifications"])
ERRORS = {code: {"model": dto.Error} for code in (401, 403, 404, 422, 503)}
MUTATION = {"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]}


def _recipient(request, db, folder_id):
    if db.get(Folder, folder_id) is None:
        raise hidden_folder()
    return request.state.user_session.user.id


@router.get(
    "/{folder_id}/alerts",
    response_model=FolderAlerts,
    operation_id="get_notification_alerts",
    responses=ERRORS,
)
def notification_alerts(request: Request, folder_id: UUID):
    """Current delivery issues and the caller's journal, without peer identities."""
    with scoped_folder(request, folder_id, "notification_alerts", "view_status") as db:
        user_id = _recipient(request, db, folder_id)
        state = request.app.state
        return read_folder(
            db, state.settings, folder_id, user_id, state.clock.now_utc(), include_devices=False
        )


@router.get(
    "/{folder_id}/settings",
    response_model=dto.NotificationSettings,
    operation_id="get_notification_settings",
    responses=ERRORS,
)
def read_settings(request: Request, folder_id: UUID):
    with scoped_folder(request, folder_id, "notification_settings", "view_status") as db:
        user_id = _recipient(request, db, folder_id)
        row = db.get(NotificationPreference, (user_id, folder_id))
        if row is None:
            return dto.NotificationSettings()
        return dto.NotificationSettings.model_validate(row, from_attributes=True)


@router.put(
    "/{folder_id}/settings",
    response_model=dto.NotificationSettings,
    operation_id="set_notification_settings",
    responses=ERRORS,
    openapi_extra=MUTATION,
)
def change_settings(request: Request, folder_id: UUID, settings: dto.NotificationSettings):
    with scoped_folder(request, folder_id, "notification_configure", "view_status") as db:
        user_id = _recipient(request, db, folder_id)
        fields = settings.model_dump()
        db.execute(
            insert(NotificationPreference)
            .values(user_id=user_id, folder_id=folder_id, **fields)
            .on_conflict_do_update(index_elements=["user_id", "folder_id"], set_=fields)
        )
        if not settings.enabled:
            cancel_pending(db, user_id, request.app.state.clock.now_utc(), folder_id)
    return settings


@router.post(
    "/{folder_id}/test",
    response_model=dto.NotificationReceipt,
    status_code=202,
    operation_id="enqueue_test_notification",
    responses=ERRORS | {409: {"model": dto.Error}},
    openapi_extra=MUTATION,
)
def test_notification(request: Request, folder_id: UUID, payload: dto.NotificationTest):
    with scoped_folder(request, folder_id, "notification_test", "view_status") as db:
        state = request.app.state
        delivery = enqueue(
            db,
            user_id=_recipient(request, db, folder_id),
            folder_id=folder_id,
            kind="test",
            event_id=payload.event_id,
            now=state.clock.now_utc(),
            operators_enabled=state.auth.operators_enabled,
        )
        if delivery is None:
            raise AppError(409, "notification_disabled", "Folder notifications are disabled")
        return dto.NotificationReceipt.model_validate(delivery, from_attributes=True)


@router.get(
    "/{folder_id}/deliveries/{delivery_id}",
    response_model=dto.NotificationReceipt,
    operation_id="get_notification_delivery",
    responses=ERRORS,
)
def receipt(request: Request, folder_id: UUID, delivery_id: UUID):
    with scoped_folder(request, folder_id, "notification_receipt", "view_status") as db:
        user_id = _recipient(request, db, folder_id)
        row = db.get(NotificationDelivery, delivery_id)
        if row is None or row.user_id != user_id or row.folder_id != folder_id:
            raise AppError(404, "not_found", "Notification was not found")
        return dto.NotificationReceipt.model_validate(row, from_attributes=True)
