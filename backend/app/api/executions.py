"""Protected history and manual commands for specific folder copies."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER, require_admin
from app.api.dependencies import get_clock, get_folder_locks, get_session
from app.config import Settings
from app.contracts.dto import (
    Error,
    Execution,
    ExecutionPage,
    ManualPause,
    ManualPauseRequest,
    Resume,
    User,
)
from app.contracts.errors import AppError
from app.contracts.interfaces import Clock
from app.contracts.locks import AdvisoryLocks
from app.contracts.types import ExecutionStatus, UtcDateTime
from app.models import AppUser, CommandExecution, Folder, ManagedNode, SyncRule
from app.reconciliation.agent_route import endpoint
from app.reconciliation.service import execution_to_dto

router = APIRouter(prefix="/executions", tags=["executions"])
SessionDep = Annotated[Session, Depends(get_session)]
LocksDep = Annotated[AdvisoryLocks, Depends(get_folder_locks)]
AdminDep = Annotated[User, Depends(require_admin)]
ClockDep = Annotated[Clock, Depends(get_clock)]
FromParam = Annotated[UtcDateTime | None, Query(alias="from")]


def _not_found(code: str, message: str) -> AppError:
    return AppError(404, code, message)


@router.get("", response_model=ExecutionPage)
def list_executions(
    session: SessionDep,
    from_: FromParam = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    to: UtcDateTime | None = None,
    node_id: UUID | None = None,
    folder_id: UUID | None = None,
    source: Literal["rule", "manual"] | None = None,
    status: ExecutionStatus | None = None,
) -> ExecutionPage:
    filters = []
    if from_ is not None:
        filters.append(CommandExecution.created_at >= from_)
    if to is not None:
        filters.append(CommandExecution.created_at < to)
    if from_ is not None and to is not None and from_ >= to:
        raise AppError(422, "invalid_period", "Execution period must be positive")
    if node_id is not None:
        filters.append(CommandExecution.node_id == node_id)
    if folder_id is not None:
        filters.append(CommandExecution.folder_id == folder_id)
    if source is not None:
        filters.append(CommandExecution.source == source)
    if status is not None:
        filters.append(CommandExecution.status == status)
    # One statement uses one MVCC snapshot, even while the worker adds history.
    # The outer join preserves the total for an empty/beyond-end page too.
    totals = (
        select(func.count().label("total")).select_from(CommandExecution).where(*filters).subquery()
    )
    page = (
        select(CommandExecution)
        .where(*filters)
        .order_by(CommandExecution.created_at.desc(), CommandExecution.id.desc())
        .offset(offset)
        .limit(limit)
        .subquery()
    )
    execution = aliased(CommandExecution, page)
    rows = session.execute(
        select(execution, totals.c.total)
        .select_from(totals.outerjoin(page, true()))
        .order_by(execution.created_at.desc(), execution.id.desc())
    ).all()
    return ExecutionPage(
        items=tuple(execution_to_dto(row) for row, _total in rows if row is not None),
        total=rows[0][1],
        limit=limit,
        offset=offset,
    )


def _find_manual(session: Session, data: ManualPauseRequest, admin_id: UUID):
    row = session.scalar(
        select(CommandExecution).where(
            CommandExecution.requested_by == admin_id,
            CommandExecution.idempotency_key == data.idempotency_key,
        )
    )
    if row is not None and not row.matches_manual(data):
        raise AppError(409, "idempotency_conflict", "Idempotency key belongs to another intent")
    return row


def _advance_manual_rule(session: Session, data: ManualPauseRequest, now: datetime) -> None:
    if data.mode == "set":
        active = session.scalar(
            select(SyncRule.id).where(
                SyncRule.folder_id == data.folder_id, SyncRule.enabled.is_(True)
            )
        )
        if active is not None:
            raise AppError(409, "operation_in_progress", "An active rule controls this folder")
        return
    rule = session.get(SyncRule, data.rule_id)
    if rule is None or rule.folder_id != data.folder_id:
        raise _not_found("rule_not_found", "Rule was not found on this folder")
    if rule.version != data.expected_version:
        raise AppError(409, "version_conflict", "Rule version is stale")
    if not rule.enabled:
        raise AppError(409, "rule_disabled", "Rule is disabled")
    if data.mode == "override" and data.expires_at <= now:
        raise AppError(422, "invalid_expiry", "Override expiry must be in the future")
    if session.scalar(SyncRule.advance_for_manual(data)) is None:
        raise AppError(409, "version_conflict", "Rule changed before the intent was accepted")


def _queue_manual(
    data: ManualPauseRequest,
    response: Response,
    admin: User,
    locks: AdvisoryLocks,
    clock: Clock,
    settings: Settings,
    *,
    legacy: bool = False,
) -> Execution:
    with locks.folder(data.folder_id) as lease:
        with lease.session() as session:
            account = session.get(AppUser, admin.id)
            if account is None or not account.is_active:
                raise AppError(401, "unauthenticated", "Authentication required")
            existing = _find_manual(session, data, admin.id)
            if existing is not None:
                response.status_code = status.HTTP_200_OK
                return execution_to_dto(existing)
            folder = session.get(Folder, data.folder_id)
            if folder is None or not folder.present:
                raise _not_found("folder_not_found", "Folder was not found")
            node = session.get(ManagedNode, folder.node_id)
            if node is None:
                raise _not_found("node_not_found", "Node was not found")
            if not node.enabled:
                raise AppError(409, "node_disabled", "The node is disabled")
            connection = settings.connections.get(node.connection_ref)
            agent = endpoint(session, node, folder, clock) if node.connection_ref is None else None
            if not agent and (connection is None or not connection.allow_commands):
                raise AppError(403, "commands_disabled", "Commands are disabled for this node")
            pending = session.scalar(
                select(CommandExecution.id).where(
                    CommandExecution.folder_id == data.folder_id,
                    CommandExecution.status == ExecutionStatus.PENDING,
                )
            )
            if pending is not None:
                raise AppError(409, "operation_in_progress", "A command is already pending")
            now = clock.now_utc()
            _advance_manual_rule(session, data, now)
            row = CommandExecution.pending_manual(data, node_id=node.id, user_id=admin.id, now=now)
            if agent:
                row.source_session_id = agent.observation["source_session_id"]
            if legacy:
                row.manual_mode = None
            session.add(row)
            try:
                session.flush()
                result = execution_to_dto(row)
                session.commit()
            except IntegrityError as error:
                session.rollback()
                constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
                if constraint != "uq_command_executions_manual_key":
                    raise
                existing = _find_manual(session, data, admin.id)
                if existing is None:
                    raise
                response.status_code = status.HTTP_200_OK
                return execution_to_dto(existing)
            return result


@router.post(
    "/manual",
    operation_id="create_manual_execution",
    openapi_extra={"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]},
    response_model=Execution,
    status_code=status.HTTP_202_ACCEPTED,
    responses={200: {"model": Execution}}
    | {code: {"model": Error} for code in (401, 403, 404, 409, 422, 503)},
)
def request_manual(
    data: ManualPauseRequest,
    request: Request,
    response: Response,
    admin: AdminDep,
    locks: LocksDep,
    clock: ClockDep,
) -> Execution:
    return _queue_manual(data, response, admin, locks, clock, request.app.state.settings)


@router.post("/resume", response_model=Execution, status_code=status.HTTP_202_ACCEPTED)
def resume_folder(
    data: Resume,
    request: Request,
    response: Response,
    admin: AdminDep,
    locks: LocksDep,
    clock: ClockDep,
) -> Execution:
    command = ManualPause(mode="set", desired_paused=False, **data.model_dump())
    return _queue_manual(
        command, response, admin, locks, clock, request.app.state.settings, legacy=True
    ).model_copy(update={"manual_mode": None})


@router.get("/{execution_id}", response_model=Execution)
def read_execution(execution_id: UUID, session: SessionDep) -> Execution:
    row = session.get(CommandExecution, execution_id)
    if row is None:
        raise _not_found("execution_not_found", "Execution was not found")
    return execution_to_dto(row)
