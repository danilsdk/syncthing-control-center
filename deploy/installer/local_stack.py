"""Per-user resources for the portable distribution. No Compose or system database."""

import os
import plistlib
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import runtime
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.contracts.interfaces import SystemClock
from app.db import Database
from app.main import run_worker
from app.registry.resolver import NodeResolver
from app.syncthing_adapter import HttpAdapterFactory
from sqlalchemy import text

ROOT = Path(__file__).resolve().parent
# Login items always point to the original, stable portable launcher.
ENTRY = ROOT
DESKTOP = False
WIN = sys.platform == "win32"
LOOPBACK = "127.0.0.1"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def private_home():
    parent = (
        Path(os.environ["LOCALAPPDATA"]) if WIN else Path.home() / "Library/Application Support"
    )
    return parent / "SCC Local"


def write_private(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="wb") as file:
        file.write(value)
        file.flush()
        os.fsync(file.fileno())
    os.replace(file.name, path)


@contextmanager
def exclusive(home):
    with (home / "instance.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if WIN:
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def autostart():
    if WIN:
        directory = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
        file = directory / "Syncthing Control Center.cmd"
        args = f'"{ENTRY / "python/pythonw.exe"}" -I -B -S "{ENTRY / "launcher.py"}" --background'
        if DESKTOP:
            args += " --desktop"
        data = (
            '@echo off\r\nchcp 65001 >nul\r\nstart "" ' + args.replace("%", "%%") + "\r\n"
        ).encode()
    else:
        file = Path.home() / "Library/LaunchAgents/local.scc.launcher.plist"
        data = plistlib.dumps(
            {
                "Label": "local.scc.launcher",
                "ProgramArguments": [
                    str(ENTRY / "python/bin/python3.12"),
                    "-I",
                    "-B",
                    "-S",
                    str(ENTRY / "launcher.py"),
                    "--background",
                    *(["--desktop"] if DESKTOP else []),
                ],
                "RunAtLoad": True,
            }
        )
    return file, data


def set_autostart(enable):
    file, payload = autostart()
    if file.is_symlink() or (file.exists() and file.read_bytes() != payload):
        raise FileExistsError("An unrelated startup entry exists")
    if enable:
        file.parent.mkdir(parents=True, exist_ok=True)
        write_private(file, payload)
    else:
        file.unlink(missing_ok=True)


def pg(name):
    path = ROOT / "postgres/bin" / (name + (".exe" if WIN else ""))
    if WIN and not str(path).isascii():
        # initdb inserts its executable path into UTF-8 bootstrap SQL using
        # the Windows code page. Prefer the existing ASCII alias if available.
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
        if 0 < size < len(buffer) and buffer.value.isascii():
            alias = Path(buffer.value)
            if alias.samefile(path):
                return alias
    return path


def local_socket():
    sock = socket.socket()
    try:
        if WIN:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((LOOPBACK, 0))
        return sock
    except BaseException:
        sock.close()
        raise


def pg_run(*args):
    return subprocess.run(
        args,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=100,
        creationflags=HIDDEN,
    )


class Cluster:
    def __init__(self, home):
        self.profile = home
        self.home = home
        self.data = home / "database"
        self.key = home / "database.key"
        self.owned = False

    def init(self):
        if WIN:
            from desktop.windows_paths import postgres_home

            # Resolve lazily. Device-only profiles do not use PostgreSQL.
            self.home = postgres_home(self.profile)
            self.data = self.home / "database"
            self.key = self.home / "database.key"
        if self.data.exists():
            if not (self.data / "PG_VERSION").is_file() or not self.key.is_file():
                raise RuntimeError("Cannot initialize over an existing profile")
            return
        if not self.key.exists():
            write_private(self.key, secrets.token_urlsafe(36).encode("ascii"))
        # Windows initdb re-launches under the non-elevated user's token.
        # Stage alongside the cluster so the user's AppData permissions apply.
        new = self.home / (".new-" + secrets.token_hex(10))
        try:
            pg_run(
                pg("initdb"),
                "-D",
                new,
                "--username=scc",
                "--auth=scram-sha-256",
                "--no-locale",
                "--encoding=UTF8",
                f"--pwfile={self.key}",
            )
            with (new / "postgresql.conf").open("a", encoding="utf-8") as conf:
                conf.write(
                    "\nlisten_addresses = '127.0.0.1'\nunix_socket_directories = ''\n"
                    "max_connections = 24\ntimezone = 'UTC'\n"
                )
            new.rename(self.data)
        finally:
            if new.exists():
                shutil.rmtree(new)

    def start(self, origin):
        self.init()
        pid = self.data / "postmaster.pid"
        status = subprocess.run(
            [pg("pg_ctl"), "-D", self.data, "status"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            creationflags=HIDDEN,
        )
        if status.returncode == 0:
            port = int(pid.read_bytes().splitlines()[3])
        else:
            with local_socket() as sock:
                port = sock.getsockname()[1]
            pg_run(
                pg("pg_ctl"),
                "-D",
                self.data,
                "-l",
                self.home / "postgres.log",
                "-o",
                f"-p {port}",
                "-w",
                "-t",
                "75",
                "start",
            )
            self.owned = True
        password = self.key.read_text(encoding="ascii")
        if not password or not all(c.isalnum() or c in "-_" for c in password):
            raise ValueError("Invalid database profile")
        settings = Settings(
            database_url=f"postgresql+psycopg://scc:{password}@127.0.0.1:{port}/postgres",
            session_secret=secrets.token_urlsafe(48),
            allowed_origins=(origin,),
        )
        db = Database(settings)
        try:
            with db.engine.connect() as conn:
                # PostgreSQL on Windows may return the OS path in the system
                # code page even for a cluster using UTF-8. Fetch the original bytes.
                raw = conn.scalar(
                    text("SELECT pg_catalog.textsend(current_setting('data_directory'))")
                )
                directory = bytes(raw).decode("mbcs" if WIN else "utf-8")
                if not self.data.samefile(directory):
                    raise RuntimeError("Unexpected cluster")
            self.owned = True
            return settings
        finally:
            db.close()

    def stop(self):
        if self.owned:
            pg_run(pg("pg_ctl"), "-D", self.data, "-w", "-t", "60", "-m", "fast", "stop")
            self.owned = False


def migrate(settings):
    db = Database(settings)
    try:
        cfg = Config()
        cfg.set_main_option("script_location", str(ROOT / "library/migrations").replace("%", "%%"))
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        db.check_ready()
        return db
    except BaseException:
        db.close()
        raise


class LocalWorker(runtime.ApplicationRuntime):
    """Report readiness only after the application's database singleton lock was acquired."""

    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.thread = None

    def run(self, context):
        self.started.set()
        super().run(context)

    def start(self, settings):
        db = Database(settings)
        clock = SystemClock()
        factory = HttpAdapterFactory(
            NodeResolver(settings, db), clock=clock, transport_factory=self.transport
        )
        self.thread = threading.Thread(
            target=run_worker,
            args=(self,),
            daemon=True,
            kwargs=dict(settings=settings, database=db, clock=clock, adapters=factory),
        )
        self.thread.start()
        if not self.started.wait(10) or not self.thread.is_alive():
            raise RuntimeError("Worker startup failed")

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=20)
            if self.thread.is_alive():
                raise RuntimeError("Worker did not stop")
