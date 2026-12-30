"""Exercise the unpacked distribution with disposable profiles and real PostgreSQL."""

import argparse
import errno
import hashlib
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
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

HOST = "127.0.0.1"
read_session = runpy.run_path(
    str(Path(__file__).resolve().parents[3] / "deploy/installer/session_file.py")
)["read_session"]


def wait_for(probe, process):
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline and process.poll() is None:
        try:
            if result := probe():
                return result
        except (URLError, ConnectionError, FileNotFoundError):
            pass
        time.sleep(0.1)
    raise RuntimeError(f"SCC did not reach expected state, exit={process.poll()}")


class Session:
    def __init__(self, path):
        self.http = build_opener(ProxyHandler({}), HTTPCookieProcessor())
        self.origin, self.key = read_session(path).split("/setup/#")

    def call(self, endpoint="state", *, body=None, key=None, origin=None, expected=200):
        path = endpoint if endpoint.startswith("/") else "/setup/" + endpoint
        headers = {
            "X-SCC-Setup": self.key if key is None else key,
            "Origin": origin or self.origin,
            "Content-Type": "application/json",
        }
        data = json.dumps(body).encode() if body is not None else None
        try:
            response = self.http.open(
                Request(self.origin + path, data=data, headers=headers), timeout=12
            )
        except HTTPError as error:
            response = error
        with response:
            assert response.code == expected, (endpoint, response.code)
            return response.read()

    def stage(self, wanted):
        state = json.loads(self.call())
        if state["stage"] == "failed":
            raise RuntimeError(f"Failed at {state['failure']}")
        if state["stage"] == "source" and wanted in {"owner", "ready"}:
            problem = state["syncthing"]["problem"]
            if problem:
                raise RuntimeError(f"Unexpected Syncthing selection during {wanted}: {problem}")
        return state["stage"] == wanted

    def change(self, action):
        self.call(action, body={}, expected=204)


def stop_process(process, client):
    try:
        if client:
            client.change("stop")
        # Stop may need to drain the worker (20 s), Syncthing (15 s) and
        # pg_ctl (60 s) in sequence before the handoff disappears.
        process.wait(timeout=120 if client else 2)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


@contextmanager
def run(package, profile):
    python = package / ("python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12")
    command = [
        python,
        "-I",
        "-B",
        "-S",
        package / "launcher.py",
        "--isolated-profile",
        profile,
        "--background",
    ]
    env = dict(os.environ, SCC_DATABASE_URL="invalid", PYTHONPATH="", PATH=os.defpath)
    session = profile / "session"
    with subprocess.Popen(command, env=env, cwd=profile.parent) as process:
        client = None
        try:

            def connect():
                current = Session(session)
                current.call()
                return current

            client = wait_for(connect, process)
            subprocess.run(command, env=env, cwd=profile.parent, timeout=15, check=True)
            assert Session(session).origin == client.origin
            yield client, process
        finally:
            original = sys.exc_info()[1]
            try:
                stop_process(process, client)
            except Exception as cleanup:
                if original is None:
                    raise
                original.add_note(f"Secondary shutdown error: {type(cleanup).__name__}")
        assert process.returncode == 0
        assert not session.exists()
        assert not (profile / "database/postmaster.pid").exists()


def check_center_without_source(package, profile):
    account = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with run(package, profile) as (client, proc):
        client.change("center")
        wait_for(lambda: client.stage("source"), proc)
        # A partial directory must stop setup without losing the source choice.
        empty = profile / "database"
        empty.mkdir()
        client.change("source/skip")
        wait_for(lambda: json.loads(client.call())["stage"] == "failed", proc)
        assert json.loads(client.call())["failure"] == "database"
        assert (profile / "center-without-source").is_file()
        empty.rmdir()
        client.change("retry")
        wait_for(lambda: client.stage("owner"), proc)
        client.call("owner", body=account)
    with run(package, profile) as (client, proc):
        wait_for(lambda: client.stage("ready"), proc)
        client.call("/api/auth/login", body=account)
        assert json.loads(client.call("/api/nodes"))["total"] == 0
        assert not (profile / "local-sync").exists()
        client.change("reconnect")
        wait_for(lambda: client.stage("source"), proc)
        client.change("source/managed")
        wait_for(lambda: client.stage("ready"), proc)
        client.call("/api/auth/login", body=account)
        (node,) = json.loads(client.call("/api/nodes"))["items"]
    with run(package, profile) as (client, proc):
        wait_for(lambda: client.stage("ready"), proc)
        client.call("/api/auth/login", body=account)
        (current,) = json.loads(client.call("/api/nodes"))["items"]
        assert node["id"] == current["id"]
        assert node["syncthing_device_id"] == current["syncthing_device_id"]
    print("Center without Syncthing resumed automatically, later connection persisted", flush=True)


def occupy_previous_port(listener, port):
    # On macOS, closed connections from the first launch can still hold this
    # port in TIME_WAIT. Only the test listener may reuse a closed address.
    if sys.platform == "darwin":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    deadline = time.monotonic() + 90
    while True:
        try:
            listener.bind((HOST, port))
            break
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE or time.monotonic() >= deadline:
                raise
            time.sleep(0.25)
    listener.listen()


def check(package, work, browser=False):
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    for name, expected in manifest["files"].items():
        with (package / name).open("rb") as file:
            assert hashlib.file_digest(file, "sha256").hexdigest() == expected, name
    print("Contents OK", manifest["versions"], flush=True)
    bundled = "syncthing" in manifest["versions"]
    profile = work / "центр 1"
    with run(package, profile) as (client, proc):
        assert client.stage("choose")
        client.call(key="", expected=403)
        client.call("center", body={}, origin="http://localhost.invalid", expected=403)
        client.call("/api/auth/me", expected=503)
        client.change("center")
        if bundled:
            wait_for(lambda: client.stage("source"), proc)
            assert not (profile / "local-sync").exists()
            assert json.loads(client.call())["syncthing"]["choices"] == ["managed", "skip"]
            client.call("source/managed", body={}, key="", expected=403)
            client.call("source/unknown", body={}, expected=409)
            client.change("source/managed")
            client.call("source/managed", body={}, expected=409)
            wait_for(lambda: json.loads(client.call())["stage"] != "connecting", proc)
            wait_for(
                lambda: json.loads(client.call())["stage"] in {"owner", "source", "failed"}, proc
            )
            state = json.loads(client.call())
            assert state["stage"] == "owner", state["syncthing"]["problem"]
            assert state["syncthing"]["capabilities"] == ["observe"]
            config = profile / "local-sync/config.xml"
            data = ET.parse(config)
            api_key = data.findtext("gui/apikey").encode()
            assert api_key and api_key not in client.call()
            assert not data.findall("folder")
            identity = (profile / "local-source.json").read_bytes()
            assert api_key not in identity
        wait_for(lambda: client.stage("owner"), proc)
        client.call("owner", body={"login": "admin", "password": "short"}, expected=422)
        assert client.stage("owner")
        old_port = int(client.origin.rsplit(":", 1)[1])
    print("Migration, protected setup and interruption before owner OK", flush=True)
    credentials = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with socket.socket() as busy:
        occupy_previous_port(busy, old_port)
        with run(package, profile) as (client, proc):
            wait_for(lambda: client.stage("owner"), proc)
            assert client.origin != f"http://{HOST}:{old_port}"
            client.call("owner", body=credentials)
            assert client.stage("ready")
            client.call("owner", body=credentials, expected=409)
            client.call("/health/ready")
            assert b'id="root"' in client.call("/")
            client.call("/api/auth/login", body=credentials)
    with run(package, profile) as (client, proc):
        wait_for(lambda: client.stage("ready"), proc)
        client.call("/api/auth/login", body=credentials)
        client.call("owner", body=credentials, expected=409)
        if bundled:
            assert (profile / "local-source.json").read_bytes() == identity
            assert api_key == ET.parse(config).findtext("gui/apikey").encode()
            assert api_key not in client.call()
            assert api_key not in (profile / "postgres.log").read_bytes()
    print("Busy port, one owner, API login, profile reuse and shutdown OK", flush=True)
    with run(package, work / "device") as (client, proc):
        client.change("device")
        wait_for(lambda: client.stage("invitation"), proc)
        assert not (work / "device/database").exists()
        client.change("back")
        assert client.stage("choose")
    print("Unpaired device did not create a second center", flush=True)
    if bundled:
        from check_existing import check_existing

        check_existing(package, work, run, wait_for)
        check_center_without_source(package, work / "center-only")
    if browser:
        with run(package, work / "panel"):
            subprocess.run(
                [
                    "node",
                    Path(__file__).with_name("check_panel.cjs"),
                    work / "panel/session",
                    "bundled" if bundled else "base",
                ],
                check=True,
                timeout=160,
            )
        if bundled:
            subprocess.run(
                [sys.executable, Path(__file__).with_name("check_operators.py"), package],
                check=True,
                timeout=900,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    work = Path(tempfile.gettempdir()) / ("scc-check-" + secrets.token_hex(8))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.package.resolve(), work, args.browser)
    finally:
        original = sys.exc_info()[1]
        try:
            shutil.rmtree(work)
        except OSError as cleanup:
            if original is None:
                raise
            original.add_note(f"Secondary profile cleanup failure: {type(cleanup).__name__}")
