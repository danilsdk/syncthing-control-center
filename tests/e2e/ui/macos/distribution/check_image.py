"""Verify the ad-hoc Finder image on an isolated Apple Silicon PR runner."""

import argparse
import importlib.util
import os
import platform
import subprocess
import tempfile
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


def check(kit, digest, window, finder_root):
    if not hosted():
        raise ValueError("This test needs a disposable Apple Silicon PR runner")
    finder = image.load(finder_root / "package.py")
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
    parser.add_argument("--window-root", required=True, type=Path)
    parser.add_argument("--finder-root", required=True, type=Path)
    args = parser.parse_args()
    check(args.kit, args.manifest_sha256, args.window_root.resolve(), args.finder_root.resolve())
