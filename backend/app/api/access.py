"""Scoped folder discovery and administrator-managed operators and grants."""

from contextlib import contextmanager
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.access.service import audit, hidden_folder, record_failure
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER
from app.api.dependencies import Limit, Offset
from app.contracts import dto
from app.contracts.errors import AppError
from app.contracts.types import DTO
from app.models import AccessAudit, AppUser, Folder, FolderGrant, ManagedNode
from app.notifications.queue import cancel_pending
from app.registry.authentication import LocalObserverSessions
from app.registry.security import PasswordHasher

router = APIRouter(prefix="/access", tags=["folder-access"])
local_observers = APIRouter(prefix="/access", tags=["local-observers"])
management = APIRouter(prefix="/access", tags=["folder-access"])
ERRORS = {code: {"model": dto.Error} for code in (401, 403, 404, 422, 503)}
MUTATION = {"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]}
ALL_RIGHTS = dto.FolderPermissions(
    view_status=True, read_files=True, upload_files=True, manage_folder=True
)
NO_RIGHTS = dto.FolderPermissions(
    view_status=False, read_files=False, upload_files=False, manage_folder=False
)


@contextmanager
def _page_session(request):
    with request.app.state.database.session() as db:
        # Page totals and items describe the same snapshot during grant or audit writes.
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        yield db


@router.get(
    "/folders",
    response_model=dto.ScopedFolderPage,
    operation_id="list_scoped_folders",
    responses=ERRORS,
)
def folders(request: Request, limit: Limit = 50, offset: Offset = 0):
    user = request.state.user_session.user
    statement = select(Folder, FolderGrant)
    if user.role != "administrator":
        statement = statement.join(FolderGrant, FolderGrant.folder_id == Folder.id).where(
            FolderGrant.user_id == user.id
        )
    else:
        statement = statement.outerjoin(
            FolderGrant, (FolderGrant.folder_id == Folder.id) & (FolderGrant.user_id == user.id)
        )
    with _page_session(request) as db:
        total = db.scalar(select(func.count()).select_from(statement.subquery()))
        rows = db.execute(statement.order_by(Folder.id).limit(limit).offset(offset))
        items = []
        for folder, grant in rows:
            rights = (
                ALL_RIGHTS
                if grant is None
                else dto.FolderPermissions.model_validate(grant, from_attributes=True)
            )
            items.append(
                dto.ScopedFolder(
                    id=folder.id,
                    node_id=folder.node_id,
                    label=folder.label,
                    present=folder.present if rights.view_status else None,
                    actual_paused=folder.actual_paused if rights.view_status else None,
                    config_observed_at=folder.config_observed_at if rights.view_status else None,
                    runtime_state=folder.runtime_state if rights.view_status else None,
                    runtime_observed_at=folder.runtime_observed_at if rights.view_status else None,
                    permissions=rights,
                )
            )
        return dto.ScopedFolderPage(items=items, total=total, limit=limit, offset=offset)


def _operator(db, user_id, *, lock=False):
    query = select(AppUser).where(AppUser.id == user_id, AppUser.role == "operator")
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise AppError(404, "not_found", "Operator was not found")
    return row


def _check_folder(db, folder_id):
    if db.get(Folder, folder_id) is None:
        raise hidden_folder()


@contextmanager
def _admin_change(request, action, object_id, *, subject_id=None):
    state = request.app.state
    actor = request.state.user_session.user.id
    try:
        with state.database.session() as db:
            yield db
            audit(db, state.clock, actor, action, object_id, subject_id=subject_id)
            db.commit()
    except Exception as error:
        record_failure(
            state.database, state.clock, actor, action, object_id, error, subject_id=subject_id
        )
        raise


@management.get(
    "/operators", response_model=dto.OperatorPage, operation_id="list_operators", responses=ERRORS
)
def operators(request: Request, limit: Limit = 50, offset: Offset = 0):
    base = select(AppUser).where(AppUser.role == "operator")
    with _page_session(request) as db:
        count = db.scalar(select(func.count()).select_from(base.subquery()))
        rows = db.scalars(base.order_by(AppUser.login).limit(limit).offset(offset))
        items = [dto.OperatorAccount.model_validate(row, from_attributes=True) for row in rows]
        return dto.OperatorPage(items=items, total=count, limit=limit, offset=offset)


@management.post(
    "/operators",
    response_model=dto.OperatorAccount,
    status_code=201,
    operation_id="create_operator",
    responses=ERRORS | {409: {"model": dto.Error}},
    openapi_extra=MUTATION,
)
def create_operator(request: Request, payload: dto.OperatorCreate):
    identifier = uuid4()
    with _admin_change(request, "operator_create", identifier) as db:
        password_hash = PasswordHasher().hash(payload.password.get_secret_value())
        query = insert(AppUser).values(
            id=identifier,
            login=payload.login,
            password_hash=password_hash,
            is_active=not getattr(request.app.state, "local_observers", False),
        )
        created = db.scalar(
            query.on_conflict_do_nothing(index_elements=["login"]).returning(AppUser)
        )
        if created is None:
            raise AppError(409, "login_conflict", "Login is already registered")
        return dto.OperatorAccount.model_validate(created, from_attributes=True)


@management.patch(
    "/operators/{user_id}",
    response_model=dto.OperatorAccount,
    operation_id="set_operator_state",
    responses=ERRORS,
    openapi_extra=MUTATION,
)
def change_operator(request: Request, user_id: UUID, payload: dto.OperatorState):
    with _admin_change(request, "operator_state", user_id) as db:
        row = _operator(db, user_id, lock=True)
        if payload.is_active and getattr(request.app.state, "local_observers", False):
            raise AppError(409, "review_required", "Confirm local access with the folder")
        row.is_active = payload.is_active
        if not payload.is_active:
            cancel_pending(db, row.id, request.app.state.clock.now_utc())
            if getattr(request.app.state, "local_observers", False):
                # The row lock serializes new logins. Re-enabling cannot revive old cookies.
                request.app.state.auth.local_sessions.close(row.id)
        return dto.OperatorAccount.model_validate(row, from_attributes=True)


@management.get(
    "/operators/{user_id}/folders/{folder_id}",
    response_model=dto.FolderPermissions,
    operation_id="get_folder_grant",
    responses=ERRORS,
)
def read_grant(request: Request, user_id: UUID, folder_id: UUID):
    with request.app.state.database.session() as db:
        _operator(db, user_id)
        _check_folder(db, folder_id)
        grant = db.get(FolderGrant, (user_id, folder_id))
        return (
            NO_RIGHTS
            if grant is None
            else dto.FolderPermissions.model_validate(grant, from_attributes=True)
        )


@management.put(
    "/operators/{user_id}/folders/{folder_id}",
    response_model=dto.FolderPermissions,
    operation_id="set_folder_grant",
    responses=ERRORS,
    openapi_extra=MUTATION,
)
def change_grant(request: Request, user_id: UUID, folder_id: UUID, rights: dto.FolderPermissions):
    with _admin_change(request, "folder_grant", folder_id, subject_id=user_id) as db:
        _operator(db, user_id, lock=True)
        _check_folder(db, folder_id)
        grant = db.get(FolderGrant, (user_id, folder_id))
        fields = rights.model_dump()
        if any(fields.values()):
            if grant is None:
                db.add(FolderGrant(user_id=user_id, folder_id=folder_id, **fields))
            else:
                for key, value in fields.items():
                    setattr(grant, key, value)
        elif grant is not None:
            db.delete(grant)
        if not rights.view_status:
            cancel_pending(db, user_id, request.app.state.clock.now_utc(), folder_id)
    return rights


class Assignment(DTO):
    folder_id: UUID
    label: str
    device: str
    permissions: dto.FolderPermissions


class ObserverReview(DTO):
    account: dto.OperatorAccount
    assignments: list[Assignment]


class ObserverChoice(DTO):
    action: Literal["allow", "revoke"]
    expected: ObserverReview


def prepare_local_observers(state):
    """Quarantine active accounts prepared before the local login feature existed."""
    with state.database.session() as db:
        owner = db.scalar(select(AppUser.id).where(AppUser.role == "administrator"))
        enrolled = select(AccessAudit.object_id).where(
            AccessAudit.action == "local_login_enabled",
            AccessAudit.actor_id == owner,
            AccessAudit.result == "succeeded",
        )
        legacy = db.scalars(
            select(AppUser)
            .where(AppUser.role == "operator", AppUser.is_active, AppUser.id.not_in(enrolled))
            .with_for_update()
        ).all()
        for row in legacy:
            row.is_active = False
            cancel_pending(db, row.id, state.clock.now_utc())
            if owner is not None:
                audit(db, state.clock, owner, "local_login_blocked", row.id)
        db.commit()
    state.auth.local_sessions = LocalObserverSessions()
    state.local_observers = True
    state.auth.operators_enabled = True


def _review(db, operator):
    assignments = db.execute(
        select(FolderGrant, Folder.label, ManagedNode.display_name)
        .join(Folder, Folder.id == FolderGrant.folder_id)
        .join(ManagedNode, ManagedNode.id == Folder.node_id)
        .where(FolderGrant.user_id == operator.id)
        .order_by(FolderGrant.folder_id)
    )
    return ObserverReview(
        account=dto.OperatorAccount.model_validate(operator, from_attributes=True),
        assignments=[
            Assignment(
                folder_id=grant.folder_id,
                label=label,
                device=name,
                permissions=dto.FolderPermissions.model_validate(grant, from_attributes=True),
            )
            for grant, label, name in assignments
        ],
    )


@local_observers.get("/operators/{user_id}/review", response_model=ObserverReview)
def observer_review(request: Request, user_id: UUID):
    with _page_session(request) as db:
        return _review(db, _operator(db, user_id))


@local_observers.put(
    "/operators/{user_id}/folders/{folder_id}/observation",
    status_code=204,
    openapi_extra=MUTATION,
)
def change_observation(request: Request, user_id: UUID, folder_id: UUID, choice: ObserverChoice):
    state = request.app.state
    actor = request.state.user_session.user.id
    with _admin_change(request, "folder_grant", folder_id, subject_id=user_id) as db:
        # A17 takes this same lock for account changes and all four independent grants.
        operator = _operator(db, user_id, lock=True)
        if _review(db, operator) != choice.expected:
            raise AppError(409, "access_changed", "Operator access changed during review")
        folder = db.get(Folder, folder_id)
        if folder is None or (not folder.present and choice.action == "allow"):
            raise hidden_folder()
        grant = db.get(FolderGrant, (user_id, folder_id))
        if choice.action == "allow":
            if not operator.is_active:
                operator.is_active = True
                audit(db, state.clock, actor, "operator_state", user_id)
                audit(db, state.clock, actor, "local_login_enabled", user_id)
            if grant is None:
                grant = FolderGrant(user_id=user_id, folder_id=folder_id, **NO_RIGHTS.model_dump())
                db.add(grant)
            grant.view_status = True
        else:
            if grant is not None:
                if grant.read_files or grant.upload_files or grant.manage_folder:
                    grant.view_status = False
                else:
                    db.delete(grant)
            cancel_pending(db, user_id, state.clock.now_utc(), folder_id)


@management.get(
    "/audit", response_model=dto.AccessAuditPage, operation_id="list_access_audit", responses=ERRORS
)
def history(request: Request, limit: Limit = 50, offset: Offset = 0):
    with _page_session(request) as db:
        count = db.scalar(select(func.count()).select_from(AccessAudit))
        query = select(AccessAudit).order_by(AccessAudit.occurred_at.desc(), AccessAudit.id.desc())
        rows = db.scalars(query.limit(limit).offset(offset))
        items = [dto.AccessAuditEntry.model_validate(row, from_attributes=True) for row in rows]
        return dto.AccessAuditPage(items=items, total=count, limit=limit, offset=offset)
