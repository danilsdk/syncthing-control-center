"""Two WKWebView clients, fresh local profiles, paired HTTPS and real file readback."""

import argparse
import platform
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

CENTER = (
    "login folder source choose preview request written done list "
    "version fetch directory accept saved restored passed"
).split()
DEVICE = "offer allow written read receipt passed".split()


def events(role, data):
    expected = CENTER if role == "center" else DEVICE
    found = []
    for line in data.decode("utf-8", "replace").splitlines():
        if role == "center" and re.fullmatch(r"lookup (?:source|list) [1-4]", line):
            print(line, flush=True)
        if match := re.fullmatch("peer-" + role + " ([a-z-]+)", line):
            event = match[1]
            if event.removeprefix("timeout-") in expected:
                print(f"peer-{role} {event}", flush=True)
                found.append(event)
    if found != expected:
        raise RuntimeError("Incomplete WKWebView transfer evidence")


def drive(app, root, owner, copy):
    exe = app / "Contents/MacOS/SCC"
    with subprocess.Popen(
        [exe, root, "device"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as peer:
        try:
            result = subprocess.run(
                [exe, root, "center"],
                input=(owner["password"] + "\n" + copy + "\n").encode("ascii"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=220,
            )
            if result.returncode and peer.poll() is None:
                peer.terminate()
            output, _ = peer.communicate(timeout=35)
            try:
                events("center", result.stdout)
            finally:
                events("device", output)
            if result.returncode != 0 or peer.returncode != 0:
                raise RuntimeError("Unexpected WKWebView exit")
        finally:
            if peer.poll() is None:
                peer.terminate()
                peer.wait(timeout=15)


def check(source, app, root):
    sys.path.insert(0, str(source / "tests/integration/pairing"))
    import check_direct as paired

    kit = app / "Contents/Resources/Portable"
    home, remote = root / "center", root / "device"
    for profile in (home, remote):
        profile.mkdir(mode=0o700)
        (profile / "share-demo").mkdir()
    (home / "import-demo").mkdir()
    (home / "download-demo").mkdir()
    demo = home / "import-demo/Пример.txt"
    data = b"one-time transfer\n" * 42000
    demo.write_bytes(data)
    other = remote / "share-demo" / demo.name
    saved = home / "download-demo" / demo.name
    owner = dict(login="admin", password=secrets.token_hex(24))
    with paired.run(kit, home) as center, paired.run(kit, remote) as device:
        operation = paired.pair(center, device, owner)

        def lookup():
            try:
                return paired.direct(center, "list", operation=operation)["copy"]
            except AssertionError as error:
                if error.args != (("/_desktop/peer/list", 409, 200),):
                    raise
                return None

        copy = paired.wait_for(lookup)
        (root / "lab").touch(exist_ok=False)
        try:
            drive(app, root, owner, copy)
        finally:
            for client in (center, device):
                client.cookies.update(paired.Native(client.record).connect().cookies)
            center.login(owner)
        assert [saved] == list(saved.parent.iterdir())
        assert demo.read_bytes() == other.read_bytes() == saved.read_bytes() == data
    assert not (root / "browser-attempt").exists()
    print("peer-readback 756000")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("source", type=Path)
    args.add_argument("app", type=Path)
    parsed = args.parse_args()
    if not __debug__ or sys.platform != "darwin" or platform.machine() != "arm64":
        args.error("A native arm64 Mac with assertions enabled is required")
    app = parsed.app.resolve(strict=True)
    metadata = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if metadata.get("CFBundleIdentifier") != "com.danilsdk.scc.window-lab":
        args.error("Expected the dedicated SCC_LAB application")
    root = Path(tempfile.gettempdir()).resolve() / ("scc-peer-test-" + uuid4().hex)
    root.mkdir(mode=0o700)
    try:
        check(parsed.source.resolve(strict=True), app, root)
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)
