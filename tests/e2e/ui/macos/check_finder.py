"""Exercise a mounted B26 image on a Mac with an active GUI session."""

import argparse
import contextlib
import json
import os
import plistlib
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[4]


def load_test_helpers():
    # The standalone probes live outside the installable SCC packages.
    original = sys.path[:]
    try:
        sys.path[:0] = [
            str(ROOT / "tests/e2e/ui/setup"),
            str(ROOT / "tests/integration/installer"),
            str(ROOT / "tests/integration/pairing"),
        ]
        from check_package import Session, occupy_previous_port, wait_for
        from check_pairing import with_folder
        from check_wizard import browser

        return Session, occupy_previous_port, wait_for, with_folder, browser
    finally:
        sys.path[:] = original


Session, occupy_previous_port, wait_for, with_folder, browser = load_test_helpers()

PORTABLE = Path("Contents/Resources/Portable")
PROFILE = Path("Library/Application Support/SCC Local")


@contextlib.contextmanager
def start_app(app, home, *, offline=False):
    home.mkdir(exist_ok=True)
    profile = home / PROFILE
    target = profile / "session"
    capture = home / "browser-request"
    capture.unlink(missing_ok=True)
    # Capture the default browser hand-off without writing its private URL to
    # the test log or opening a tab in the developer's browser.
    script = home / "browser"
    script.write_text(
        '#!/bin/sh\numask 077\nprintf "%s" "$1" > ' + shlex.quote(str(capture)) + "\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "BROWSER": shlex.quote(str(script)) + " %s",
    }
    options = [item for key, value in env.items() for item in ("--env", f"{key}={value}")]
    started = time.monotonic()
    if offline:
        policy = (
            "(version 1)(allow default)(deny network-outbound (remote ip))"
            '(allow network-outbound (remote ip "localhost:*"))'
        )
        command = ["/usr/bin/sandbox-exec", "-p", policy, app / "Contents/MacOS/SCC"]
    else:
        command = ["/usr/bin/open", "-n", "-W", *options, app]
    proc = subprocess.Popen(
        command,
        env={**os.environ, **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = None
    try:

        def connect():
            if not target.is_file() or not capture.is_file():
                return None
            if capture.read_bytes() != target.read_bytes():
                return None
            session = Session(target)
            session.call()
            return session

        client = wait_for(connect, proc)
        path = "Network sandbox" if offline else "Launch Services"
        print(
            f"{path} to browser hand-off {time.monotonic() - started:.2f} s",
            flush=True,
        )
        yield client, proc, capture
    finally:
        if client is None and target.is_file():
            client = Session(target)
        if client:
            client.change("stop")
        try:
            proc.wait(timeout=45 if client else 5)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
        capture.unlink(missing_ok=True)
    assert proc.returncode == 0
    assert not target.exists() and not (profile / "database/postmaster.pid").exists()


def copy_app(source, destination):
    destination.parent.mkdir(exist_ok=True)
    subprocess.run(["/usr/bin/ditto", source, destination], check=True, timeout=120)


def pair(entry, center, device):
    subprocess.run(
        [
            "node",
            Path(__file__).with_name("finder.cjs"),
            entry,
            center / "session",
            device / "session",
        ],
        check=True,
        timeout=220,
    )


def syncthing_identity(home):
    config = ET.parse(home / "local-sync/config.xml")
    # Leave full Device IDs and credentials outside the evidence.
    ref = json.loads((home / "local-source.json").read_bytes())["device"]
    return ref, [folder.attrib["id"] for folder in config.findall("folder")]


def check(mounted, root):
    center = root / "центр"
    device = root / "второй"
    initial = root / "Установка SCC/SCC.app"
    copy_app(mounted, initial)
    remote_app = root / "Установка устройства/SCC.app"
    copy_app(mounted, remote_app)
    subprocess.run(
        [sys.executable, ROOT / "deploy/macos/package.py", "verify", initial],
        check=True,
        timeout=180,
    )
    profiles = [home / PROFILE for home in (center, device)]
    for profile in profiles:
        profile.parent.mkdir(parents=True)
    with_folder(initial / PORTABLE, profiles[1])
    # A previous standalone Syncthing profile must survive app removal. Keep
    # this test profile separate from the two bundled Syncthing instances.
    standalone = root / "existing Syncthing"
    with_folder(initial / PORTABLE, standalone)
    previous = center / PROFILE.parent / "Syncthing"
    (standalone / "local-sync").rename(previous)
    config_before = (previous / "config.xml").read_bytes()

    # Start with the unmanaged profile moved out of discovery. The two wizard
    # runs select their own managed profiles without touching the old one.
    archived = standalone / "local-sync"
    previous.rename(archived)
    with (
        start_app(initial, center) as (app, proc, capture),
        start_app(remote_app, device),
    ):
        pair("wizard", *profiles)
        assert app.stage("ready")
        assert not (profiles[1] / "database").exists()
        identities = syncthing_identity(profiles[1])
        assert identities[1] == ["pair-fixture"]
        cluster = (profiles[0] / "database/base").stat()
        session = (profiles[0] / "session").read_bytes()
        old_port = int(app.origin.rsplit(":", 1)[1])
        paired = json.loads((profiles[1] / "lan-device.json").read_bytes())
        pid = (profiles[0] / "database/postmaster.pid").read_bytes().splitlines()[0]
        capture.unlink()
        subprocess.run(["/usr/bin/open", initial], check=True, timeout=10)
        wait_for(lambda: capture.is_file() and capture.read_bytes() == session, proc)
        assert (profiles[0] / "database/postmaster.pid").read_bytes().splitlines()[0] == pid
        app.change("enable")
        assert json.loads(app.call())["startup"]
    previous.parent.mkdir(exist_ok=True)
    archived.rename(previous)

    # Replace the executable bundle, then reopen from a new path. This tests
    # both the data boundary and relocation of the old opt-in LaunchAgent.
    moved = root / "Обновление с пробелами/SCC.app"
    copy_app(mounted, moved)
    shutil.rmtree(initial)
    plist = center / "Library/LaunchAgents/local.scc.launcher.plist"
    expected = moved / PORTABLE / "launcher.py"
    original_entry = plist.read_bytes()
    assert plistlib.loads(original_entry)["ProgramArguments"][4] == str(
        initial / PORTABLE / "launcher.py"
    )
    with socket.socket() as busy:
        occupy_previous_port(busy, old_port)
        check_relocation(
            moved,
            remote_app,
            center,
            device,
            profiles,
            plist,
            expected,
            old_port,
            paired,
            cluster.st_ino,
            identities,
        )

    # An interrupted XML write must not prevent Finder from launching the
    # wizard. Do not repair or overwrite it without an explicit decision.
    broken = original_entry[:-5]
    with plist.open("xb") as file:
        file.write(broken)
    with start_app(moved, center) as (app, proc, _):
        wait_for(lambda: app.stage("ready"), proc)
        assert not json.loads(app.call())["startup"]
        assert plist.read_bytes() == broken
        # Refuse registration when an unrelated entry already owns this name.
        plist.write_bytes(b"other launch item")
        app.call("enable", body={}, expected=409)
        assert plist.read_bytes() == b"other launch item"
        plist.unlink()
        app.change("enable")

    # RunAtLoad in the active GUI domain. Use a unique label and a fake HOME;
    # a real logout/login cycle requires a separate macOS user session.
    data = plistlib.loads(plist.read_bytes())
    label = "local.scc.b26-test." + secrets.token_hex(6)
    domain = f"gui/{os.getuid()}"
    entry = root / f"{label}.plist"
    data.update(Label=label, EnvironmentVariables={"HOME": str(center), "PATH": "/usr/bin:/bin"})
    entry.write_bytes(plistlib.dumps(data))
    subprocess.run(["/bin/launchctl", "bootstrap", domain, entry], check=True, timeout=15)
    try:
        until = time.monotonic() + 100
        session = profiles[0] / "session"
        while not session.is_file() and time.monotonic() < until:
            time.sleep(0.1)
        app = Session(session)
        while not app.stage("ready") and time.monotonic() < until:
            time.sleep(0.1)
        assert app.stage("ready")
        app.change("disable")
        assert not plist.exists()
        app.change("stop")
        while session.exists() and time.monotonic() < until:
            time.sleep(0.1)
        assert not (profiles[0] / "database/postmaster.pid").exists()
    finally:
        subprocess.run(["/bin/launchctl", "bootout", f"{domain}/{label}"], check=True, timeout=15)

    shutil.rmtree(moved)
    assert (profiles[0] / "database/base").stat().st_ino == cluster.st_ino
    assert syncthing_identity(profiles[1]) == identities
    assert (previous / "config.xml").read_bytes() == config_before
    print(
        "Reopen, move, refusal, GUI RunAtLoad, disable and removal preserved both profiles",
        flush=True,
    )

    copy_app(mounted, moved)
    fresh_center = root / "another center"
    fresh_device = root / "another device"
    fresh_remote_profile = fresh_device / PROFILE
    fresh_remote_profile.parent.mkdir(parents=True)
    # with_folder imports the native libraries of the first bundle. Reuse its
    # fixture logic with the byte-identical relocated payload.
    with_folder(moved / PORTABLE, fresh_remote_profile)
    with start_app(moved, fresh_center), start_app(remote_app, fresh_device):
        pair("devices", fresh_center / PROFILE, fresh_remote_profile)


def check_relocation(
    moved,
    remote_app,
    center,
    device,
    profiles,
    plist,
    expected,
    old_port,
    paired,
    database,
    identities,
):
    with (
        start_app(moved, center) as (app, proc, _),
        start_app(remote_app, device) as (remote, worker, _),
    ):
        wait_for(lambda: app.stage("ready"), proc)
        wait_for(lambda: remote.stage("paired"), worker)
        browser("resume", profiles[0])
        assert int(app.origin.rsplit(":", 1)[1]) != old_port
        assert (profiles[0] / "database/base").stat().st_ino == database
        assert syncthing_identity(profiles[1]) == identities
        link = json.loads((profiles[1] / "lan-device.json").read_bytes())
        assert (link["agent_id"], link["pin"]) == (paired["agent_id"], paired["pin"])
        assert plistlib.loads(plist.read_bytes())["ProgramArguments"][4] == str(expected)
        assert json.loads(app.call())["startup"]
        app.change("disable")
        assert not plist.exists()


def check_recovery(app, root):
    home = root / "interrupted"
    profile = home / PROFILE
    profile.mkdir(parents=True)
    (profile / "role").write_text("center", encoding="ascii")
    (profile / "center-without-source").write_bytes(b"1")
    empty = profile / "database"
    empty.mkdir()
    with start_app(app, home) as (client, proc, _):
        wait_for(lambda: json.loads(client.call())["stage"] == "failed", proc)
        assert json.loads(client.call())["failure"] == "database"
        empty.rmdir()
        browser("retry", profile)


def check_offline(app, root):
    with (
        start_app(app, root / "offline center", offline=True) as (center, proc, _),
        start_app(app, root / "offline device", offline=True) as (device, worker, _),
    ):
        center.change("center")
        wait_for(lambda: center.stage("source"), proc)
        center.change("source/managed")
        wait_for(lambda: center.stage("owner"), proc)
        center.call("owner", body={"login": "owner", "password": secrets.token_urlsafe(27)})
        center.call("/health/ready")
        device.change("device")
        wait_for(lambda: device.stage("invitation"), worker)
    print("Both roles opened with outbound IP restricted to loopback", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dmg", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="scc-finder-") as directory:
        root = Path(directory).resolve()
        mounted = root / "mounted"
        subprocess.run(
            [
                "/usr/bin/hdiutil",
                "attach",
                "-readonly",
                "-nobrowse",
                "-mountpoint",
                mounted,
                args.dmg,
            ],
            check=True,
            timeout=120,
        )
        try:
            assert os.readlink(mounted / "Applications") == "/Applications"
            # The installed app must open after the image is detached.
            media = root / "media/SCC.app"
            copy_app(mounted / "SCC.app", media)
        finally:
            subprocess.run(["/usr/bin/hdiutil", "detach", mounted], check=True, timeout=45)
        check(media, root)
        check_recovery(media, root)
        check_offline(media, root)


if __name__ == "__main__":
    main()
