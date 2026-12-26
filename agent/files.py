"""Read stable device copies from folders explicitly approved by the local user."""

import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from typing import Annotated
from urllib.parse import urlsplit

from app.agents import files_protocol as wire
from app.agents.protocol import FolderId
from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError
from app.contracts.types import DTO
from app.delivery.inventory import snapshot
from app.demo_files import MAX_FILE, supported
from app.file_gateway.service import _quota
from app.file_gateway.source import AgentFileAdapter
from app.file_gateway.storage import _readable, _version, changed, open_target
from pydantic import Field, model_validator

from agent.center import CenterError
from agent.inventory import Scans


class BrowserListener(DTO):
    origin: wire.Origin
    bind: str = "127.0.0.1"
    certificate: Path | None = None
    private_key: Path | None = None

    @model_validator(mode="after")
    def check_transport(self):
        url = urlsplit(self.origin)
        if url.scheme == "https":
            if self.certificate is None or self.private_key is None:
                raise ValueError("A TLS certificate and its private key are required")
        elif url.hostname != "127.0.0.1" or self.bind != "127.0.0.1":
            raise ValueError("HTTP is available only on isolated IPv4 loopback")
        return self


class LocalFiles(DTO):
    roots: Annotated[dict[FolderId, Path], Field(min_length=1, max_length=100)]
    browser: BrowserListener | None = None
    # Reading an individually requested version does not authorize listing the folder.
    track: Annotated[tuple[FolderId, ...], Field(max_length=100)] = ()

    @model_validator(mode="after")
    def approved_roots(self):
        if not set(self.track) <= self.roots.keys() or len(set(self.track)) != len(self.track):
            raise ValueError("Select distinct local roots for version tracking")
        return self


class Root:
    def __init__(self, path):
        if not path.is_absolute() or path.parent == path:
            raise ValueError("Use an absolute Syncthing folder path")
        self.path = path
        info = path.lstat()
        self.identity = (info.st_dev, info.st_ino)
        self.check()

    def check(self):
        info = self.path.lstat()
        if (
            self.path.resolve(strict=True) != self.path
            or not stat.S_ISDIR(info.st_mode)
            or _reparse(info)
            or (info.st_dev, info.st_ino) != self.identity
        ):
            raise changed()

    @contextmanager
    def open(self):
        self.check()
        if os.name == "nt":
            yield WindowsDirectory(self)
        else:
            target = SimpleNamespace(
                directory=self.path.name,
                directory_device=self.identity[0],
                directory_inode=self.identity[1],
            )
            with open_target(self.path.parent, target) as directory:
                yield directory
        self.check()


def _reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _windows_read(path):
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    open_file.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    generic_read, share_read, open_existing, open_reparse_point = (
        0x80000000,
        0x00000001,
        3,
        0x00200000,
    )
    # FILE_SHARE_READ keeps writers and renames out for the duration of the snapshot.
    handle = open_file(
        str(path), generic_read, share_read, None, open_existing, open_reparse_point, None
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except OSError:
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb")


class WindowsDirectory:
    def __init__(self, root):
        self.root = root

    def snapshot(self, name):
        path = self.root.path / wire.visible_name(name)
        before = path.lstat()
        if not _readable(before) or _reparse(before):
            raise changed()
        with _windows_read(path) as file:
            opened = os.fstat(file.fileno())
            # Compare names with the handle by identity. Windows path and handle
            # queries can report different cached timestamps after a completed write.
            if not _readable(opened) or _reparse(opened) or not os.path.samestat(opened, before):
                raise changed()
            content = file.read(opened.st_size + 1)
            final = path.lstat()
            if (
                len(content) != opened.st_size
                or _reparse(final)
                or not _readable(final)
                or not os.path.samestat(final, opened)
                or _version(os.fstat(file.fileno())) != _version(opened)
            ):
                raise changed()
        self.root.check()
        return {"sha256": hashlib.sha256(content).hexdigest()}, content

    def usage(self):
        sizes = [
            info.st_size
            for item in self.root.path.iterdir()
            if not item.name.startswith(".")
            and stat.S_ISREG((info := item.lstat()).st_mode)
            and not _reparse(info)
        ]
        return len(sizes), sum(sizes)

    def stat(self, name):
        try:
            return (self.root.path / wire.managed_name(name)).lstat()
        except FileNotFoundError:
            return None

    def publish(self, name, _temporary, content):
        path = self.root.path / wire.managed_name(name)
        if self.stat(name) is None:
            with NamedTemporaryFile(
                dir=self.root.path, prefix=".syncthing.", suffix=".tmp", delete=False
            ) as file:
                temp = Path(file.name)
                try:
                    file.write(content)
                    file.flush()
                    os.fsync(file.fileno())
                    file.close()
                    self.root.check()
                    os.link(temp, path)
                finally:
                    file.close()
                    temp.unlink(missing_ok=True)
        _, saved = self.snapshot(name)
        if saved != content:
            raise changed()


class DeviceFiles:
    def __init__(self, profile, config, center):
        self.profile = profile
        self.center = center
        self.config = config
        if not config.roots.keys() <= set(profile.watch):
            raise ValueError("Local file roots must be watched by this registration")
        self.roots = {folder_id: Root(path) for folder_id, path in config.roots.items()}
        self.scans = Scans()
        self.listening = False

    @contextmanager
    def directory(self, plan, *, writable=False):
        root = self.roots.get(plan.folder_id)
        if root is None or plan.device_id != self.profile.device_id:
            raise changed()
        adapter = AgentFileAdapter(self.profile.connection(), expected_device_id=plan.device_id)
        try:

            def scope():
                observed = adapter.file_scope(plan.folder_id)
                device, path, mode, peers, _ = observed
                if (
                    device != plan.device_id
                    or Path(path) != root.path
                    or (writable and mode not in {"sendonly", "sendreceive"})
                    or mode == "receiveencrypted"
                    or (plan.peer_ids is not None and peers != set(plan.peer_ids))
                ):
                    raise changed()
                return observed

            first = scope()
            with root.open() as directory:
                yield directory
            if scope() != first:
                raise changed()
        finally:
            adapter.close()

    def read(self, plan):
        with self.directory(plan) as directory:
            metadata, content = directory.snapshot(plan.filename)
        matched = metadata["sha256"] == plan.sha256 and len(content) == plan.size
        return content if matched else None

    def write(self, plan, content, reauthorize):
        if (
            len(content) != plan.size
            or len(content) > MAX_FILE
            or hashlib.sha256(content).hexdigest() != plan.sha256
            or not supported(plan.filename.rpartition(".")[2], content)
        ):
            raise AppError(422, "direct_file_invalid", "File bytes do not match the ticket")
        with self.directory(plan, writable=True) as directory:
            if directory.stat(plan.filename) is None:
                _quota(directory, (), plan.size, 1)
            if reauthorize() != plan:
                raise changed()
            directory.publish(plan.filename, f".syncthing.{plan.version_id.hex}.tmp", content)

    def verify(self, plan):
        result = "unavailable"
        try:
            with self.directory(plan) as directory:
                if isinstance(directory, WindowsDirectory):
                    metadata, data = directory.snapshot(plan.filename)
                    actual = (len(data), metadata["sha256"])
                else:
                    before = directory.stat(plan.filename)
                    if not _readable(before):
                        raise changed()
                    stable = snapshot(directory, plan.filename, before)
                    if stable is None:
                        raise changed()
                    actual = (stable.size, stable.sha256)
            result = "match" if actual == (plan.size, plan.sha256) else "mismatch"
        except (AdapterError, AppError, OSError):
            pass
        return wire.VerificationReceipt(
            version_id=plan.version_id, check_id=plan.check_id, result=result
        )

    def poll(self):
        for plan in self.center.file_checks():
            # Never queue a successful receipt across a loss of contact.
            receipt = self.verify(plan)
            try:
                self.center.file_receipt(receipt)
            except CenterError as error:
                if error.status != 404:
                    raise
