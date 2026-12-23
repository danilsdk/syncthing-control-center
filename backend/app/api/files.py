"""Authenticated file gateway for explicitly configured server copies."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from app.agents import direct_files
from app.agents import files_protocol as direct_wire
from app.api.auth import CSRF_PARAMETER, ORIGIN_PARAMETER, require_admin, require_user
from app.api.dependencies import scoped_folder
from app.contracts.dto import DeviceId, Error, FolderTopology
from app.contracts.types import DTO, NonEmpty, UtcDateTime
from app.demo_files import CHUNK, MAX_FILE, Part

router = APIRouter(prefix="/files", tags=["file-gateway"])
direct_router = APIRouter(
    prefix="/api/direct-files", tags=["Direct files"], dependencies=[Depends(require_user)]
)
FileID = Annotated[str, Path(pattern=r"^[a-f0-9]{16}$")]
Digest = Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")]
Offset = Annotated[int, Query(ge=0, lt=MAX_FILE, multiple_of=CHUNK)]
MUTATION = {"parameters": [ORIGIN_PARAMETER, CSRF_PARAMETER]}
READ_ERRORS = {code: {"model": Error} for code in (401, 404, 409, 422, 503)}
WRITE_ERRORS = READ_ERRORS | {code: {"model": Error} for code in (403, 413, 429)}


class GatewayFile(DTO):
    id: NonEmpty
    name: NonEmpty
    filename: NonEmpty
    size: int
    type: NonEmpty
    sha256: NonEmpty
    modified: UtcDateTime


class GatewayCatalog(DTO):
    topology: FolderTopology
    configured_peer_ids: tuple[DeviceId, ...]
    items: tuple[GatewayFile, ...]


class UploadProgress(DTO):
    next_offset: int
    saved: GatewayFile | None


class FileChunk(DTO):
    data: NonEmpty


@router.get(
    "/{folder_id}",
    response_model=GatewayCatalog,
    operation_id="file_gateway_catalog",
    responses=READ_ERRORS | {413: {"model": Error}},
)
def catalog(request: Request, folder_id: UUID):
    with scoped_folder(request, folder_id, "file_catalog", "read_files", external=True):
        result = request.app.state.file_gateway.catalog(folder_id)
        if request.state.user_session.user.role == "operator":
            # The full A12 topology includes other registered copies and command state.
            result["topology"] = result["topology"].model_copy(update={"participants": ()})
            result["configured_peer_ids"] = ()
        return result


@router.post(
    "/{folder_id}/uploads",
    response_model=UploadProgress,
    operation_id="file_gateway_append",
    responses=WRITE_ERRORS,
    openapi_extra=MUTATION,
)
def append(request: Request, folder_id: UUID, part: Part):
    with scoped_folder(request, folder_id, "file_upload", "upload_files", external=True):
        return request.app.state.file_gateway.append(
            folder_id, part, request.state.user_session.user.id
        )


@router.get(
    "/{folder_id}/uploads/{upload_id}",
    response_model=UploadProgress,
    operation_id="file_gateway_upload",
    responses=READ_ERRORS,
)
def upload(request: Request, folder_id: UUID, upload_id: FileID):
    with scoped_folder(request, folder_id, "file_upload_status", "upload_files", external=True):
        return request.app.state.file_gateway.status(
            folder_id, upload_id, request.state.user_session.user.id
        )


@router.delete(
    "/{folder_id}/uploads/{upload_id}",
    status_code=204,
    operation_id="file_gateway_abort",
    responses=WRITE_ERRORS,
    openapi_extra=MUTATION,
)
def abort(request: Request, folder_id: UUID, upload_id: FileID):
    with scoped_folder(request, folder_id, "file_upload_abort", "upload_files", external=True):
        request.app.state.file_gateway.abort(
            folder_id, upload_id, request.state.user_session.user.id
        )
    return Response(status_code=204)


@router.get(
    "/{folder_id}/{file_id}",
    response_model=FileChunk,
    operation_id="file_gateway_read",
    responses=READ_ERRORS,
)
def read(request: Request, folder_id: UUID, file_id: FileID, sha256: Digest, offset: Offset = 0):
    with scoped_folder(request, folder_id, "file_read", "read_files", external=True):
        return request.app.state.file_gateway.read(folder_id, file_id, offset, sha256)


@direct_router.get("/{folder_id}/storage", operation_id="file_storage_mode", responses=READ_ERRORS)
def storage_mode(request: Request, folder_id: UUID) -> direct_wire.StorageView:
    with scoped_folder(request, folder_id, "file_storage_mode", "view_status") as db:
        return direct_files.storage(db, folder_id, request.app.state.settings)


@direct_router.put(
    "/{folder_id}/storage",
    operation_id="change_file_storage_mode",
    responses=WRITE_ERRORS,
    dependencies=[Depends(require_admin)],
    openapi_extra=MUTATION,
)
def change_storage_mode(
    request: Request, folder_id: UUID, change: direct_wire.StorageChange
) -> direct_wire.StorageView:
    with scoped_folder(request, folder_id, "change_file_storage_mode", "manage_folder") as db:
        return direct_files.change_storage(
            db, request.app.state.settings, folder_id, change, request.app.state.clock.now_utc()
        )


@direct_router.post(
    "/{folder_id}/uploads",
    operation_id="issue_direct_upload",
    responses=WRITE_ERRORS,
    openapi_extra=MUTATION,
)
def direct_upload(
    request: Request, folder_id: UUID, upload: direct_wire.UploadRequest
) -> direct_wire.TransferTicket:
    with scoped_folder(request, folder_id, "issue_direct_upload", "upload_files") as db:
        return direct_files.issue(
            db,
            request.app.state.clock,
            folder_id,
            request.state.user_session,
            request.headers["origin"],
            upload=upload,
        )


@direct_router.post(
    "/{folder_id}/versions/{version_id}/download/{device_id}",
    operation_id="issue_direct_download",
    responses=WRITE_ERRORS,
    openapi_extra=MUTATION,
)
def direct_download(
    request: Request, folder_id: UUID, version_id: UUID, device_id: DeviceId
) -> direct_wire.TransferTicket:
    with scoped_folder(request, folder_id, "issue_direct_download", "read_files") as db:
        return direct_files.issue(
            db,
            request.app.state.clock,
            folder_id,
            request.state.user_session,
            request.headers["origin"],
            version_id=version_id,
            device_id=device_id,
        )
