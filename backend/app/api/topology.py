"""Topology for an application folder on a particular managed node."""

from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter, Request

from app.api.demo_files import demo_target
from app.contracts import dto
from app.contracts.errors import AppError
from app.topology.service import read_topology

router = APIRouter()
demo_files_target = contextmanager(demo_target)


@router.get(
    "/topology/nodes/{node_id}/folders/{folder_id}",
    response_model=dto.FolderTopology,
    operation_id="read_folder_topology",
    responses={code: {"model": dto.Error} for code in (401, 404, 422, 503)},
)
def folder_topology(node_id: UUID, folder_id: UUID, request: Request) -> dto.FolderTopology:
    state = request.app.state
    files_target = None
    if state.demo_files_enabled:
        try:
            with demo_files_target(request) as target:
                files_target = target
        except AppError as error:
            if error.code != "folder_unavailable":
                raise
    return read_topology(
        state.database,
        state.settings,
        state.clock.now_utc(),
        node_id,
        folder_id,
        files_target=files_target,
    )
