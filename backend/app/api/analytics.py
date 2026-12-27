"""Analytics router included under the shared administrator dependency."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import StrictBool
from sqlalchemy.orm import Session

from app.access.service import hidden_folder
from app.analytics.alerts.observer import alert_lifespan
from app.analytics.alerts.service import OwnerAlerts, read_folder
from app.analytics.summary import AnalyticsFilter, summarize
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER
from app.api.dependencies import get_session
from app.contracts import dto
from app.contracts.errors import AppError
from app.contracts.types import DTO
from app.models import Folder
from app.notifications.queue import lock_preference

router = APIRouter(tags=["analytics"], lifespan=alert_lifespan)


@router.get(
    "/analytics/summary",
    response_model=dto.Analytics,
    operation_id="analytics_summary",
    responses={code: {"model": dto.Error} for code in (401, 422, 503)},
)
def analytics_summary(
    filters: Annotated[AnalyticsFilter, Query()],
    session: Annotated[Session, Depends(get_session)],
) -> dto.Analytics:
    return summarize(session, filters)


@router.get(
    "/delivery-alerts/{folder_id}",
    response_model=OwnerAlerts,
    operation_id="folder_delivery_alerts",
    responses={code: {"model": dto.Error} for code in (401, 403, 404, 422, 503)},
)
def folder_delivery_alerts(
    request: Request,
    folder_id: UUID,
    db: Annotated[Session, Depends(get_session)],
) -> OwnerAlerts:
    if db.get(Folder, folder_id) is None:
        raise hidden_folder()
    state = request.app.state
    user = request.state.user_session.user
    report = read_folder(db, state.settings, folder_id, user.id, state.clock.now_utc())
    channel = getattr(state, "desktop_alerts", None)
    if channel is not None:
        return report.model_copy(update={"desktop_enabled": channel.enabled(user.id, folder_id)})
    return report


class DesktopChoice(DTO):
    enabled: StrictBool


class DesktopStatus(DesktopChoice):
    available: StrictBool


@router.get("/delivery-alerts/{folder_id}/desktop", response_model=DesktopStatus)
def desktop_status(request: Request, folder_id: UUID, db: Annotated[Session, Depends(get_session)]):
    if db.get(Folder, folder_id) is None:
        raise hidden_folder()
    channel = getattr(request.app.state, "desktop_alerts", None)
    owner = request.state.user_session.user.id
    return DesktopStatus(
        available=channel is not None,
        enabled=channel is not None and channel.enabled(owner, folder_id),
    )


@router.put(
    "/delivery-alerts/{folder_id}/desktop",
    response_model=DesktopStatus,
    openapi_extra={"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]},
)
def configure_desktop(
    request: Request,
    folder_id: UUID,
    choice: DesktopChoice,
    db: Annotated[Session, Depends(get_session)],
):
    if db.get(Folder, folder_id) is None:
        raise hidden_folder()
    state = request.app.state
    channel = getattr(state, "desktop_alerts", None)
    if channel is None:
        raise AppError(409, "desktop_unavailable", "Desktop notifications are unavailable")
    owner = request.state.user_session.user.id
    preference = lock_preference(db, owner, folder_id)
    if choice.enabled and (preference is None or not preference.enabled):
        raise AppError(409, "notification_disabled", "Folder notifications are disabled")
    try:
        channel.configure(owner, folder_id, choice.enabled, state.clock.now_utc())
    except OSError:
        raise AppError(503, "desktop_unavailable", "Could not save desktop settings") from None
    return desktop_status(request, folder_id, db)
