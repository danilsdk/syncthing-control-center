"""Run a real visible WebView2 window in a disposable Windows profile."""

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def check(exe, kit, mode):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "runtime"))
    from check_runtime import Native, descriptor, wait_for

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

    try:
        command = [exe, kit, root, mode]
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
            subprocess.run([exe, kit, root, "resume"], timeout=145, check=True)
            assert descriptor(home)["generation"] == generation
            assert "login" in output()
        if mode == "device":
            assert not (home / "database").exists()
    finally:
        print(mode, output().strip(), flush=True)
        stop()
        if not any(home.rglob("postmaster.pid")):
            # Browser subprocesses can hold files briefly after window disposal.
            for attempt in range(20):
                try:
                    shutil.rmtree(root)
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    time.sleep(0.25)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows x64 required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab_exe", type=Path)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--mode", choices=("center", "device", "broken"))
    options = parser.parse_args()
    for scenario in [options.mode] if options.mode else ["device", "broken", "center"]:
        check(options.lab_exe.resolve(strict=True), options.kit.resolve(strict=True), scenario)
