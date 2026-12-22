"""Analytics router included under the shared administrator dependency."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.access.service import hidden_folder
from app.analytics.alerts.observer import alert_lifespan
from app.analytics.alerts.service import FolderAlerts, read_folder
from app.analytics.summary import AnalyticsFilter, summarize
from app.api.dependencies import get_session
from app.contracts import dto
from app.models import Folder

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
    response_model=FolderAlerts,
    operation_id="folder_delivery_alerts",
    responses={code: {"model": dto.Error} for code in (401, 403, 404, 422, 503)},
)
def folder_delivery_alerts(
    request: Request,
    folder_id: UUID,
    db: Annotated[Session, Depends(get_session)],
) -> FolderAlerts:
    if db.get(Folder, folder_id) is None:
        raise hidden_folder()
    state = request.app.state
    user = request.state.user_session.user
    return read_folder(db, state.settings, folder_id, user.id, state.clock.now_utc())
