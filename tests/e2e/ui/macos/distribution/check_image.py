"""Verify the ad-hoc Finder image on an isolated Apple Silicon PR runner."""

import argparse
import errno
import importlib.util
import os
import platform
import plistlib
import re
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[5] / "deploy/macos/distribution/image.py"
SPEC = importlib.util.spec_from_file_location("image", SOURCE)
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)


def hosted():
    return (
        platform.system() == "Darwin"
        and platform.machine() == "arm64"
        and os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("GITHUB_REPOSITORY") == "danilsdk/syncthing-control-center"
        and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    )


def clean_profile(home):
    parent = home / "Library/Application Support"
    if parent.resolve(strict=True) != parent:
        raise ValueError("Unexpected system path")
    for name in ("SCC Local", "Syncthing"):
        if os.path.lexists(parent / name):
            raise ValueError("Expected a fresh runner account")
    return parent / "SCC Local"


def window_event(output):
    match = re.fullmatch(rb"WINDOW ([1-9][0-9]{0,9}) ([1-9][0-9]{0,9})\n", output)
    if not match:
        raise ValueError("Expected exactly one visible window")
    return int(match[1]), int(match[2])


def exercise(probe, runtime, profile, *, initial=True):
    # First observe the real app without taking its single window session.
    pid, window = window_event(probe("open", 0))
    record = runtime.wait_for(lambda: runtime.descriptor(profile), timeout=55)
    if initial:
        print("PASS macOS installed app and desktop descriptor", flush=True)
    time.sleep(3)
    if window_event(probe("open", pid)) != (pid, window) or runtime.descriptor(profile) != record:
        raise ValueError("Reactivation replaced the window or service")
    if initial:
        print("PASS macOS reopened same window and service", flush=True)

    # Only now take over the disposable pre-owner session for inspection and shutdown.
    client = runtime.Native(record).connect()
    if client.state()["stage"] != "choose" or runtime.descriptor(profile) != record:
        raise ValueError("Expected first-run state")
    client.change("stop")
    runtime.wait_for(lambda: not os.path.lexists(profile / "desktop.json"), timeout=30)
    # The window monitors a disconnected channel every two seconds.
    time.sleep(3)
    if probe("quit", pid) != b"STOPPED\n" or os.path.lexists(profile / "desktop.json"):
        raise ValueError("Application shutdown not confirmed")
    if (profile / "desktop.id").read_text("ascii") != record["profile"]:
        raise ValueError("Profile identity not preserved")


def launch(installed):
    if not hosted() or not __debug__:
        raise ValueError("Only a clean disposable Apple Silicon runner may launch this app")
    import pwd

    account = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if account != Path.home() or account.resolve(strict=True) != account:
        raise ValueError("Expected the runner account")
    profile = clean_profile(account)
    runtime = image.load(
        Path(os.environ["GITHUB_WORKSPACE"]) / "tests/integration/desktop/runtime/check_runtime.py"
    )
    tool = installed.parent.parent / "LaunchProbe"
    subprocess.run(
        [
            "/usr/bin/xcrun",
            "swiftc",
            "-swift-version",
            "5",
            "-parse-as-library",
            "-target",
            "arm64-apple-macos13.0",
            Path(__file__).with_name("LaunchProbe.swift"),
            "-o",
            tool,
        ],
        check=True,
        timeout=120,
    )

    def probe(action, pid):
        return subprocess.run(
            [tool, action, installed, str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=55,
        ).stdout

    exercise(probe, runtime, profile)
    identity = (profile / "desktop.id").read_bytes()

    def reopen():
        if os.path.lexists(profile / "desktop.json"):
            raise ValueError("A service is still active")
        exercise(probe, runtime, profile, initial=False)
        if (profile / "desktop.id").read_bytes() != identity:
            raise ValueError("Replacement changed the profile")

    return reopen


@contextmanager
def deny(directory, mode):
    """Inject a real permissions error on the disposable Applications directory."""
    original = stat.S_IMODE(directory.stat().st_mode)
    try:
        directory.chmod(mode)
        yield
    finally:
        directory.chmod(original)


def expect_denial(action):
    try:
        action()
    except PermissionError as error:
        if error.errno not in (errno.EACCES, errno.EPERM):
            raise
    else:
        raise ValueError("Expected a filesystem permission error")


class LaunchDenied(Exception):
    """The OS refused to start a process. No service is running."""


def switch_copies(app, incoming, backup, start):
    """Test fixture only. Restore after a failed move or a proven launch refusal."""
    if os.path.lexists(backup):
        raise ValueError("Unexpected previous copy")
    app.rename(backup)
    try:
        incoming.rename(app)
    except Exception:
        backup.rename(app)
        raise
    try:
        start()
    except LaunchDenied:
        app.rename(incoming)
        backup.rename(app)
        raise


def replacement(app, finder, reopen):
    root = app.parent.parent
    if (
        not hosted()
        or os.getuid() == 0
        or root.parent != Path(tempfile.gettempdir()).resolve()
        or not root.name.startswith("scc-mac-test-")
        or app != root / "Applications/SCC.app"
        or app.resolve(strict=True) != app
    ):
        raise ValueError("Expected a private test application")
    incoming = root / "Next.app"
    backup = root / "previous"
    if os.path.lexists(incoming) or os.path.lexists(backup):
        raise ValueError("Test paths already in use")

    # A second ad-hoc shell build with the same core. Never edit the installed bundle.
    finder.run("/usr/bin/ditto", app, incoming)
    info_path = incoming / "Contents/Info.plist"
    info = plistlib.loads(info_path.read_bytes())
    info["CFBundleVersion"] = "2"
    info_path.write_bytes(plistlib.dumps(info))
    finder.sign(incoming, "-", executable=True)
    image.verify_window(incoming, 2)
    finder.verify_app(incoming)
    with deny(app.parent, 0o500):
        expect_denial(lambda: app.rename(backup))
    image.verify_window(app, 1)

    def blocked_start():
        image.verify_window(app, 2)
        executable = app / "Contents/MacOS/SCC"
        if not os.access(executable, os.X_OK):
            raise ValueError("Missing test executable")
        with deny(app.parent, 0o600):
            # The OS must refuse execution, not just fail a preflight check.
            expect_denial(
                lambda: subprocess.run(
                    [executable],
                    check=True,
                    timeout=10,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        raise LaunchDenied

    try:
        switch_copies(app, incoming, backup, blocked_start)
    except LaunchDenied:
        pass
    else:
        raise ValueError("Missing launch refusal")
    image.verify_window(app, 1)
    finder.verify_app(app)
    reopen()
    print("PASS macOS test rollback after denied launch", flush=True)

    switch_copies(app, incoming, backup, reopen)
    image.verify_window(app, 2)
    finder.verify_app(app)
    app.rename(incoming)
    finder.run("/usr/bin/ditto", backup, app)
    image.verify_window(app, 1)
    finder.verify_app(app)
    reopen()
    print("PASS macOS second build and new copy with the original profile", flush=True)


def check(kit, digest, window, finder_root):
    if not hosted():
        raise ValueError("This test needs a disposable Apple Silicon PR runner")
    finder = image.signing_tools(finder_root)
    with tempfile.TemporaryDirectory(prefix="scc-mac-test-") as work:
        root = Path(work).resolve()
        output = root / image.NAME
        checksum = image.package(kit, output, digest, 1, "-", None, window, finder_root)
        if finder.digest(output) != checksum:
            raise ValueError("Invalid image digest")
        print("PASS macOS test image built and verified", flush=True)

        # The mount is deliberately outside the recursive cleanup of our files.
        mount = Path(tempfile.mkdtemp(prefix="scc-readonly-")).resolve()
        installed = root / "Applications" / "SCC.app"
        installed.parent.mkdir()
        finder.run(
            "/usr/bin/hdiutil",
            "attach",
            "-readonly",
            "-nobrowse",
            "-noautoopen",
            "-mountpoint",
            mount,
            output,
        )
        try:
            if not mount.is_mount() or os.readlink(mount / "Applications") != "/Applications":
                raise ValueError("Missing drag-install target")
            source = mount / "SCC.app"
            if source.is_symlink() or not source.is_dir():
                raise ValueError("Expected a complete application in the image")
            image.verify_window(source, 1)
            finder.run("/usr/bin/ditto", source, installed)
        finally:
            finder.run("/usr/bin/hdiutil", "detach", mount)
            if mount.is_mount():
                raise ValueError("Test image still mounted")
            if mount.exists():
                mount.rmdir()
        image.verify_window(installed, 1)
        finder.verify_app(installed)
        portable = installed / finder.PORTABLE
        finder.run(
            portable / finder.NATIVE[0], "-I", "-B", "-S", portable / "launcher.py", "--check"
        )
        finder.run(portable / finder.NATIVE[-1], "--version")
        finder.verify_payload(portable)
        print("PASS macOS copied bundle after eject", flush=True)
        reopen = launch(installed)
        finder.verify_app(installed)
        finder.verify_payload(portable)
        print("PASS macOS first-run state, shutdown and unchanged app", flush=True)
        # Exercise the copied, re-signed core against disposable macOS source paths.
        source_test = Path(__file__).with_name("check_sources.py").resolve()
        sources = image.load(source_test)
        native = image.load(source_test.parents[2] / "desktop/native/check_native.py")
        archive = root / sources.ARCHIVE
        native.download(
            "https://github.com/syncthing/syncthing/releases/download/v2.1.6/" + sources.ARCHIVE,
            archive,
            "sha256",
            bytes.fromhex(sources.SHA256),
        )
        with tempfile.TemporaryDirectory(prefix="scc-sources-") as home:
            subprocess.run(
                [
                    portable / finder.NATIVE[0],
                    "-I",
                    "-B",
                    "-S",
                    source_test,
                    portable,
                    archive,
                ],
                cwd=home,
                env={"HOME": home, "PATH": os.defpath},
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=360,
            )
        finder.verify_app(installed)
        replacement(installed, finder, reopen)
        index = portable / "ui/index.html"
        if index.is_symlink():
            raise ValueError("Unexpected UI link")
        with index.open("ab") as stream:
            stream.write(b"<!-- fixture -->")
        check = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", installed],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        if check.returncode == 0:
            raise ValueError("Modified panel passed bundle verification")
        try:
            finder.verify_payload(portable)
        except ValueError:
            print("PASS macOS changed UI rejected by signature and manifest", flush=True)
        else:
            raise ValueError("Modified panel passed the metadata check")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--window-root", type=Path, default=image.HERE)
    parser.add_argument("--finder-root", type=Path)
    args = parser.parse_args()
    check(
        args.kit,
        args.manifest_sha256,
        args.window_root.resolve(),
        args.finder_root.resolve() if args.finder_root else None,
    )
