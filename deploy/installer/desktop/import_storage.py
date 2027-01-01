"""Recheck the chosen bytes and publish once without replacing any directory entry."""

import hashlib
import os
import secrets
import shutil
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from app.agents.files_protocol import visible_name
from app.demo_files import supported
from app.file_gateway.storage import _readable, _version
from fastapi import HTTPException

from agent.files import Root, _reparse, _windows_read


def physical(path):
    if not path.is_absolute() or path.drive.startswith("\\\\"):
        raise ValueError
    if os.name == "nt":
        import ctypes

        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise ValueError
    if path.resolve(strict=True) != path or any(_reparse(p.lstat()) for p in (path, *path.parents)):
        raise ValueError


def selection(state, path):
    physical(path)
    if state.isolated:
        if path.parent != state.home / "import-demo":
            raise ValueError
    else:
        from folder_choice import ROOT, _overlap

        home = Path.home().resolve()
        private = (
            ROOT,
            state.home,
            *state.source.paths.values(),
            home / ".ssh",
            home / ".gnupg",
            home / ("AppData" if os.name == "nt" else "Library"),
        )
        if any(_overlap(path, p.resolve()) for p in private):
            raise ValueError
    return read(path)


def read(path, *, directory=None):
    name = visible_name(path.name)
    if any(unicodedata.category(char) in {"Cf", "Cc"} for char in name):
        raise ValueError
    before = os.stat(path, dir_fd=directory, follow_symlinks=False)
    if not _readable(before) or _reparse(before):
        raise HTTPException(422, "unsupported_file")
    if os.name == "nt":
        stream = _windows_read(path)
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        stream = os.fdopen(os.open(path, flags, dir_fd=directory), "rb")
    with stream:
        opened = os.fstat(stream.fileno())
        if not _readable(opened) or _reparse(opened) or not os.path.samestat(before, opened):
            raise ValueError
        data = stream.read(opened.st_size + 1)
        if (
            len(data) != opened.st_size
            or _version(os.fstat(stream.fileno())) != _version(opened)
            or not os.path.samestat(os.stat(path, dir_fd=directory, follow_symlinks=False), opened)
        ):
            raise ValueError
    if not supported(name.rpartition(".")[2].lower(), data):
        raise HTTPException(422, "unsupported_file")
    return (_version(opened), hashlib.sha256(data).hexdigest()), data


def destination(root, name, size):
    root.check()
    if os.path.lexists(root.path / visible_name(name)):
        raise HTTPException(409, "file_exists")
    if shutil.disk_usage(root.path).free < size:
        raise HTTPException(507, "insufficient_space")


@contextmanager
def pinned(root: Root):
    # POSIX uses relative operations on the pinned directory descriptor. On
    # Windows a directory handle without FILE_SHARE_DELETE prevents replacement.
    if os.name != "nt":
        with root.open() as directory:
            yield Path(), directory.fd
        return
    import ctypes as c
    from ctypes import wintypes as w

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    create.restype = w.HANDLE
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    handle = create(str(root.path), 0x80, 3, None, 3, 0x02000000 | 0x00200000, None)
    if handle == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        root.check()
        yield root.path, None
    finally:
        kernel.CloseHandle(handle)


def publish(root, name, data, recheck):
    destination(root, name, len(data))
    with pinned(root) as (base, directory):
        temp = base / (".syncthing." + secrets.token_hex(16) + ".tmp")
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(temp, flags, 0o600, dir_fd=directory)
        original = os.fstat(fd)
        try:
            with os.fdopen(fd, "w+b") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                recheck()
                stream.seek(0)
                if stream.read(len(data) + 1) != data:
                    raise ValueError
            destination(root, name, 1)
            current = os.stat(temp, dir_fd=directory, follow_symlinks=False)
            if (
                not os.path.samestat(original, current)
                or not _readable(current)
                or _reparse(current)
            ):
                raise ValueError
            # link() is atomic, including when another writer wins the name.
            # Never fall back to a truncating copy or replace().
            try:
                os.link(
                    temp,
                    base / name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )
            except FileExistsError:
                raise HTTPException(409, "file_exists") from None
        finally:
            try:
                if os.path.samestat(
                    original, os.stat(temp, dir_fd=directory, follow_symlinks=False)
                ):
                    os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
        root.check()
        published = root.path / name
        if not os.path.samestat(original, published.lstat()) or read(published)[1] != data:
            raise ValueError
