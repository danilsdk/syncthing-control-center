"""Run a real visible WebView2 window in a disposable Windows profile."""

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path


def remove_profile(root):
    def handle_error(_function, path, error):
        # On Python 3.12 a renderer can drop a cache entry between scandir and
        # unlink. Only a missing child is harmless, never a missing test root.
        if not isinstance(error, FileNotFoundError) or Path(path) == root:
            raise error

    for attempt in range(20):
        try:
            shutil.rmtree(root, onexc=handle_error)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.25)


def check(exe, kit, mode):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runtime"))
    from check_runtime import Native, descriptor, launch, prepare, wait_for

    root = Path(tempfile.gettempdir()).resolve() / ("scc-window-" + secrets.token_hex(12))
    root.mkdir()
    owner = dict(login="demoowner", password=secrets.token_hex(24))
    (root / "lab").write_text(owner["password"], "ascii")
    home = root / "profile"
    log = root / "result"
    if mode == "broken":
        (home / "database").mkdir(parents=True)
        (home / "database/incomplete").touch()

    def output():
        return log.read_text("utf8") if log.exists() else ""

    def stop():
        if not (home / "desktop.json").exists():
            return
        client = Native(descriptor(home)).connect()
        if client.state()["stage"] == "ready":
            client.login(owner)
        client.change("stop")
        wait_for(lambda: not (home / "desktop.json").exists(), 120)

    @contextmanager
    def running(*, background=False):
        child = launch(kit, home, background=background)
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

    def reconnect(command):
        # Keep the same native window alive across two distinct failures.
        with running() as first:
            owner_client = wait_for(lambda: Native(descriptor(home)).connect())
            prepare(owner_client, owner)
            before = owner_client.record
            pid = home / "database/postmaster.pid"
            previous = pid.read_bytes().splitlines()[0]
            with subprocess.Popen(command) as window:
                wait_for(lambda: window.poll() is not None or "renderer-restored" in output(), 90)
                assert window.poll() is None and "renderer-exit" in output()
                assert first.poll() is None and descriptor(home) == before
                assert pid.read_bytes().splitlines()[0] == previous
                (root / "restart").touch()
                assert first.wait(60) == 0
                assert not (home / "desktop.json").exists()
                with socket.socket() as busy:
                    busy.bind(("127.0.0.1", before["port"]))
                    with running(background=True) as second:
                        assert window.wait(85) == 0 and "new-port" in output()
                        current = descriptor(home)
                        assert current["port"] != before["port"]
                        assert current["generation"] != before["generation"]
                        assert current["profile"] == before["profile"]
                        assert second.poll() is None

    def observer(command):
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "pairing"))
        from check_pairing import with_folder

        with_folder(kit, home)
        reader = dict(login="demoreader", password=secrets.token_hex(24))
        (root / "reader").write_text(reader["password"], "ascii")
        with running() as process:
            client = wait_for(lambda: Native(descriptor(home)).connect())
            prepare(client, owner)
            (folder,) = wait_for(lambda: json.loads(client.call("/api/access/folders"))["items"])
            path = "/api/access/operators"
            account = json.loads(client.call(path, reader, expected=201))
            path += "/" + account["id"]
            review = json.loads(client.call(path + "/review"))
            assert not review["account"]["is_active"]
            conn = HTTPConnection("127.0.0.1", client.port, timeout=15)
            try:
                conn.request(
                    "PUT",
                    path + "/folders/" + folder["id"] + "/observation",
                    json.dumps({"action": "allow", "expected": review}),
                    {
                        "Origin": client.origin,
                        "Content-Type": "application/json",
                        "X-CSRF-Token": client.csrf,
                        "Cookie": "; ".join(f"{k}={v}" for k, v in client.cookies.items()),
                    },
                )
                assert conn.getresponse().status == 204
            finally:
                conn.close()
            subprocess.run(command, timeout=120, check=True)
            assert "observer-denied" in output()
            assert process.poll() is None and descriptor(home) == client.record

    try:
        command = [exe, kit, root, mode]
        if mode == "observer":
            observer(command)
            return
        if mode == "reconnect":
            reconnect(command)
            return
        with subprocess.Popen(command) as process:
            if mode == "center":
                wait_for(lambda: process.poll() is not None or "minimized" in output(), 125)
                if process.poll() is None:
                    generation = descriptor(home)["generation"]
                    pid = (home / "database/postmaster.pid").read_bytes().splitlines()[0]
                    times = []
                    try:
                        for index in range(10):
                            start = time.monotonic()
                            subprocess.run(command, timeout=8, check=True)
                            wait_for(lambda index=index: output().count("activated") > index, 5)
                            times.append(round((time.monotonic() - start) * 1000))
                            assert descriptor(home)["generation"] == generation
                            assert (home / "database/postmaster.pid").read_bytes().splitlines()[
                                0
                            ] == pid
                        print("Focus ms:", times, flush=True)
                    finally:
                        (root / "done").touch()
            assert process.wait(150) == 0
        assert (home / "desktop.json").exists()
        if mode == "center":
            # Closing the renderer leaves the center online and the next open uses it.
            assert "theme-saved" in output() and "maintenance-open" in output()
            subprocess.run([exe, kit, root, "resume"], timeout=145, check=True)
            assert descriptor(home)["generation"] == generation
            assert "login" in output()
            client = Native(descriptor(home)).connect()
            client.login(owner)
            assert json.loads(client.call("/_desktop/preferences"))["theme"] == "light"
        if mode == "device":
            assert not (home / "database").exists()
    finally:
        print(mode, output().strip(), flush=True)
        stop()
        if not any(home.rglob("postmaster.pid")):
            # Browser subprocesses can hold files briefly after window disposal.
            remove_profile(root)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows x64 required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab_exe", type=Path)
    parser.add_argument("kit", type=Path)
    modes = ("device", "broken", "center", "reconnect", "observer")
    parser.add_argument("--mode", choices=modes)
    options = parser.parse_args()
    for scenario in [options.mode] if options.mode else modes:
        check(options.lab_exe.resolve(strict=True), options.kit.resolve(strict=True), scenario)
