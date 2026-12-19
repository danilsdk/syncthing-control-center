"""Topology for an application folder on a particular managed node."""

from uuid import UUID

from fastapi import APIRouter, Request

from app.contracts import dto
from app.topology.service import read_topology

router = APIRouter()


@router.get(
    "/nodes/{node_id}/folders/{folder_id}/topology",
    response_model=dto.FolderTopology,
    operation_id="read_folder_topology",
    responses={code: {"model": dto.Error} for code in (401, 404, 422, 503)},
)
def folder_topology(node_id: UUID, folder_id: UUID, request: Request) -> dto.FolderTopology:
    state = request.app.state
    return read_topology(state.database, state.settings, state.clock.now_utc(), node_id, folder_id)
