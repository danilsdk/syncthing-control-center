"""Private cold checkpoints for the bundled center. Called under exclusive(home)."""

import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

# Only SCC-owned settings. No session, logs, Syncthing profiles or shared folders.
SETTINGS = (
    "role",
    "database.key",
    "local-source.json",
    "center-without-source",
    "lan-enabled",
    "lan-port",
    "lan-identity.pem",
    "center-control.json",
    "pause-permissions.json",
    "desktop-alerts.json",
)
FORMAT = b"SCC cold checkpoint v1"


def check(path, directory=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Reparse point")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Expected directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected private regular file")
    return info


def present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def digest(path):
    check(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(home):
    files = {}

    def add(path, directory=False):
        info = check(path, directory)
        name = path.relative_to(home).as_posix()
        if directory:
            files[name + "/"] = None
            for child in sorted(path.iterdir()):
                add(child, stat.S_ISDIR(child.lstat().st_mode))
        else:
            files[name] = (info.st_size, info.st_mtime_ns, info.st_ino)

    data = home / "database"
    if present(data / "postmaster.pid"):
        raise ValueError("Stop PostgreSQL before copying")
    add(data, True)
    for name in SETTINGS:
        if name in {"role", "database.key"} or present(home / name):
            add(home / name)
    return files


def checkpoint(home, target, metadata):
    files = inventory(home)
    checksums = {}
    with ZipFile(target, "w", compression=ZIP_STORED) as archive:
        archive.comment = FORMAT
        for name, info in files.items():
            if info is None:
                archive.mkdir(name, mode=0o700)
                continue
            entry = ZipInfo(name)
            entry.external_attr = 0o100600 << 16
            entry.file_size = info[0]
            checksum = hashlib.sha256()
            with (home / name).open("rb") as src, archive.open(entry, "w") as dest:
                while chunk := src.read(1024 * 1024):
                    checksum.update(chunk)
                    dest.write(chunk)
            checksums[name] = checksum.hexdigest()
        record = json.dumps(dict(metadata, files=checksums), sort_keys=True).encode()
        archive.writestr("checkpoint.json", record)
    target.flush()
    os.fsync(target.fileno())
    target.seek(0)
    with ZipFile(target) as archive:
        if (
            archive.namelist() != [*files, "checkpoint.json"]
            or archive.read("checkpoint.json") != record
        ):
            raise ValueError("Checkpoint inventory mismatch")
        for name, expected in checksums.items():
            with archive.open(name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("Checkpoint mismatch")
    if inventory(home) != files:
        raise ValueError("Profile changed during copy")


class Maintenance:
    def __init__(self, home, manifest, write_private):
        self.home = home
        self.directory = home / "center-backups"
        self.path = self.directory / "state.json"
        self.write = write_private
        raw = manifest.read_bytes()
        self.build = hashlib.sha256(raw).hexdigest()
        self.versions = json.loads(raw)["versions"]
        self.postgres = self.versions["postgres"].split()[-1]
        self.directory.mkdir(mode=0o700, exist_ok=True)
        check(self.directory, True)
        self.state = dict(build=None, prepared=False, queued=False, copies={})
        if present(self.path):
            check(self.path)
            self.state = json.loads(self.path.read_bytes())
            if set(self.state) != {"build", "prepared", "queued", "copies"}:
                raise ValueError("Unknown maintenance state")
            if self.state["build"] is not None and not re.fullmatch(
                "[0-9a-f]{64}", self.state["build"]
            ):
                raise ValueError("Invalid build")
            if type(self.state["prepared"]) is not bool or type(self.state["queued"]) is not bool:
                raise ValueError("Invalid flags")
            for kind, item in self.state["copies"].items():
                if kind not in {"manual", "update"}:
                    raise ValueError("Unknown checkpoint")
                self.archive(item)
                datetime.fromisoformat(item["created"])

    def archive(self, item):
        identifier = item["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", identifier):
            raise ValueError("Invalid checkpoint")
        return self.directory / (identifier + ".zip")

    def save(self, **changes):
        check(self.directory, True)
        state = self.state | changes
        self.write(self.path, json.dumps(state).encode())
        self.state = state

    def request(self):
        if not self.state["queued"]:
            self.save(queued=True)

    def before_start(self):
        data = self.home / "database"
        version = data / "PG_VERSION"
        if present(data):
            check(data, True)
        if not present(version):
            if self.state["build"] or self.state["prepared"]:
                raise ValueError("Existing cluster missing")
            # Cluster.init rejects partial initializations without overwriting them.
            return
        check(version)
        if version.read_text("ascii").strip() != self.postgres.split(".")[0]:
            raise ValueError("Incompatible PostgreSQL major")
        copies = self.state["copies"]
        if self.state["prepared"]:
            # A previous attempt may already have migrated the database.
            # Never replace its pre-migration copy with a partially upgraded one.
            original = copies["update"]
            if digest(self.archive(original)) != original["sha256"]:
                raise ValueError("Missing or damaged pre-migration copy")
            return
        updating = self.state["build"] != self.build
        if not updating and not self.state["queued"]:
            return
        kind = "update" if updating else "manual"
        metadata = dict(
            created=datetime.now(UTC).isoformat(),
            kind=kind,
            previous=self.state["build"],
            target=self.build,
        )
        with tempfile.NamedTemporaryFile(dir=self.directory, delete_on_close=False) as temp:
            checkpoint(self.home, temp, metadata)
            temp.close()
            item = dict(created=metadata["created"], sha256=digest(Path(temp.name)))
            dest = self.archive(item)
            if present(dest):
                raise FileExistsError
            Path(temp.name).rename(dest)
        try:
            self.save(copies=copies | {kind: item}, queued=False, prepared=updating)
        except Exception:
            dest.unlink()
            raise
        if kind in copies:
            old = self.archive(copies[kind])
            try:
                if digest(old) == copies[kind]["sha256"]:
                    old.unlink()
            except (OSError, ValueError):
                # Preserve unrecognized or inaccessible files. Never clean the directory.
                pass

    def ready(self):
        if self.state["prepared"] or self.state["build"] != self.build:
            self.save(build=self.build, prepared=False)

    def status(self):
        copies = {}
        for kind, item in self.state["copies"].items():
            try:
                check(self.archive(item))
                copies[kind] = item["created"]
            except (OSError, ValueError):
                copies[kind] = None
        return dict(
            build=self.build,
            version=self.versions["syncthing-control-center"],
            postgres=self.postgres,
            bundled_syncthing=self.versions.get("syncthing"),
            queued=self.state["queued"],
            copies=copies,
        )
