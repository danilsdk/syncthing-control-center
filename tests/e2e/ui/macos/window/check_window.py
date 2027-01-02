"""Run an ad-hoc SCC_LAB app in disposable Apple Silicon profiles."""

import argparse
import json
import os
import platform
import plistlib
import re
import secrets
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path

INTEGRATION = Path(__file__).resolve().parents[4] / "integration"
EVENTS = {
    "window",
    "device",
    "center",
    "managed",
    "login-field",
    "keyboard-input",
    "keyboard-focus",
    "file-field",
    "file-dialog",
    "file-cancelled",
    "owner",
    "panel",
    "invitation",
    "recovery",
    "login",
    "devices-active",
    "reactivated",
    "zoom",
    "resize",
    "focus",
    "theme-saved",
    "isolated-store",
    "previous-port-denied",
    "termination-callback",
    "view-restored",
    "new-port",
    "reader-panel",
    "observer-denied",
    "menu-owner",
    "menu-observer-denied",
}


def events(output):
    observed = []
    for line in output.splitlines():
        event = re.fullmatch(r"([\w-]+) \d{1,7}ms", line)
        if event and event[1].removeprefix("timeout-") in EVENTS:
            print(line, flush=True)
            observed.append(event[1])
    return observed


def observer(client, root):
    from check_runtime import wait_for

    reader = dict(login="demoreader", password=secrets.token_hex(24))
    (root / "reader").write_text(reader["password"], "ascii")
    (folder,) = wait_for(lambda: json.loads(client.call("/api/access/folders"))["items"])
    path = "/api/access/operators"
    account = json.loads(client.call(path, reader, expected=201))
    path += "/" + account["id"]
    review = json.loads(client.call(path + "/review"))
    assert not review["account"]["is_active"]
    connection = HTTPConnection("127.0.0.1", client.port, timeout=15)
    try:
        connection.request(
            "PUT",
            path + "/folders/" + folder["id"] + "/observation",
            json.dumps({"action": "allow", "expected": review}),
            {
                "Origin": client.origin,
                "Content-Type": "application/json",
                "X-CSRF-Token": client.csrf,
                "Cookie": "; ".join(f"{key}={value}" for key, value in client.cookies.items()),
            },
        )
        assert connection.getresponse().status == 204
    finally:
        connection.close()


def check(app, scenario):
    sys.path.insert(0, str(INTEGRATION / "desktop/runtime"))
    from check_runtime import Native, descriptor, launch, prepare, wait_for

    with tempfile.TemporaryDirectory(prefix="scc-window-") as directory:
        root = Path(directory).resolve()
        home = root / "profile"
        kit = app / "Contents/Resources/Portable"
        exe = app / "Contents/MacOS/SCC"
        owner = {"login": "demoowner", "password": secrets.token_hex(24)}
        (root / "lab").write_text(owner["password"], "ascii")
        if scenario == "broken":
            home.mkdir(mode=0o700)
            (home / "database").mkdir(mode=0o700)
            (home / "database/incomplete").touch()

        def start(mode):
            result = subprocess.run([exe, root, mode], capture_output=True, text=True, timeout=160)
            observed = events(result.stdout)
            if result.returncode:
                raise RuntimeError(f"Native {mode} exited with {result.returncode}")
            return observed

        def stop():
            if (home / "desktop.json").exists():
                client = Native(descriptor(home)).connect()
                if client.state()["stage"] == "ready":
                    client.login(owner)
                client.change("stop")
                wait_for(lambda: not (home / "desktop.json").exists(), 120)

        @contextmanager
        def running(background=False):
            child = launch(kit, home, background)
            try:
                yield child
            finally:
                if child.poll() is None:
                    try:
                        stop()
                        child.wait(120)
                    finally:
                        if child.poll() is None:
                            child.terminate()
                            child.wait(15)

        def reconnect(first, before):
            pid = home / "database/postmaster.pid"
            previous = pid.read_bytes().splitlines()[0]
            output = root / "events"
            with (
                output.open("xb") as log,
                subprocess.Popen(
                    [exe, root, "reconnect"], stdout=log, stderr=subprocess.DEVNULL
                ) as window,
            ):
                try:
                    wait_for(
                        lambda: (
                            window.poll() is not None or b"view-restored " in output.read_bytes()
                        ),
                        90,
                    )
                    assert window.poll() is None and first.poll() is None
                    assert (
                        descriptor(home) == before and pid.read_bytes().splitlines()[0] == previous
                    )
                    (root / "restart").touch()
                    assert first.wait(75) == 0 and not (home / "desktop.json").exists()
                    with socket.socket() as busy:
                        busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        busy.bind(("127.0.0.1", before["port"]))
                        busy.listen(1)
                        with running(background=True) as second:
                            assert window.wait(85) == 0 and second.poll() is None
                            current = descriptor(home)
                            assert current["port"] != before["port"]
                            assert current["generation"] != before["generation"]
                            assert current["profile"] == before["profile"]
                finally:
                    if window.poll() is None:
                        window.terminate()
                        window.wait(15)
                    observed = events(output.read_text("utf8"))
                assert observed == [
                    "window",
                    "isolated-store",
                    "termination-callback",
                    "isolated-store",
                    "view-restored",
                    "previous-port-denied",
                    "isolated-store",
                    "new-port",
                ], observed

        if scenario in ("observer", "reconnect"):
            if scenario == "observer":
                sys.path.insert(0, str(INTEGRATION / "pairing"))
                from check_pairing import with_folder

                with_folder(kit, home)
                home.chmod(0o700)
            with running() as first:
                client = wait_for(lambda: Native(descriptor(home)).connect())
                prepare(client, owner)
                if scenario == "observer":
                    observer(client, root)
                    assert "observer-denied" in start(scenario)
                    assert first.poll() is None and descriptor(home) == client.record
                else:
                    reconnect(first, client.record)
            return
        try:
            observed = start(scenario)
            before = descriptor(home)
            if scenario == "center":
                assert observed.count("reactivated") == 10 and "theme-saved" in observed
                assert [
                    label for label in observed if label.startswith(("keyboard-", "file-"))
                ] == [
                    "keyboard-input",
                    "keyboard-focus",
                    "file-field",
                    "file-dialog",
                    "file-cancelled",
                ]
                assert "login" in start("resume")
                assert descriptor(home) == before
                client = Native(before).connect()
                client.login(owner)
                assert json.loads(client.call("/_desktop/preferences"))["theme"] == "light"
            elif scenario == "device":
                assert not (home / "database").exists()
        finally:
            stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    args = parser.parse_args()
    if (
        not __debug__
        or (platform.system(), platform.machine()) != ("Darwin", "arm64")
        or os.getuid() == 0
    ):
        parser.error("Use a non-root macOS arm64 graphical test session")
    app = args.app.resolve(strict=True)
    metadata = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if metadata.get("CFBundleIdentifier") != "com.danilsdk.scc.window-lab":
        parser.error("Use an isolated --lab build only")
    sys.dont_write_bytecode = True
    for mode in ("device", "broken", "center", "reconnect", "observer"):
        check(app, mode)
