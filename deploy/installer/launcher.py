"""Entry point executed with the packaged interpreter and -I -B -S."""

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import sys
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "library"), str(ROOT / "tls")]
for name in list(os.environ):
    if name.startswith(("SCC_", "PG", "PYTHON", "UVICORN_")):
        del os.environ[name]
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")

from lan_center import Hub  # noqa: E402
from lan_device import Device  # noqa: E402
from local_stack import (  # noqa: E402
    HIDDEN,
    LOOPBACK,
    Cluster,
    LocalWorker,
    exclusive,
    local_socket,
    migrate,
    pg,
    private_home,
    write_private,
)
from local_syncthing import REF, LocalSyncthing, SetupIssue  # noqa: E402
from panel import serve  # noqa: E402
from session_file import read_session  # noqa: E402


def check():
    from importlib.metadata import version

    from app.main import create_app

    from agent.__main__ import main as agent_main

    if sys.version_info[:2] != (3, 12) or not (ROOT / "ui/index.html").is_file():
        raise RuntimeError("Missing supported Python or UI")
    if not callable(agent_main) or not create_app().routes:
        raise RuntimeError("Incomplete application")
    versions = {k: version(k) for k in ("syncthing-control-center", "psycopg", "uvicorn")}
    versions["python"] = sys.version.split()[0]
    for binary in ("postgres", "initdb", "pg_ctl"):
        versions[binary] = subprocess.check_output(
            [pg(binary), "--version"],
            text=True,
            timeout=10,
            creationflags=HIDDEN,
        ).strip()
    print(json.dumps(versions))


class Installation:
    def __init__(self, home, origin, isolated):
        self.home = home
        self.isolated = isolated
        self.origin = origin
        self.operation = None
        self.removal = None
        self.restart = None
        self.trial = None
        self.write = write_private
        self.token = secrets.token_urlsafe(32)
        self.cluster = Cluster(home)
        self.source = LocalSyncthing(home, isolated)
        self.hub = self.device = self.target = self.link_error = None
        self.lan = (ROOT / "tls").is_dir() and (ROOT / "syncthing").is_dir()
        self.worker = None
        self.alerts = None
        self.db = None
        self.api = None
        self.agent = None
        self.task = None
        self.role_file = home / "role"
        self.role = self.role_file.read_text("ascii") if self.role_file.exists() else None
        if self.role not in (None, "center", "device", "receiving", "retired"):
            raise ValueError("Invalid SCC profile")
        self.stage = "choose"
        self.failure = None

    def close(self):
        if self.device:
            self.device.close()
            self.device = None
        if self.hub:
            self.hub.close()
            self.hub = None
        if self.agent and self.agent.poll() is None:
            self.agent.terminate()
            self.agent.wait(timeout=15)
        if self.alerts:
            self.alerts.close()
            self.alerts = None
        if self.worker:
            self.worker.close()
        # The mounted API does not run its own FastAPI lifespan.
        if self.api and self.api.state.adapters is not None:
            self.api.state.adapters.close()
        if self.db:
            self.db.close()
        self.api = self.db = self.agent = self.worker = None
        self.source.close()
        self.cluster.stop()

    def start_agent(self, choice):
        from agent.profile import default_home, load_profile

        self.stage = "agent"
        home = self.home / "agent" if self.isolated else default_home()
        if not (home / "profile.json").is_file():
            device = Device(self)
            if not self.lan or not (device.path.is_file() or self.target):
                self.stage = "invitation"
                return
            if choice == "skip":
                self.target = None
                self.stage = "invitation"
                return
            if not self.prepare_source(choice):
                return
            self.device = device
            try:
                device.begin(self.target)
            except Exception:
                self.link_error = "unavailable"
                self.close()
                self.stage = "invitation"
                return
            self.stage = "paired" if device.thread else "verify"
            return
        load_profile(home / "profile.json")
        self.agent = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", ROOT / "launcher.py", "--agent", home],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=HIDDEN,
        )
        self.stage = "device"

    def prepare_source(self, choice):
        from app.contracts.interfaces import AdapterError

        self.stage = "connecting"
        try:
            self.source.prepare(choice)
            # Save the choice before a fallible database start. A pinned
            # identity still takes precedence on every restart or retry.
            if self.role == "center" and choice == "skip":
                self.source.remember_skip()
        except SetupIssue as exc:
            self.source.problem = None if str(exc) == "choose" else str(exc)
            self.source.close()
            self.stage = "source"
            return False
        except Exception as exc:
            self.source.problem = exc.code.value if isinstance(exc, AdapterError) else "profile"
            self.source.close()
            self.stage = "source"
            return False
        return True

    def start_center(self, choice, *, restoring=False):
        from app.api.access import local_observers, prepare_local_observers
        from app.main import create_app
        from app.registry.admin import AdminStore
        from fastapi.staticfiles import StaticFiles
        from local_alerts import LocalAlerts
        from maintenance import Maintenance

        self.stage = "checkpoint"
        self.maintenance = Maintenance(self.home, ROOT / "manifest.json", write_private)
        if not restoring:
            self.maintenance.before_start()
        if not self.prepare_source(choice):
            return
        self.stage = "database"
        settings = self.cluster.start(self.origin)
        self.stage = "migrations"
        self.db = migrate(settings)
        self.stage = "registering"
        # create_app constructs the read adapter factory only for known connections.
        # Registration alone would leave the registry unable to refresh expired data.
        if self.source.settings is not None:
            settings.connections[REF] = self.source.settings
        self.api = create_app(settings, self.db, routers=(local_observers,))
        prepare_local_observers(self.api.state)
        try:
            self.source.register(self.api.state.registry)
        except Exception as exc:
            self.source.problem = str(exc) if isinstance(exc, SetupIssue) else "registration"
            self.close()
            self.stage = "source"
            return
        self.stage = "worker"
        self.worker = LocalWorker()
        self.worker.start(settings)
        self.alerts = LocalAlerts(self.api.state, self.home)
        self.stage = "api"
        self.api.mount("/", StaticFiles(directory=ROOT / "ui", html=True))
        if self.lan:
            self.hub = Hub(self)
        stage = "owner" if AdminStore(self.db).administrator() is None else "ready"
        # LocalWorker.start already waits for the singleton and checks its thread.
        # LocalAlerts starts asynchronously and needs its own readiness check.
        if not self.alerts.thread.is_alive():
            raise RuntimeError("Notification service unavailable")
        self.stage = "checkpoint"
        if not restoring:
            self.maintenance.ready()
        self.stage = stage

    def prepare(self, choice):
        from desktop.windows_paths import UnsupportedProfilePath

        try:
            self.close()
            if self.role == "center":
                self.start_center(choice)
            elif self.role == "device":
                self.start_agent(choice)
            else:
                raise ValueError("Invalid role")
        except Exception as error:
            self.failure = (
                "database_path" if isinstance(error, UnsupportedProfilePath) else self.stage
            )
            try:
                self.close()
            finally:
                self.stage = "failed"

    def start(self, role, choice=None):
        if self.task and not self.task.done():
            return
        if role not in ("center", "device") or (self.role and self.role != role):
            raise ValueError("Invalid role")
        if not self.role:
            write_private(self.role_file, role.encode("ascii"))
            self.role = role
        self.stage = "starting"
        self.link_error = None
        self.failure = None
        self.task = asyncio.create_task(asyncio.to_thread(self.prepare, choice))

    def observe(self):
        if self.stage in {"owner", "ready"} and not (
            self.worker.thread.is_alive() and self.alerts.thread.is_alive()
        ):
            self.stage, self.failure = "failed", "worker"
        if self.stage == "device" and self.agent.poll() is not None:
            self.stage, self.failure = "failed", "agent"

    def restore(self, selection=None):
        from recovery import recover

        self.stage, self.operation, self.failure = "recovering", "recovering", None
        self.task = asyncio.create_task(asyncio.to_thread(recover, self, selection))

    def resume(self):
        from maintenance import present
        from transfer import resume

        if resume(self):
            return
        if self.role == "center" and present(self.home / "recovery.json"):
            self.restore()
            return
        self.operation = None
        choice = self.source.center_startup_choice() if self.role == "center" else None
        self.start(self.role, choice)

    @asynccontextmanager
    async def lifespan(self, app):
        from update import finish, read

        async def watch():
            await self.task
            if self.stage != "ready":
                self.operation = None
                if self.trial:
                    self.exit_server()
                return
            try:
                await asyncio.to_thread(finish, self, self.trial)
            except Exception:
                if self.trial:
                    self.exit_server()
                else:
                    self.operation = None
                    self.stage, self.failure = "failed", "api"

        watcher = None
        if self.trial:
            self.operation = "updating"
            self.start("center", self.source.center_startup_choice())
            watcher = asyncio.create_task(watch())
        elif self.role or (self.home / "incoming.sccmove").exists():
            self.resume()
            if self.role == "center" and read(self.home).get("result") and not self.operation:
                self.operation = "updating"
                watcher = asyncio.create_task(watch())
        try:
            yield
        finally:
            if watcher:
                await watcher
            if self.task:
                await self.task
            self.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--isolated-profile", type=Path)
    parser.add_argument("--agent", type=Path)
    parser.add_argument("--trial")
    parser.add_argument("--entry", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.check:
        check()
        return
    if args.agent:
        from agent.__main__ import main as agent_main

        sys.argv = ["agent", "--home", str(args.agent), "run"]
        raise SystemExit(agent_main())

    profile = args.isolated_profile or private_home()
    if args.desktop and (profile.is_symlink() or profile.is_junction()):
        raise ValueError("Unexpected desktop profile link")
    home = profile.resolve()
    home.mkdir(mode=0o777 if os.name == "nt" else 0o700, parents=True, exist_ok=True)
    import local_stack
    from update import supervise

    local_stack.ENTRY = args.entry.resolve(strict=True)
    local_stack.DESKTOP = args.desktop

    while restart := run_profile(home, args):
        kit, trial = restart
        if kit and supervise(kit, home, args, trial):
            return
        args.trial = None
        if not args.isolated_profile and not args.desktop:
            args.background = False


def run_profile(home, args):
    from update import route

    session = home / "session"
    with exclusive(home) as acquired:
        if not acquired:
            if args.desktop:
                # The native host alone can authenticate the running generation.
                return
            if not args.background:
                try:
                    url = read_session(session)
                except FileNotFoundError:
                    # The other instance has already released its handoff.
                    return
                webbrowser.open(url)
            return
        selected = route(home, ROOT, args.trial)
        if selected:
            return selected, None
        with local_socket() as sock:
            origin = f"http://{LOOPBACK}:{sock.getsockname()[1]}"
            import local_stack
            from maintenance import digest
            from removal import clean_cache, close_session, handoff

            try:
                clean_cache(home)
            except (OSError, ValueError):
                # An in-use or changed temporary kit must be left alone.
                pass
            state = Installation(home, origin, args.isolated_profile is not None)
            try:
                state.entry_build = digest(getattr(local_stack, "ENTRY", ROOT) / "manifest.json")
            except (OSError, ValueError):
                state.entry_build = None
            state.removal_pending = (home / "removal-pending.json").exists()
            state.trial = args.trial
            if args.desktop:
                from desktop.channel import publish

                with publish(state):
                    serve(state, sock, None)
            else:
                url = origin + "/setup/#" + state.token
                write_private(session, url.encode("ascii"))
                try:
                    serve(state, sock, None if args.background else url)
                finally:
                    close_session(session, url)
            if state.removal:
                handoff(state)
            return state.restart


if __name__ == "__main__":
    main()
