"""Shared dependencies for future domain routers."""

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Annotated
from uuid import UUID

from fastapi import Query, Request
from sqlalchemy.orm import Session

from app.access.service import folder_operation
from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError, AdapterFactory, Clock, SyncthingAdapter
from app.contracts.locks import AdvisoryLocks
from app.db import Database, DatabaseNotReady
from app.registry.permissions import Capability

Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


@contextmanager
def scoped_folder(
    request: Request, folder_id: UUID, action: str, *capabilities: Capability, external=False
):
    state = request.app.state
    user = request.state.user_session.user
    slots = nullcontext()
    if external and user.role == "operator":
        # A gateway operation takes a separate connection while the grant is locked.
        if state.settings.db_pool_size < 2:
            raise AppError(503, "service_unavailable", "Operator file access needs a larger pool")
        slots = state.operator_file_slots
    with (
        slots,
        folder_operation(
            state.database,
            state.clock,
            user,
            folder_id,
            action,
            *capabilities,
            operators_enabled=state.auth.operators_enabled,
            external=external,
        ) as db,
    ):
        yield db


def get_database(request: Request) -> Database:
    return request.app.state.database


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


def get_adapter_factory(request: Request) -> AdapterFactory:
    factory = request.app.state.adapters
    if factory is None:
        raise AppError(503, "service_unavailable", "Syncthing adapter is not configured")
    return factory


def get_adapter(node_id: UUID, request: Request) -> SyncthingAdapter:
    try:
        return get_adapter_factory(request).for_node(node_id)
    except AdapterError as error:
        if error.code == "not_found":
            raise AppError(404, "not_found", "Node was not found") from None
        raise AppError(503, "service_unavailable", "Syncthing adapter is unavailable") from None


def get_folder_locks(request: Request) -> AdvisoryLocks:
    database = get_database(request)
    if database.engine is None:
        raise AppError(503, "service_unavailable", "Database is not configured")
    return AdvisoryLocks(database.engine)


def get_session(request: Request) -> Iterator[Session]:
    database = get_database(request)
    try:
        with database.session() as session:
            yield session
    except DatabaseNotReady:
        raise AppError(503, "service_unavailable", "Database is not configured") from None
