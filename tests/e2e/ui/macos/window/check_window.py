"""Run an ad-hoc SCC_LAB app in disposable Apple Silicon profiles."""

import argparse
import os
import platform
import plistlib
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path


def check(app, scenario):
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "integration/desktop/runtime"))
    from check_runtime import Native, descriptor, wait_for

    with tempfile.TemporaryDirectory(prefix="scc-window-") as directory:
        root = Path(directory).resolve()
        home = root / "profile"
        owner = {"login": "demoowner", "password": secrets.token_hex(24)}
        (root / "lab").write_text(owner["password"], "ascii")
        if scenario == "broken":
            home.mkdir(mode=0o700)
            (home / "database").mkdir(mode=0o700)
            (home / "database/incomplete").touch()
        try:

            def start(mode):
                result = subprocess.run(
                    [app / "Contents/MacOS/SCC", root, mode],
                    capture_output=True,
                    text=True,
                    timeout=160,
                )
                for line in result.stdout.splitlines():
                    if line.split(" ")[0] in {
                        "window",
                        "device",
                        "center",
                        "managed",
                        "owner",
                        "panel",
                        "invitation",
                        "recovery",
                        "login",
                        "devices-active",
                        "reactivated",
                    }:
                        print(line, flush=True)
                if result.returncode:
                    raise RuntimeError(f"Native {mode} exited with {result.returncode}")

            start(scenario)
            before = descriptor(home)
            if scenario == "center":
                start("resume")
                assert descriptor(home)["generation"] == before["generation"]
            elif scenario == "device":
                assert not (home / "database").exists()
        finally:
            if (home / "desktop.json").exists():
                client = Native(descriptor(home)).connect()
                if client.state()["stage"] == "ready":
                    client.login(owner)
                client.change("stop")
                wait_for(lambda: not (home / "desktop.json").exists(), 120)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Darwin", "arm64") or os.getuid() == 0:
        parser.error("Use a non-root macOS arm64 graphical test session")
    app = args.app.resolve(strict=True)
    metadata = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if metadata.get("CFBundleIdentifier") != "com.danilsdk.scc.window-lab":
        parser.error("Use an isolated --lab build only")
    for mode in ("device", "broken", "center"):
        check(app, mode)
