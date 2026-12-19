"""Optional extension registered under create_app's protected /api router."""

import hashlib
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from threading import Lock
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


Digest = Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")]
Target = Annotated[tuple[UUID, UUID], Depends(demo_target)]


def demo_router(directory: Path):
    storage = DemoFiles(directory)
    router = APIRouter(prefix="/demo-files", tags=["demo-files"])

    # Already-open tabs from before B10's versioned reads send only an offset.
    # Pin their first read for the life of that login. A later offset must never
    # start a new version, even if the API restarted between requests.
    pins: dict[tuple[bytes, UUID, str], tuple[datetime, str]] = {}
    pin_lock = Lock()

    def expected_digest(request, folder_id, file_id, sha256, offset):
        if sha256 is not None:
            return sha256
        session = request.state.admin_session
        key = (hashlib.sha256(session.csrf_token.encode()).digest(), folder_id, file_id)
        now = request.app.state.clock.now_utc()
        with pin_lock:
            for expired in [k for k, (end, _) in pins.items() if end <= now]:
                del pins[expired]
            if key in pins:
                return pins[key][1]
            if offset:
                raise AppError(409, "file_changed", "Reload the file catalog")
        digest = storage.current_digest(file_id)
        if offset is None:
            # Checking sync alone cannot authorize a download continuation.
            return digest
        with pin_lock:
            if len(pins) >= 1024 and key not in pins:
                raise AppError(409, "file_changed", "Reload the file catalog")
            return pins.setdefault(key, (session.expires_at, digest))[1]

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
        request: Request,
        file_id: str,
        target: Target,
        sha256: Digest = None,
        offset: int = Query(0, ge=0, lt=MAX_FILE, multiple_of=CHUNK),
    ):
        expected = expected_digest(request, target[1], file_id, sha256, offset)
        return storage.read(file_id, offset, expected)

    @router.get("/{file_id}/sync")
    def observe(request: Request, file_id: str, target: Target, sha256: Digest = None):
        expected = expected_digest(request, target[1], file_id, sha256, None)
        item, content = storage.version(file_id, expected)
        try:
            adapter = request.app.state.adapters.for_node(target[0])
            observation = adapter.file_observation(
                "scc-defense", "Uploads/" + item["filename"], content, item["modified"]
            )
            del content
            storage.version(file_id, expected)
            return observation
        except AdapterError:
            return {"paused": None, "indexed": None, "peers": []}

    return router
