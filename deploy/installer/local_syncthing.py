"""Local setup only. Never spawn, edit or stop a user's own Syncthing."""

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import uuid4

from app.config import ConnectionSettings
from app.contracts.dto import NodeCreate
from app.contracts.interfaces import AdapterError
from app.models import ManagedNode
from app.registry.resolver import configured_connection
from app.syncthing_adapter import HttpSyncthingAdapter
from bundle import VERSION, verified_binary
from local_stack import HIDDEN, ROOT, local_socket, private_home, write_private
from pydantic import SecretStr
from sqlalchemy import select

REF = "scc-local"
NAME = "Этот компьютер"
ID = re.compile(r"[A-Z2-7]{7}(?:-[A-Z2-7]{7}){7}")


class SetupIssue(Exception):
    """Only fixed, local error codes may cross the setup boundary."""


def exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        # A profile with denied access must not be treated as an empty location.
        pass
    return True


def regular(path):
    if path.is_symlink() or path.is_junction():
        raise SetupIssue("profile")
    return path


def native(worker=False):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ST")}
    if worker:
        # Own the v2.1.7 worker itself, not its restart monitor.
        env["STMONITORED"] = "yes"
    return dict(
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if worker else subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=HIDDEN,
    )


def initialize(binary, home, isolated):
    # Generate only in an empty staging directory. Never regenerate missing keys in place.
    with tempfile.TemporaryDirectory(dir=home.parent) as tmp:
        stage = Path(tmp)
        subprocess.run(
            [binary, "generate", "--home", stage, "--no-port-probing"],
            timeout=30,
            check=True,
            **native(),
        )
        config = stage / "config.xml"
        doc = ET.parse(config)
        root = doc.getroot()
        for folder in root.findall("folder"):
            root.remove(folder)
        with local_socket() as gui, local_socket() as sync:
            root.find("gui/address").text = f"127.0.0.1:{gui.getsockname()[1]}"
            options = root.find("options")
            for key, value in {
                "globalAnnounceEnabled": "false",
                "localAnnounceEnabled": "false" if isolated else "true",
                "natEnabled": "false",
                "relaysEnabled": "false",
                "urAccepted": "-1",
                "crashReportingEnabled": "false",
                "startBrowser": "false",
                "autoUpgradeIntervalH": "0",
            }.items():
                field = options.find(key)
                if field is None:
                    field = ET.SubElement(options, key)
                field.text = value
            for addr in options.findall("listenAddress"):
                options.remove(addr)
            host = "127.0.0.1" if isolated else "0.0.0.0"
            ET.SubElement(options, "listenAddress").text = f"tcp://{host}:{sync.getsockname()[1]}"
        doc.write(config, encoding="utf-8")
        (stage / "scc-owned").write_bytes(b"1")
        if exists(home):
            raise SetupIssue("profile")
        stage.rename(home)


def connection(binary, home, pinned):
    regular(home)
    config = regular(home / "config.xml")
    for name in ("cert.pem", "key.pem"):
        if not regular(home / name).is_file():
            raise SetupIssue("profile")
    if not config.is_file() or config.stat().st_size > 8 * 1024 * 1024:
        raise SetupIssue("profile")
    gui = ET.parse(config).find("gui")
    if gui is None or gui.get("enabled") != "true" or gui.get("tls", "false") != "false":
        raise SetupIssue("unsupported")
    address = gui.findtext("address", "")
    match = re.fullmatch(r"127\.0\.0\.1:([1-9][0-9]{0,4})", address)
    if not match or int(match[1]) > 65535:
        raise SetupIssue("unsupported")
    device = (
        subprocess.run([binary, "device-id", "--home", home], timeout=10, check=True, **native())
        .stdout.decode("ascii")
        .strip()
    )
    if not ID.fullmatch(device) or (pinned is not None and pinned != device):
        raise SetupIssue("identity_mismatch")
    return ConnectionSettings(
        base_url=SecretStr("http://" + address),
        api_key=SecretStr(gui.findtext("apikey", "")),
        expected_device_id=device,
        display_name=NAME,
        allow_commands=False,
    )


def port_available(settings):
    # A previous launch may still be serving this profile. Probe it instead of spawning.
    port = int(settings.base_url.get_secret_value().rsplit(":", 1)[1])
    with socket.socket() as sock:
        try:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            elif sys.platform == "darwin":
                # Match the Syncthing listener on restart. A closed TCP session
                # in TIME_WAIT alone does not mean a live service owns the port.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            if sys.platform == "darwin":
                # Require exclusive listening, not just a successful bind.
                sock.listen(1)
        except OSError:
            return False
    return True


def check_service(settings):
    adapter = HttpSyncthingAdapter(
        configured_connection(settings, uuid4()), expected_device_id=settings.expected_device_id
    )
    try:
        if not adapter.check_local_version(VERSION):
            raise SetupIssue("version")
        adapter.read_system()
    finally:
        adapter.close()


class LocalSyncthing:
    def __init__(self, home, isolated):
        self.isolated = isolated
        self.selection = home / "local-source.json"
        self.skipped = home / "center-without-source"
        self.paths = {
            "standard": (home if isolated else private_home().parent) / "Syncthing",
            "legacy": (home if isolated else Path.home()) / ".config/syncthing",
            "managed": home / "local-sync",
        }
        self.child = None
        self.problem = None
        self.active = None
        self.settings = None
        self.last_check = 0

    def center_startup_choice(self):
        # Never mask a previously pinned or inaccessible profile.
        if self.skipped.is_file() and not exists(self.selection):
            return "skip"
        return None

    def remember_skip(self):
        if not exists(self.selection) and not exists(self.skipped):
            write_private(self.skipped, b"1")

    def can_connect(self):
        return not self.active and (exists(self.selection) or exists(ROOT / "syncthing"))

    def choices(self):
        if exists(self.selection):
            return ["resume", "skip"]
        found = [k for k, path in self.paths.items() if k != "managed" and exists(path)]
        return [*found, "managed", "skip"]

    def close(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()
            self.child.wait(timeout=15)
        self.child = self.settings = self.active = None

    def prepare(self, choice):
        self.problem = None
        if choice == "skip":
            return
        saved = exists(self.selection)
        # Distributions without the optional native component retain the A22 flow.
        if not self.can_connect():
            return
        if choice is None:
            if not saved:
                raise SetupIssue("choose")
            choice = "resume"
        if choice not in self.choices():
            raise SetupIssue("profile")
        try:
            binary = verified_binary(ROOT)
        except (ValueError, KeyError, TypeError, OSError):
            raise SetupIssue("bundle") from None
        pinned = None
        if saved:
            data = json.loads(regular(self.selection).read_bytes())
            choice, pinned = data["source"], data["device"]
            if choice not in self.paths or not ID.fullmatch(pinned):
                raise SetupIssue("profile")
        path = self.paths[choice]
        if choice == "managed":
            if not saved and not exists(path):
                initialize(binary, path, self.isolated)
            if regular(regular(path) / "scc-owned").read_bytes() != b"1":
                raise SetupIssue("profile")
        settings = connection(binary, path, pinned)
        if choice != "managed" or not port_available(settings):
            check_service(settings)
        else:
            self.child = subprocess.Popen(
                [binary, "serve", "--home", path, "--no-browser", "--no-restart", "--no-upgrade"],
                **native(worker=True),
            )
            deadline = time.monotonic() + 20
            while True:
                if self.child.poll() is not None:
                    raise SetupIssue("startup")
                try:
                    check_service(settings)
                    break
                except AdapterError as error:
                    if error.code not in ("unreachable", "timeout") or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)
        self.active, self.settings = choice, settings
        self.last_check = time.monotonic()

    def register(self, registry):
        if self.settings is None:
            return
        device = self.settings.expected_device_id
        with registry.database.session() as db:
            current = db.scalar(select(ManagedNode).where(ManagedNode.connection_ref == REF))
            if current is not None and current.syncthing_device_id != device:
                raise SetupIssue("identity_mismatch")
        registry.settings.connections[REF] = self.settings
        if current is None:
            registry.register(NodeCreate(connection_ref=REF, display_name=NAME))
        self.remember()
        self.skipped.unlink(missing_ok=True)

    def remember(self):
        device = self.settings.expected_device_id
        if not exists(self.selection):
            write_private(
                self.selection,
                json.dumps({"source": self.active, "device": device}).encode("ascii"),
            )

    def observe(self):
        settings = self.settings
        if not settings or time.monotonic() - self.last_check < 5:
            return
        self.last_check = time.monotonic()
        try:
            check_service(settings)
            problem = None
        except AdapterError as exc:
            problem = exc.code.value
        except SetupIssue as exc:
            problem = str(exc)
        except Exception:
            problem = "profile"
        if self.settings is settings:
            self.problem = problem

    def status(self, stage):
        return {
            "source": self.active,
            "problem": self.problem,
            "choices": self.choices() if stage == "source" else [],
            "capabilities": ["observe"] if self.active and not self.problem else [],
        }
