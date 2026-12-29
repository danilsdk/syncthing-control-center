"""Cold restore under the launcher's profile lock. No public API or external archives."""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import time
from http.client import HTTPConnection
from urllib.parse import urlsplit
from zipfile import ZIP_STORED, ZipFile

from maintenance import FORMAT, SETTINGS, check, digest, present

# Keep role in place even during a crash so the launcher never offers a fresh install.
COMPONENTS = ("database", *(name for name in SETTINGS if name != "role"))
RESERVE = 64 * 1024**2


class NoSpace(ValueError):
    pass


def private_dir(path):
    path.mkdir(mode=0o777 if os.name == "nt" else 0o700)


def inspect(service, kind, expected, target=None):
    item = service.state["copies"][kind]
    path = service.archive(item)
    check(service.directory, True)
    info = check(path)
    if expected != item["sha256"]:
        raise ValueError("Selection changed")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Archive changed")
        with ZipFile(stream) as archive:
            if archive.comment != FORMAT or archive.getinfo("checkpoint.json").file_size > 16 << 20:
                raise ValueError("Unknown format")
            seen = set()
            names = set()
            size = 0
            for entry in archive.infolist():
                name = entry.filename
                parts = name.removesuffix("/").split("/")
                mode = entry.external_attr >> 16
                if (
                    entry.orig_filename != name
                    or name.casefold() in seen
                    or entry.compress_type != ZIP_STORED
                    or entry.flag_bits & 1
                    or entry.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or entry.file_size != entry.compress_size
                    or name.casefold() == "database/postmaster.pid"
                    or any(
                        not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", s)
                        or s.endswith(".")
                        or re.fullmatch(r"(?i)(con|aux|prn|nul|com\d|lpt\d)(\..*)?", s)
                        for s in parts
                    )
                    or (parts[0] != "database" and name not in (*SETTINGS, "checkpoint.json"))
                    or (len(parts) > 1 and "/".join(parts[:-1]) + "/" not in names)
                    or (entry.is_dir() and (entry.file_size or not stat.S_ISDIR(mode)))
                    or (not entry.is_dir() and stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                ):
                    raise ValueError("Unsafe entry")
                seen.add(name.casefold())
                names.add(name)
                size += entry.file_size
            if (
                size > info.st_size
                or not {
                    "database/",
                    "database/PG_VERSION",
                    "database/global/pg_control",
                    "database/base/",
                    "database/pg_wal/",
                    "database.key",
                    "role",
                }
                <= names
            ):
                raise ValueError("Incomplete cluster")
            record = json.loads(archive.read("checkpoint.json"))
            files = {n for n in names if not n.endswith("/")} - {"checkpoint.json"}
            if (
                record["kind"] != kind
                or record["created"] != item["created"]
                or not isinstance(record["files"], dict)
                or set(record["files"]) != files
                or archive.read("role") != b"center"
                or archive.read("database/PG_VERSION").decode("ascii").strip()
                != service.postgres.split(".")[0]
            ):
                raise ValueError("Incompatible checkpoint")
            if target is None:
                return
            if shutil.disk_usage(target).free < size + 4096 * len(names) + RESERVE:
                raise NoSpace
            for entry in archive.infolist():
                if entry.filename == "checkpoint.json":
                    continue
                dest = target / entry.filename
                if entry.is_dir():
                    private_dir(dest)
                    continue
                with archive.open(entry) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out, length=1024**2)
                    out.flush()
                    os.fsync(out.fileno())
                if digest(dest) != record["files"][entry.filename]:
                    raise ValueError("File mismatch")


def choices(service):
    result = []
    for kind, item in service.state["copies"].items():
        try:
            inspect(service, kind, item["sha256"])
            compatible = True
        except Exception:
            compatible = False
        result.append(dict(kind=kind, compatible=compatible, **item))
    return dict(postgres=service.postgres, copies=result)


def confirm_ready(state):
    """Observe the mounted API and the singleton twice before committing the switch."""
    from sqlalchemy import text

    for attempt in range(2):
        if attempt:
            time.sleep(0.35)
        connection = HTTPConnection("127.0.0.1", urlsplit(state.origin).port, timeout=8)
        try:
            connection.request("GET", "/health/ready")
            response = connection.getresponse()
            if response.status != 200 or json.loads(response.read()) != {"status": "ok"}:
                raise RuntimeError("API not ready")
        finally:
            connection.close()
        with state.db.engine.connect() as conn:
            count = conn.scalar(
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                    "AND classid = 1935893248 AND objid = 1 AND objsubid = 2 "
                    "AND database = (SELECT oid FROM pg_database WHERE datname=current_database())"
                )
            )
        state.observe()
        if count != 1 or state.stage != "ready":
            raise RuntimeError("Services not ready")


def verify_owner(directory, origin, password):
    from app.db import Database
    from app.registry.admin import AdminStore
    from app.registry.security import PasswordHasher
    from local_stack import Cluster

    cluster = Cluster(directory)
    try:
        db = Database(cluster.start(origin))
        try:
            owner = AdminStore(db).administrator()
            if (
                not owner
                or not owner.is_active
                or not PasswordHasher().verify(password, owner.password_hash)
            ):
                raise PermissionError
        finally:
            db.close()
    finally:
        cluster.stop()


class Switch:
    """A write-ahead record and disjoint slots make each rename replayable."""

    def __init__(self, home, write):
        self.home = home
        self.write = write
        self.path = home / "recovery.json"

    def record(self, phase):
        self.write(self.path, json.dumps({"id": self.id, "phase": phase}).encode())
        self.phase = phase

    def locate(self, identifier):
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            raise ValueError("Invalid transaction")
        self.id = identifier
        self.root = self.home / ("recovery-" + self.id)
        self.old = self.root / "previous"
        self.new = self.root / "candidate"
        self.rejected = self.root / "rejected"

    def create(self):
        if present(self.path):
            raise ValueError("Operation in progress")
        self.locate(secrets.token_hex(16))
        for path in (self.root, self.old, self.new, self.rejected):
            private_dir(path)
        self.record("checking")

    def load(self):
        check(self.path)
        data = json.loads(self.path.read_bytes())
        self.locate(data["id"])
        self.phase = data["phase"]
        for path in (self.root, self.old, self.new, self.rejected):
            check(path, True)

    def discard(self, origin):
        # A terminated launcher may have left its verification postgres running.
        if present(self.new / "database/postmaster.pid"):
            from local_stack import Cluster

            cluster = Cluster(self.new)
            cluster.start(origin)
            cluster.stop()
        self.path.unlink()
        shutil.rmtree(self.root)

    def apply(self):
        if self.phase == "checking":
            if present(self.home / "database/postmaster.pid"):
                raise ValueError("Cluster still running")
            for name in COMPONENTS:
                if present(self.home / name):
                    check(self.home / name, name == "database")
            self.record("saving")
        if self.phase == "saving":
            self.move(self.home, self.old)
            self.record("installing")
        if self.phase == "installing":
            self.move(self.new, self.home)
            self.record("testing")
        if self.phase != "testing":
            raise ValueError("Invalid restore phase")

    @staticmethod
    def move(src, dest):
        if present(src / "database/postmaster.pid"):
            raise ValueError("Running cluster")
        for name in COMPONENTS:
            if present(src / name):
                check(src / name, name == "database")
                if present(dest / name):
                    raise FileExistsError
                (src / name).rename(dest / name)

    def rollback(self):
        if self.phase in ("installing", "testing"):
            self.record("rejecting")
        if self.phase == "rejecting":
            self.move(self.home, self.rejected)
            self.record("restoring")
        if self.phase in ("saving", "restoring"):
            self.move(self.old, self.home)
            self.path.unlink()
        else:
            raise ValueError("Unknown rollback phase")


def recover(state, selection=None):
    tx = Switch(state.home, state.write)
    was_ready = bool(state.api and state.worker and state.alerts)
    problem = "restore"
    try:
        if selection:
            kind, expected, password = selection
            tx.create()
            inspect(state.maintenance, kind, expected, tx.new)
            verify_owner(tx.new, state.origin, password)
            # Do not silently reconnect a different local Syncthing.
            pinned = state.home / "local-source.json"
            if present(pinned) and digest(pinned) != digest(tx.new / pinned.name):
                raise ValueError("Source changed")
        else:
            tx.load()
            if tx.phase == "checking":
                tx.discard(state.origin)
                state.operation = "restore"
                state.prepare(state.source.center_startup_choice())
                return
            if tx.phase in {"rejecting", "restoring"}:
                tx.rollback()
                state.operation = "restore"
                state.prepare(state.source.center_startup_choice())
                return
        state.close()
        tx.apply()
        state.start_center(state.source.center_startup_choice(), restoring=True)
        confirm_ready(state)
        state.maintenance.save(build=state.maintenance.build, prepared=False, queued=False)
        tx.path.unlink()
        state.operation = "restored"
        return
    except PermissionError:
        problem = "denied"
    except NoSpace:
        problem = "space"
    except Exception:
        pass
    try:
        if present(tx.path):
            tx.load()
            if tx.phase == "checking":
                tx.discard(state.origin)
                if was_ready and state.api and state.worker and state.alerts:
                    state.stage = "ready"
                    state.operation = problem
                    return
            else:
                state.close()
                tx.rollback()
        elif was_ready and state.api and state.worker and state.alerts:
            state.stage, state.operation = "ready", problem
            return
    except Exception:
        problem = "interrupted"
    state.stage, state.failure, state.operation = "failed", "checkpoint", problem
