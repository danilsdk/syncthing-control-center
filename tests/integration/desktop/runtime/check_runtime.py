"""Black-box check of disposable desktop profiles. Never accepts an existing profile."""

import argparse
import hmac
import json
import os
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HOST = "127.0.0.1"
MARKER = "desktop-v1"
PROBE = """
import runpy, sys, webbrowser
from pathlib import Path
def blocked(*args, **kwargs):
    (Path(sys.argv[1]) / 'browser-attempt').touch()
    raise RuntimeError('Unexpected browser')
webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = blocked
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def wait_for(probe, timeout=100):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with suppress(ConnectionError, FileNotFoundError, PermissionError, TimeoutError):
            if found := probe():
                return found
        time.sleep(0.15)
    raise RuntimeError("Desktop did not reach expected state")


def descriptor(home):
    raw = (home / "desktop.json").read_bytes()
    if os.name == "nt":
        assert b'"key"' not in raw
        module = runpy.run_path(str(ROOT / "deploy/installer/desktop/channel.py"))
        raw = module["protect_windows"](raw, decrypt=True)
    data = json.loads(raw)
    assert data["v"] == 1 and data["profile"] == (home / "desktop.id").read_text("ascii")
    assert not (home / "session").exists()
    return data


class Native:
    """Independent host implementation, including validation before client proof."""

    def __init__(self, record):
        self.record = record
        self.port = record["port"]
        self.origin = f"http://{HOST}:{self.port}"
        self.cookies = {}
        self.csrf = ""

    def call(self, path, body=None, *, extra=None, expected=200, native=False, auth=True):
        headers = {} if native else {"Origin": self.origin, "X-SCC-Setup": MARKER}
        if auth:
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            if self.csrf:
                headers["X-CSRF-Token"] = self.csrf
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        headers.update(extra or {})
        conn = HTTPConnection(HOST, self.port, timeout=90)
        try:
            conn.request("GET" if body is None else "POST", path, body, headers)
            reply = conn.getresponse()
            data = reply.read()
            assert reply.status == expected, (path, reply.status, expected)
            for name, value in reply.getheaders():
                if name.lower() == "set-cookie":
                    k, _, v = value.partition(";")[0].partition("=")
                    self.cookies[k] = v
            return data
        finally:
            conn.close()

    def connect(self):
        client = secrets.token_hex(16)
        headers = {"X-SCC-Client": client}
        hello = json.loads(self.call("/_desktop/hello", b"", extra=headers, native=True))
        assert hello["v"] == 1

        def sign(purpose):
            line = "|".join(
                [
                    "SCC",
                    "1",
                    purpose,
                    self.record["profile"],
                    self.record["generation"],
                    str(self.port),
                    client,
                    hello["server"],
                ]
            )
            return hmac.digest(bytes.fromhex(self.record["key"]), line.encode(), "sha256").hex()

        if not hmac.compare_digest(hello["proof"], sign("server")):
            raise ValueError("Untrusted service")
        headers.update({"X-SCC-Server": hello["server"], "X-SCC-Proof": sign("client")})
        for expected in (204, 403):
            self.call("/_desktop/connect", b"", extra=headers, expected=expected, native=True)
        self.cookies["scc_window"] = sign("window")
        context = json.loads(self.call("/_desktop/context"))
        assert context["generation"] == self.record["generation"]
        assert context["profile"] == self.record["profile"]
        return self

    def state(self):
        return json.loads(self.call("/setup/state"))

    def change(self, action):
        self.call("/setup/" + action, {}, expected=204)

    def login(self, account):
        self.csrf = json.loads(self.call("/api/auth/login", account))["csrf_token"]


def launch(kit, home, background=False, *, windows_default=False):
    python = kit / ("python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12")
    command = [
        python,
        "-I",
        "-B",
        "-S",
        "-c",
        PROBE,
        home.parent,
        kit / "launcher.py",
        "--desktop",
    ]
    env = dict(os.environ, PATH=os.defpath)
    if windows_default:
        if os.name != "nt" or home.name != "SCC Local":
            raise ValueError("Expected disposable Windows application data directory")
        # Only the child sees these paths. Keep the Startup folder, legacy
        # Syncthing profile and default SCC profile inside the same test root.
        root = str(home.parent.resolve(strict=True))
        env.update(LOCALAPPDATA=root, APPDATA=root, USERPROFILE=root, HOME=root)
    else:
        command.extend(["--isolated-profile", home])
    if background:
        command.append("--background")
    return subprocess.Popen(command, cwd=home.parent, env=env)


@contextmanager
def run(kit, home, *, background=False):
    process = launch(kit, home, background)
    client = None
    try:

        def read_started():
            if process.poll() is not None:
                raise RuntimeError(f"Launch failed, exit code {process.returncode}")
            return descriptor(home)

        record = wait_for(read_started)
        client = wait_for(lambda: Native(record).connect())
        yield client
    finally:
        if process.poll() is None:
            original = sys.exc_info()[1]
            try:
                if client:
                    client.change("stop")
                    process.wait(timeout=120)
            except Exception as cleanup:
                if original is None:
                    raise
                original.add_note(f"Secondary shutdown error: {type(cleanup).__name__}")
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(15)
    assert process.returncode == 0
    assert not (home / "desktop.json").exists()


def prepare(client, owner):
    client.change("center")
    wait_for(lambda: client.state()["stage"] == "source")
    client.change("source/managed")
    wait_for(lambda: client.state()["stage"] == "owner")
    client.call("/setup/owner", owner)
    client.call("/setup/stop", {}, expected=401)
    client.login(owner)
    client.call("/health/ready")
    client.call("/setup/stop", {}, extra={"X-CSRF-Token": ""}, expected=403)
    assert client.state()["stage"] == "ready"


def center_profile(kit, work):
    home = work / "центр 1"
    if os.name != "nt":
        return home
    module = runpy.run_path(str(kit / "library/desktop/windows_paths.py"))
    home.mkdir()
    try:
        module["postgres_home"](home)
    except module["UnsupportedProfilePath"]:
        # Exercise the actual refusal before testing the full lifecycle with
        # a name supported by this Windows code page. Never drop Cyrillic coverage.
        with run(kit, home) as client:
            client.change("center")
            wait_for(lambda: client.state()["stage"] == "source")
            client.change("source/skip")
            wait_for(lambda: client.state()["stage"] == "failed")
            assert client.state()["failure"] == "database_path"
            assert not (home / "database").exists() and not (home / "database.key").exists()
        print("Unrepresentable profile refused without a second database", flush=True)
        for name in ("café 1", "中心 1", "center 1"):
            if module["representable"](work / name):
                return work / name
        raise RuntimeError("No compatible Windows test directory") from None
    return home


def check(kit, work):
    home = center_profile(kit, work)
    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with run(kit, home) as client:
        for path in ("/", "/setup/", "/setup/state", "/api/auth/me", "/_desktop/context"):
            client.call(path, auth=False, expected=403)
        client.call("/setup/center", {}, extra={"Origin": "http://localhost.invalid"}, expected=403)
        client.call("/setup/state", extra={"Host": HOST + ":1"}, expected=403)
        client.call("/setup/state", extra={"X-SCC-Setup": ""}, expected=403)
        assert b"scc-desktop" in client.call("/setup/")
        assert client.state()["stage"] == "choose"
        for field in ("generation", "profile", "key"):
            forged = Native({**client.record, field: secrets.token_hex(16)})
            try:
                forged.connect()
            except ValueError:
                continue
            raise AssertionError("Wrong service accepted")
        prepare(client, owner)
        assert (home / "local-sync/config.xml").is_file()
        pid = home / "database/postmaster.pid"
        before = pid.read_bytes().splitlines()[0]
        children = [launch(kit, home, index % 2 == 0) for index in range(10)]
        for child in children:
            assert child.wait(60) == 0
        assert descriptor(home) == client.record and pid.read_bytes().splitlines()[0] == before
        # A crashed renderer cannot retain authority after its replacement connects.
        replacement = Native(descriptor(home)).connect()
        client.call("/api/auth/me", expected=403)
        replacement.call("/api/auth/me", expected=401)
        replacement.login(owner)
        assert b'id="root"' in replacement.call("/")
        client.cookies, client.csrf = replacement.cookies, replacement.csrf
        first = client.record
    print("Handshake, denial, owner, 10 launches and renderer replacement OK", flush=True)
    with socket.socket() as busy:
        if os.name != "nt":
            busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        busy.bind((HOST, first["port"]))
        busy.listen()
        with run(kit, home, background=True) as client:
            assert client.port != first["port"]
            assert first["profile"] == client.record["profile"]
            assert first["generation"] != client.record["generation"]
            wait_for(lambda: client.state()["stage"] == "ready")
            client.login(owner)
            client.call("/health/ready")
    print("New port, generation, same profile and account OK", flush=True)
    with run(kit, work / "device") as client:
        client.change("device")
        wait_for(lambda: client.state()["stage"] == "invitation")
        assert not (work / "device/database").exists()
    with run(kit, work / "broken") as client:
        (work / "broken/database").mkdir()
        (work / "broken/database/incomplete").touch()
        client.change("center")
        wait_for(lambda: client.state()["stage"] == "source")
        client.change("source/skip")
        wait_for(lambda: client.state()["stage"] == "failed")
        assert client.state()["recovery"]
        client.call("/setup/recovery/list")
        client.call("/api/auth/me", expected=503)
    print("Device without a database and recovery before API readiness OK", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    args = parser.parse_args()
    kit = args.kit.resolve(strict=True)
    work = Path(tempfile.gettempdir()).resolve() / ("scc-desktop-" + secrets.token_hex(12))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(kit, work)
        assert not (work / "browser-attempt").exists()
        print("No browser request in foreground, background or repeated entry points", flush=True)
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)


if __name__ == "__main__":
    main()
