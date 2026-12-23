"""Authorize each request and serialize durable uploads by folder."""

import base64
import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import timedelta

from app.contracts.errors import AppError
from app.contracts.locks import AdvisoryLocks
from app.demo_files import CHUNK, MAX_FILES, QUOTA, conflict, invalid, parse_part, supported
from app.file_gateway.mode import require_server_copy
from app.file_gateway.source import hidden, verify_source
from app.file_gateway.storage import changed, open_target
from app.models import FileUpload, Folder, ManagedNode
from app.topology.service import read_topology
from sqlalchemy import select
from sqlalchemy.orm import load_only

UPLOAD_TTL = timedelta(hours=24)
MAX_PENDING = 4


def missing_upload():
    return AppError(404, "upload_missing", "Upload unavailable")


class FileGateway:
    def __init__(self, settings, database, clock, check_source=verify_source):
        self.settings = settings
        self.database = database
        self.clock = clock
        self.check_source = check_source

    def _node(self, session, folder_id, target):
        statement = (
            select(Folder, ManagedNode)
            .join(ManagedNode, ManagedNode.id == Folder.node_id)
            .where(Folder.id == folder_id)
            .with_for_update(read=True, of=(Folder, ManagedNode))
            .execution_options(populate_existing=True)
        )
        result = session.execute(statement).one_or_none()
        if result is None:
            raise hidden()
        folder, node = result
        if (
            not folder.present
            or not node.enabled
            or node.api_status != "ok"
            or node.last_seen_at is None
            or node.last_seen_at
            < self.clock.now_utc() - timedelta(seconds=self.settings.stale_after_seconds)
            or node.connection_ref != target.connection_ref
            or node.syncthing_device_id != target.device_id
            or folder.syncthing_folder_id != target.syncthing_folder_id
        ):
            raise hidden()
        return node.id

    def _verify_source(self, node_id, target):
        return self.check_source(node_id, self.settings.connections[target.connection_ref], target)

    @contextmanager
    def _access(self, folder_id):
        target = self.settings.file_targets.get(folder_id)
        if target is None:
            raise hidden()
        if self.database.engine is None:
            raise AppError(503, "service_unavailable", "Database is not configured")
        with AdvisoryLocks(self.database.engine).folder(folder_id) as lease, lease.session() as db:
            require_server_copy(db, folder_id)
            node_id = self._node(db, folder_id, target)
            devices = self._verify_source(node_id, target)
            with open_target(self.settings.file_root, target) as directory:
                yield lease, db, node_id, target, directory, devices

    def catalog(self, folder_id):
        with self._access(folder_id) as (_, _, node_id, target, directory, devices):
            items = directory.catalog()
        topology = read_topology(
            self.database,
            self.settings,
            self.clock.now_utc(),
            node_id,
            folder_id,
            files_target=(node_id, folder_id),
        )
        return {
            "topology": topology,
            "configured_peer_ids": tuple(
                device for device in devices if device != target.device_id
            ),
            "items": items,
        }

    def read(self, folder_id, file_id, offset, sha256):
        with self._access(folder_id) as (_, _, _, _, directory, _):
            names = directory.matches(file_id)
            if len(names) != 1:
                raise changed()
            item, content = directory.snapshot(names[0])
            if item["sha256"] != sha256:
                raise changed()
            if offset >= item["size"]:
                raise invalid()
            return {"data": base64.b64encode(content[offset : offset + CHUNK]).decode("ascii")}

    def status(self, folder_id, upload_id, owner_id):
        with self._access(folder_id) as (_, db, _, target, directory, _):
            row = self._existing(db.get(FileUpload, (folder_id, upload_id)), target, owner_id)
            if row.published_at is not None:
                item, _ = directory.snapshot(row.filename)
                if item["sha256"] != row.sha256:
                    raise changed()
                return {"next_offset": row.size, "saved": item}
            return {"next_offset": len(row.data), "saved": None}

    def abort(self, folder_id, upload_id, owner_id):
        with self._access(folder_id) as (_, db, _, target, directory, _):
            row = self._existing(db.get(FileUpload, (folder_id, upload_id)), target, owner_id)
            if row.published_at is not None or directory.stat(row.filename) is not None:
                raise conflict()
            directory.cleanup_temporary(row.filename, row.temporary_name)
            db.delete(row)
            db.commit()

    def append(self, folder_id, part, owner_id):
        filename, chunk = parse_part(part)
        with self._access(folder_id) as (lease, db, node_id, target, directory, _):
            now = self.clock.now_utc()
            binding = _binding(target)
            pending = self._pending(db, directory, folder_id, binding, now)
            row = db.get(FileUpload, (folder_id, part.id))
            if row is None:
                if part.offset or directory.matches(part.id):
                    raise conflict()
                if len(pending) >= MAX_PENDING:
                    raise AppError(429, "upload_busy", "Too many uploads")
                _quota(directory, pending, part.size, 1)
                row = FileUpload(
                    folder_id=folder_id,
                    id=part.id,
                    owner_id=owner_id,
                    filename=filename,
                    temporary_name=f".syncthing.{secrets.token_hex(16)}.tmp",
                    size=part.size,
                    sha256=part.sha256,
                    binding=binding,
                    data=b"",
                    updated_at=now,
                )
                db.add(row)
                pending.append(row)
            else:
                self._existing(row, target, owner_id)
            if (row.filename, row.size, row.sha256) != (filename, part.size, part.sha256):
                raise conflict()
            if row.published_at is not None:
                item, content = directory.snapshot(filename)
                if item["sha256"] != row.sha256 or not _matches(content, part.offset, chunk):
                    raise changed()
                return {"next_offset": row.size, "saved": item}
            if part.offset == len(row.data):
                row.data += chunk
            elif not _matches(row.data, part.offset, chunk):
                raise conflict()
            row.updated_at = now
            if len(row.data) < row.size:
                db.commit()
                return {"next_offset": len(row.data), "saved": None}
            if hashlib.sha256(row.data).hexdigest() != row.sha256 or not supported(
                filename.rpartition(".")[2], row.data
            ):
                raise invalid()
            if directory.stat(filename) is None:
                _quota(directory, pending)
            # Keep complete bytes durable before publication. A failed response or
            # process restart can then retry the same file without replacing it.
            db.commit()
            self._node(db, folder_id, target)
            self._verify_source(node_id, target)
            with open_target(self.settings.file_root, target) as verified:
                if verified.stat(filename) is None:
                    _quota(verified, pending)
                lease.ensure_held()
                item = verified.publish(filename, row.temporary_name, row.data)
            row.published_at = self.clock.now_utc()
            row.data = b""
            db.commit()
            return {"next_offset": row.size, "saved": item}

    def _existing(self, row, target, owner_id):
        if row is None or row.owner_id != owner_id:
            raise missing_upload()
        if row.binding != _binding(target):
            raise conflict()
        if row.published_at is None and row.updated_at + UPLOAD_TTL <= self.clock.now_utc():
            raise missing_upload()
        return row

    def _pending(self, db, directory, folder_id, binding, now):
        pending = []
        rows = db.scalars(
            select(FileUpload)
            .options(
                load_only(
                    FileUpload.size,
                    FileUpload.updated_at,
                    FileUpload.binding,
                    FileUpload.filename,
                    FileUpload.temporary_name,
                )
            )
            .where(FileUpload.folder_id == folder_id, FileUpload.published_at.is_(None))
        ).all()
        for row in rows:
            if row.updated_at + UPLOAD_TTL > now:
                pending.append(row)
            else:
                if row.binding == binding:
                    directory.cleanup_temporary(row.filename, row.temporary_name)
                db.delete(row)
        db.flush()
        return pending


def _binding(target):
    return hashlib.sha256(
        json.dumps(target.model_dump(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _matches(data, offset, chunk):
    return offset + len(chunk) <= len(data) and data[offset : offset + len(chunk)] == chunk


def _quota(directory, pending, incoming=0, new_files=0):
    files, size = directory.usage()
    if files + len(pending) + new_files > MAX_FILES or (
        size + sum(row.size for row in pending) + incoming > QUOTA
    ):
        raise AppError(413, "storage_full", "File gateway quota reached")
