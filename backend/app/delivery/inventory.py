"""Observe stable regular files within the already verified file gateway directory."""

import base64
import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import PurePath

from app.demo_files import FORMATS, MAX_FILE, MAX_FILES, QUOTA


class InventoryLimit(Exception):
    pass


@dataclass(frozen=True)
class Snapshot:
    filename: str
    size: int
    sha256: str
    blocks_hash: str
    fingerprint: tuple[int, int, int, int, int]


def _candidate(name):
    if name.startswith(".") or "\\" in name or any(ord(char) < 32 for char in name):
        return False
    try:
        return len(name.encode("utf-8")) <= 255 and PurePath(name).suffix[1:].lower() in FORMATS
    except UnicodeEncodeError:
        return False


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _readable(info):
    return (
        info is not None
        and stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and 0 < info.st_size <= MAX_FILE
    )


def _snapshot(directory, name, before):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        handle = os.open(name, flags, dir_fd=directory.fd)
    except FileNotFoundError:
        return None
    with os.fdopen(handle, "rb") as source:
        opened = os.fstat(source.fileno())
        if not _readable(opened) or _version(opened) != _version(before):
            return None
        whole, blocks = hashlib.sha256(), hashlib.sha256()
        bytes_read = 0
        # The supported file size uses Syncthing's 128 KiB block layout.
        while bytes_read < opened.st_size:
            chunk = source.read(min(128 * 1024, opened.st_size - bytes_read))
            if not chunk:
                return None
            bytes_read += len(chunk)
            whole.update(chunk)
            blocks.update(hashlib.sha256(chunk).digest())
        after = directory.stat(name)
        if (
            not _readable(after)
            or _version(opened) != _version(after)
            or _version(opened) != _version(os.fstat(source.fileno()))
        ):
            return None
        return Snapshot(
            name,
            bytes_read,
            whole.hexdigest(),
            base64.b64encode(blocks.digest()).decode("ascii"),
            _version(opened),
        )


def inventory(directory, previous=None):
    """Return all eligible names, including files that changed while inspected."""
    previous = previous or {}
    candidates = {}
    total = 0
    for name in sorted(os.listdir(directory.fd)):
        if not _candidate(name):
            continue
        info = directory.stat(name)
        if _readable(info):
            total += info.st_size
            if len(candidates) >= MAX_FILES or total > QUOTA:
                raise InventoryLimit()
            candidates[name] = info

    found = {}
    for name, info in candidates.items():
        cached = previous.get(name)
        if cached is not None and cached.fingerprint == _version(info):
            found[name] = cached
        else:
            found[name] = _snapshot(directory, name, info)
    return found
