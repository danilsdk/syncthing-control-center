"""Administrative routes and a separate bearer-authenticated device protocol."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.agents import protocol as wire
from app.agents import schemas as admin
from app.agents.service import AgentService
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER
from app.api.dependencies import Limit, Offset, get_clock, get_session
from app.contracts.dto import Error
from app.contracts.interfaces import Clock

management = APIRouter(prefix="/agents", tags=["Device agents"])
device = APIRouter(prefix=wire.PREFIX, tags=["Device agent protocol"])
bearer = HTTPBearer(scheme_name="deviceAgent", auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Security(bearer)]
CSRF = {"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]}
ERRORS = {code: {"model": Error} for code in (401, 403, 404, 409, 410, 422, 503)}


def get_service(
    db: Annotated[Session, Depends(get_session)], clock: Annotated[Clock, Depends(get_clock)]
) -> AgentService:
    return AgentService(db, clock)


Service = Annotated[AgentService, Depends(get_service)]


@management.get("", operation_id="list_device_agents", responses=ERRORS)
def agents(service: Service, limit: Limit = 50, offset: Offset = 0) -> admin.AgentStatusPage:
    return service.list_agents(limit, offset)


@management.post(
    "", operation_id="invite_device_agent", status_code=201, responses=ERRORS, openapi_extra=CSRF
)
def invite(payload: admin.AgentInvitationRequest, service: Service) -> admin.AgentInvitation:
    return service.invite(payload)


@management.get("/{agent_id}", operation_id="get_device_agent", responses=ERRORS)
def agent(agent_id: UUID, service: Service) -> admin.AgentStatus:
    return service.status(agent_id)


@management.post(
    "/{agent_id}/confirm", operation_id="confirm_device_agent", responses=ERRORS, openapi_extra=CSRF
)
def confirm(agent_id: UUID, payload: admin.AgentApproval, service: Service) -> admin.AgentStatus:
    return service.confirm(agent_id, payload)


@management.post(
    "/{agent_id}/revoke", operation_id="revoke_device_agent", responses=ERRORS, openapi_extra=CSRF
)
def revoke(agent_id: UUID, service: Service) -> admin.AgentStatus:
    return service.revoke(agent_id)


@management.post(
    "/{agent_id}/commands",
    operation_id="queue_device_agent_command",
    status_code=202,
    responses=ERRORS,
    openapi_extra=CSRF,
)
def queue(
    agent_id: UUID, payload: wire.AgentPauseRequest, service: Service
) -> admin.AgentCommandStatus:
    return service.queue(agent_id, payload)


@management.get(
    "/{agent_id}/commands/{command_id}", operation_id="get_device_agent_command", responses=ERRORS
)
def command(agent_id: UUID, command_id: UUID, service: Service) -> admin.AgentCommandStatus:
    return service.command(agent_id, command_id)


def credential(credentials: HTTPAuthorizationCredentials | None) -> str:
    return credentials.credentials if credentials is not None else ""


@device.post("/claim", operation_id="claim_agent_invitation", status_code=204, responses=ERRORS)
def claim(payload: wire.AgentClaim, service: Service) -> None:
    service.claim(payload)


@device.get("/session", operation_id="get_agent_session", responses=ERRORS)
def session(service: Service, credentials: Credentials) -> wire.AgentSession:
    return service.session(credential(credentials))


@device.post("/heartbeat", operation_id="report_agent_observation", responses=ERRORS)
def heartbeat(
    payload: wire.AgentHeartbeat, service: Service, credentials: Credentials
) -> wire.AgentOffer:
    return service.heartbeat(credential(credentials), payload)


@device.post("/commands/{command_id}/start", operation_id="start_agent_command", responses=ERRORS)
def start(
    command_id: UUID, payload: wire.AgentIdentity, service: Service, credentials: Credentials
) -> wire.AgentLease:
    return service.start(credential(credentials), command_id, payload.device_id)


@device.post(
    "/commands/{command_id}/receipt",
    operation_id="report_agent_command",
    status_code=204,
    responses=ERRORS,
)
def receipt(
    command_id: UUID, payload: wire.AgentReceipt, service: Service, credentials: Credentials
) -> None:
    service.receipt(credential(credentials), command_id, payload)
