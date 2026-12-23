"""Operations anchored to a verified directory descriptor in the VPS mount."""

import hashlib
import os
import stat
from contextlib import contextmanager
from datetime import UTC, datetime

from app.contracts.errors import AppError
from app.demo_files import FORMATS, MAX_FILE, MAX_FILES, STORED, conflict


def unavailable():
    return AppError(503, "storage_unavailable", "File gateway storage unavailable")


def changed():
    return AppError(409, "file_changed", "Reload the file catalog")


@contextmanager
def open_target(root, target):
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        raise unavailable()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(root, flags)
        try:
            directory = os.open(target.directory, flags, dir_fd=fd)
        finally:
            os.close(fd)
    except OSError:
        raise unavailable() from None
    try:
        info = os.fstat(directory)
        if (info.st_dev, info.st_ino) != (target.directory_device, target.directory_inode):
            raise unavailable()
        yield FileDirectory(directory)
    except OSError:
        raise unavailable() from None
    finally:
        os.close(directory)


class FileDirectory:
    def __init__(self, fd):
        self.fd = fd

    def stat(self, name):
        try:
            return os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def usage(self):
        sizes = [
            info.st_size
            for name in os.listdir(self.fd)
            if not name.startswith(".")
            and (info := self.stat(name)) is not None
            and stat.S_ISREG(info.st_mode)
        ]
        return len(sizes), sum(sizes)

    def _entries(self):
        for name in os.listdir(self.fd):
            match = STORED.fullmatch(name)
            if match is None or match[3] not in FORMATS:
                continue
            info = self.stat(name)
            if _readable(info):
                yield match, info

    def matches(self, file_id):
        return [match[0] for match, _ in self._entries() if match[2] == file_id]

    def catalog(self):
        items = []
        seen = set()
        duplicates = set()
        for index, (match, _) in enumerate(self._entries()):
            if index >= MAX_FILES:
                raise AppError(413, "storage_full", "File gateway quota reached")
            if match[2] in seen:
                duplicates.add(match[2])
                continue
            seen.add(match[2])
            try:
                item, _ = self.snapshot(match[0])
            except AppError as error:
                if error.code == "file_changed":
                    continue
                raise
            items.append(item)
        return sorted(
            (item for item in items if item["id"] not in duplicates),
            key=lambda item: (item["modified"], item["id"]),
            reverse=True,
        )

    def snapshot(self, name):
        match = STORED.fullmatch(name)
        before = self.stat(name)
        if match is None or match[3] not in FORMATS or not _readable(before):
            raise changed()
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            handle = os.open(name, flags, dir_fd=self.fd)
        except OSError:
            raise changed() from None
        with os.fdopen(handle, "rb") as source:
            opened = os.fstat(source.fileno())
            if not _readable(opened) or _version(opened) != _version(before):
                raise changed()
            content = source.read(opened.st_size + 1)
            after = self.stat(name)
            if (
                len(content) != opened.st_size
                or not _readable(after)
                or _version(after) != _version(opened)
                or _version(os.fstat(source.fileno())) != _version(opened)
            ):
                raise changed()
        item = {
            "id": match[2],
            "name": f"{match[1]}.{match[3]}",
            "filename": name,
            "size": len(content),
            "type": FORMATS[match[3]],
            "sha256": hashlib.sha256(content).hexdigest(),
            "modified": datetime.fromtimestamp(opened.st_mtime_ns // 1_000_000_000, UTC).replace(
                microsecond=opened.st_mtime_ns // 1000 % 1_000_000
            ),
        }
        return item, content

    def cleanup_temporary(self, name, temporary):
        info = self.stat(temporary)
        if info is None:
            return
        final = self.stat(name)
        same_file = final is not None and os.path.samestat(info, final)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or (info.st_nlink != 1 and not (info.st_nlink == 2 and same_file))
        ):
            raise conflict()
        os.unlink(temporary, dir_fd=self.fd)
        os.fsync(self.fd)

    def publish(self, name, temporary, content):
        self.cleanup_temporary(name, temporary)
        if self.stat(name) is not None:
            item, existing = self.snapshot(name)
            if existing != content:
                raise conflict()
            return item
        handle = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o660,
            dir_fd=self.fd,
        )
        try:
            with os.fdopen(handle, "wb") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            os.link(
                temporary,
                name,
                src_dir_fd=self.fd,
                dst_dir_fd=self.fd,
                follow_symlinks=False,
            )
        except FileExistsError:
            raise conflict() from None
        finally:
            self.cleanup_temporary(name, temporary)
        item, existing = self.snapshot(name)
        if existing != content:
            raise changed()
        return item


def _readable(info):
    return (
        info is not None
        and stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and 0 < info.st_size <= MAX_FILE
    )


def _version(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
