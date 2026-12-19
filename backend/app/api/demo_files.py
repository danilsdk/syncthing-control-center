"""Optional extension registered under create_app's protected /api router."""

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError
from app.demo_files import CHUNK, MAX_FILE, DemoFiles, Part
from app.models import Folder, ManagedNode


def demo_target(request: Request) -> Iterator[tuple[UUID, UUID]]:
    with request.app.state.database.session() as db:
        target = db.execute(
            select(ManagedNode.id, Folder.id)
            .join(Folder, Folder.node_id == ManagedNode.id)
            .where(
                ManagedNode.connection_ref == "demo-a",
                ManagedNode.enabled.is_(True),
                ManagedNode.syncthing_device_id.is_not(None),
                Folder.syncthing_folder_id == "scc-defense",
                Folder.present.is_(True),
            )
        ).one_or_none()
    if target is None:
        raise AppError(503, "folder_unavailable", "Demo folder unavailable")
    try:
        yield target[0], target[1]
    except OSError:
        raise AppError(503, "storage_unavailable", "Storage unavailable") from None


Digest = Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")]
Target = Annotated[tuple[UUID, UUID], Depends(demo_target)]


def demo_router(directory: Path):
    storage = DemoFiles(directory)
    router = APIRouter(prefix="/demo-files", tags=["demo-files"])

    @router.get("/target")
    def target_folder(target: Target):
        return {"folder_id": target[1]}

    @router.get("")
    def catalog(target: Target):
        return {"folder_id": target[1], "items": storage.catalog()}

    @router.post("")
    def upload(part: Part, target: Target):
        return storage.append(part)

    @router.get("/{file_id}")
    def read(
        file_id: str,
        target: Target,
        sha256: Digest,
        offset: int = Query(0, ge=0, lt=MAX_FILE, multiple_of=CHUNK),
    ):
        return storage.read(file_id, offset, sha256)

    @router.get("/{file_id}/sync")
    def observe(request: Request, file_id: str, target: Target, sha256: Digest):
        item, _ = storage.version(file_id, sha256)
        try:
            adapter = request.app.state.adapters.for_node(target[0])
            observation = adapter.file_observation(
                "scc-defense", "Uploads/" + item["filename"], item["size"], item["modified"]
            )
            storage.version(file_id, sha256)
            return observation
        except AdapterError:
            return {"paused": None, "indexed": None, "peers": []}

    return router
