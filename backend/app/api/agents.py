"""Administrative routes and a separate bearer-authenticated device protocol."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.agents import direct_files, file_checks, local_inventory
from app.agents import files_protocol as direct_wire
from app.agents import inventory_protocol as inventory
from app.agents import protocol as wire
from app.agents import schemas as admin
from app.agents.service import AgentService
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER
from app.api.deliveries import direct_history_router
from app.api.dependencies import Limit, Offset, get_clock, get_session
from app.api.files import direct_router
from app.contracts.dto import Error
from app.contracts.interfaces import Clock

management = APIRouter(prefix="/agents", tags=["Device agents"])
protocol = APIRouter(prefix=wire.PREFIX, tags=["Device agent protocol"])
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


@protocol.post("/claim", operation_id="claim_agent_invitation", status_code=204, responses=ERRORS)
def claim(payload: wire.AgentClaim, service: Service) -> None:
    service.claim(payload)


@protocol.get(
    "/session",
    operation_id="get_agent_session",
    responses=ERRORS,
    response_model_exclude_defaults=True,
)
def session(service: Service, credentials: Credentials) -> wire.AgentSession:
    return service.session(credential(credentials))


@protocol.post("/heartbeat", operation_id="report_agent_observation", responses=ERRORS)
def heartbeat(
    payload: wire.AgentHeartbeat, service: Service, credentials: Credentials
) -> wire.AgentOffer:
    return service.heartbeat(credential(credentials), payload)


@protocol.post("/commands/{command_id}/start", operation_id="start_agent_command", responses=ERRORS)
def start(
    command_id: UUID, payload: wire.AgentIdentity, service: Service, credentials: Credentials
) -> wire.AgentLease:
    return service.start(credential(credentials), command_id, payload.device_id)


@protocol.post(
    "/commands/{command_id}/receipt",
    operation_id="report_agent_command",
    status_code=204,
    responses=ERRORS,
)
def receipt(
    command_id: UUID, payload: wire.AgentReceipt, service: Service, credentials: Credentials
) -> None:
    service.receipt(credential(credentials), command_id, payload)


@protocol.post("/files/authorize", operation_id="authorize_direct_transfer", responses=ERRORS)
def authorize_transfer(
    payload: direct_wire.TransferUse, service: Service, credentials: Credentials
) -> direct_wire.TransferPlan:
    return direct_files.authorize(service, credential(credentials), payload)[2]


@protocol.post(
    "/files/finish", operation_id="finish_direct_upload", status_code=204, responses=ERRORS
)
def finish_transfer(
    payload: direct_wire.TransferUse, service: Service, credentials: Credentials
) -> None:
    direct_files.finish(service, credential(credentials), payload)
    service.db.commit()


@protocol.post("/files/checks", operation_id="offer_file_checks", responses=ERRORS)
def file_check_batch(
    request: Request, service: Service, credentials: Credentials
) -> tuple[direct_wire.VerificationPlan, ...]:
    plans = file_checks.offer(service, credential(credentials), request.app.state.settings)
    service.db.commit()
    return plans


@protocol.post(
    "/files/checks/receipt", operation_id="report_file_check", status_code=204, responses=ERRORS
)
def file_check_receipt(
    request: Request,
    payload: direct_wire.VerificationReceipt,
    service: Service,
    credentials: Credentials,
) -> None:
    file_checks.receipt(service, credential(credentials), request.app.state.settings, payload)
    service.db.commit()


@protocol.post("/files/inventory", operation_id="offer_directory_scans", responses=ERRORS)
def inventory_plans(
    request: inventory.InventoryRequest, service: Service, credentials: Credentials
) -> tuple[inventory.InventoryPlan, ...]:
    plans = local_inventory.offer(service, credential(credentials), request)
    service.db.commit()
    return plans


@protocol.post(
    "/files/inventory/report",
    operation_id="report_directory_scan",
    status_code=204,
    responses=ERRORS,
)
def inventory_report(
    report: inventory.InventoryReport, service: Service, credentials: Credentials
) -> None:
    local_inventory.report(service, credential(credentials), report)
    service.db.commit()


device = APIRouter()
device.include_router(protocol)
device.include_router(direct_router)
device.include_router(direct_history_router)
