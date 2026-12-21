"""One private, mounted demo directory. No paths or overwrites supplied by the UI."""

import base64
import hashlib
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from pydantic import BaseModel, ConfigDict, Field

from app.contracts.errors import AppError

CHUNK = 512 * 1024
MAX_FILE = 15 * 1024 * 1024
QUOTA = 200 * 1024 * 1024
MAX_FILES = 100
FORMATS = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "heic": "image/heic",
    "heif": "image/heif",
    "txt": "text/plain",
    "pdf": "application/pdf",
}
STORED = re.compile(r"([\w ()-]{1,60})-([a-f0-9]{16})\.([a-z]+)")


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^[a-f0-9]{16}$")
    name: str = Field(min_length=1, max_length=255)
    offset: int = Field(ge=0, lt=MAX_FILE, multiple_of=CHUNK)
    size: int = Field(gt=0, le=MAX_FILE)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    data: str = Field(min_length=1, max_length=4 * ((CHUNK + 2) // 3))


def supported(ext: str, data: bytes | bytearray) -> bool:
    if ext in ("jpg", "jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if ext == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "webp":
        return data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    if ext in ("heic", "heif"):
        return data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1")
    if ext == "pdf":
        return data.startswith(b"%PDF-")
    if ext == "txt":
        try:
            return "\0" not in data.decode("utf-8")
        except UnicodeError:
            return False
    return False


@dataclass
class Pending:
    filename: str
    size: int
    digest: str
    data: bytearray = field(default_factory=bytearray)
    started: float = field(default_factory=time.monotonic)


def invalid():
    return AppError(422, "invalid_file", "Unsupported file or invalid data")


def conflict():
    return AppError(409, "upload_conflict", "File changed or upload interrupted")


def parse_part(part: Part) -> tuple[str, bytes]:
    stem, sep, ext = part.name.rpartition(".")
    ext = ext.lower()
    if (
        not sep
        or ext not in FORMATS
        or not stem
        or stem.startswith(".")
        or re.search(r"[/\\\x00-\x1f]", part.name)
    ):
        raise invalid()
    stem = re.sub(r"[^\w ()-]+", "_", stem)[:56].strip() or "file"
    try:
        chunk = base64.b64decode(part.data, validate=True)
    except ValueError:
        raise invalid() from None
    if not chunk or len(chunk) != min(CHUNK, part.size - part.offset):
        raise invalid()
    return f"{stem}-{part.id}.{ext}", chunk


class DemoFiles:
    """One API process. Keep at most four incomplete uploads out of Syncthing."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.pending: dict[str, Pending] = {}
        self.lock = Lock()

    def _entries(self):
        items = []
        for path in self.directory.iterdir():
            match = STORED.fullmatch(path.name)
            if not match or match[3] not in FORMATS:
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or not 0 < info.st_size <= MAX_FILE
            ):
                continue
            items.append(
                {
                    "id": match[2],
                    "name": f"{match[1]}.{match[3]}",
                    "filename": path.name,
                    "size": info.st_size,
                    "type": FORMATS[match[3]],
                    "modified": datetime.fromtimestamp(
                        info.st_mtime_ns // 1_000_000_000, UTC
                    ).replace(microsecond=info.st_mtime_ns // 1000 % 1_000_000),
                }
            )
        return sorted(items, key=lambda x: x["modified"], reverse=True)

    def catalog(self):
        items = self._entries()
        for item in items:
            item["sha256"] = hashlib.sha256(self._snapshot(item)).hexdigest()
        return items

    def find(self, file_id: str):
        matches = [item for item in self._entries() if item["id"] == file_id]
        if len(matches) != 1:
            raise AppError(404, "file_missing", "File unavailable")
        return matches[0]

    def _snapshot(self, item):
        # Hash and serve bytes from the same bounded read, even across atomic replacement.
        path = self.directory / item["filename"]
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise conflict()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as f:
            info = os.fstat(f.fileno())
            if (
                not os.path.samestat(before, info)
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size != item["size"]
            ):
                raise conflict()
            data = f.read(info.st_size + 1)
            # Compare timestamps from the same API. On Windows fstat and lstat
            # can report different ctime values even for the same unchanged file.
            after = os.fstat(f.fileno())
            if (
                len(data) != info.st_size
                or not os.path.samestat(after, path.lstat())
                or info.st_size != after.st_size
                or info.st_mtime_ns != after.st_mtime_ns
                or info.st_ctime_ns != after.st_ctime_ns
                or after.st_nlink != 1
            ):
                raise conflict()
            return data

    def current_digest(self, file_id: str) -> str:
        return hashlib.sha256(self._snapshot(self.find(file_id))).hexdigest()

    def version(self, file_id: str, sha256: str):
        item = self.find(file_id)
        data = self._snapshot(item)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise AppError(409, "file_changed", "Reload the file catalog")
        return item, data

    def read(self, file_id: str, offset: int, sha256: str):
        item, data = self.version(file_id, sha256)
        if offset >= item["size"]:
            raise invalid()
        return {"data": base64.b64encode(data[offset : offset + CHUNK]).decode("ascii")}

    def append(self, part: Part):
        filename, chunk = parse_part(part)
        ext = filename.rpartition(".")[2]
        with self.lock:
            for key, upload in list(self.pending.items()):
                if time.monotonic() - upload.started > 600:
                    del self.pending[key]
            if part.offset == 0:
                if part.id in self.pending:
                    raise conflict()
                if len(self.pending) >= 4:
                    raise AppError(429, "upload_busy", "Too many uploads")
                self.pending[part.id] = Pending(filename, part.size, part.sha256)
            current = self.pending.get(part.id)
            if (
                current is None
                or len(current.data) != part.offset
                or (current.filename, current.size, current.digest)
                != (filename, part.size, part.sha256)
            ):
                raise conflict()
            current.data.extend(chunk)
            if len(current.data) < current.size:
                return {"saved": None}
            del self.pending[part.id]
            if hashlib.sha256(current.data).hexdigest() != current.digest or not supported(
                ext, current.data
            ):
                raise invalid()
            items = self._entries()
            if any(item["id"] == part.id for item in items):
                raise conflict()
            if len(items) >= MAX_FILES or sum(x["size"] for x in items) + part.size > QUOTA:
                raise AppError(413, "storage_full", "Demo quota reached")
            # Syncthing ignores .syncthing.*.tmp. Publish only complete, flushed files.
            tmp = self.directory / f".syncthing.{secrets.token_hex(16)}.tmp"
            target = self.directory / filename
            # Only clean up a file we created, and close it before unlinking on Windows.
            f = tmp.open("xb")
            try:
                with f:
                    f.write(current.data)
                    f.flush()
                    os.fsync(f.fileno())
                os.link(tmp, target, follow_symlinks=False)
            finally:
                tmp.unlink(missing_ok=True)
            return {"saved": {**self.find(part.id), "sha256": current.digest}}
