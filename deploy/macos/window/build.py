"""Build the stand-alone desktop host for a trusted, unpacked lab kit."""

import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parents[2] / "tests/e2e/ui/macos/window/Lab.swift"


def verify(kit):
    manifest = json.loads((kit / "manifest.json").read_bytes())
    if (manifest["platform"], manifest["arch"]) != ("Darwin", "arm64"):
        raise ValueError("A macOS arm64 kit is required")
    if (
        not {
            "library/desktop/channel.py",
            "launcher.py",
            "ui/index.html",
            "postgres/bin/postgres",
            "syncthing/syncthing",
            "python/bin/python3.12",
        }
        <= manifest["files"].keys()
    ):
        raise ValueError("Desktop kit is incomplete")
    actual = {}
    for file in kit.rglob("*"):
        if file.is_symlink() and (
            Path(os.readlink(file)).is_absolute()
            or not file.resolve(strict=True).is_relative_to(kit)
        ):
            raise ValueError("Non-portable kit link")
        if file.is_file() and file != kit / "manifest.json":
            with file.open("rb") as stream:
                actual[file.relative_to(kit).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    if actual != manifest["files"]:
        raise ValueError("Changed desktop kit")
    for item in ("postgres/bin/postgres", "syncthing/syncthing", "python/bin/python3.12"):
        if not os.access(kit / item, os.X_OK):
            raise ValueError("Non-executable kit component")


def compile_host(dest, lab=False):
    sources = sorted(HERE.glob("*.swift"))
    extra = ["-D", "SCC_LAB", LAB] if lab else []
    if HERE / "DesktopSystem.swift" in sources:
        extra.extend(["-D", "SCC_SYSTEM"])
        if lab:
            extra.append(LAB.parent.parent / "system/SystemLab.swift")
    subprocess.run(
        [
            "/usr/bin/xcrun",
            "swiftc",
            "-parse-as-library",
            "-swift-version",
            "5",
            "-target",
            "arm64-apple-macos13.0",
            "-O",
            *sources,
            *extra,
            "-o",
            dest,
        ],
        check=True,
    )
    arches = subprocess.check_output(["/usr/bin/lipo", "-archs", dest], text=True)
    if arches.split() != ["arm64"]:
        raise ValueError("Expected a native arm64 executable")


def build(kit, output, lab):
    if (
        output.suffix != ".app"
        or output.exists()
        or output.is_symlink()
        or output.is_relative_to(kit)
    ):
        raise ValueError("Choose a new app path outside the kit")
    verify(kit)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".scc-window-") as directory:
        app = Path(directory) / "SCC.app"
        binary = app / "Contents/MacOS/SCC"
        binary.parent.mkdir(parents=True)
        compile_host(binary, lab)
        portable = app / "Contents/Resources/Portable"
        shutil.copytree(kit, portable, symlinks=True)
        verify(portable)
        info = dict(
            CFBundleName="SCC",
            CFBundleDisplayName="SCC",
            CFBundleDevelopmentRegion="ru",
            CFBundleIdentifier="com.danilsdk.scc.window-lab"
            if lab
            else "com.danilsdk.syncthing-control-center",
            CFBundleExecutable="SCC",
            CFBundlePackageType="APPL",
            CFBundleShortVersionString="0.1.0",
            CFBundleVersion="1",
            LSMinimumSystemVersion="13.0",
            NSHighResolutionCapable=True,
            NSLocalNetworkUsageDescription="SCC подключает компьютеры в локальной сети.",
            NSAppTransportSecurity={"NSAllowsLocalNetworking": True},
        )
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["/usr/bin/codesign", "--sign", "-", "--timestamp=none", app], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
        verify(portable)
        app.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--lab", action="store_true")
    parser.add_argument("--compile-only", action="store_true")
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        parser.error("Build on macOS with Apple Silicon")
    if args.compile_only:
        with tempfile.TemporaryDirectory() as work:
            compile_host(Path(work) / "SCC", args.lab)
    elif args.kit and args.output:
        build(args.kit.resolve(strict=True), args.output.absolute(), args.lab)
    else:
        parser.error("Provide --kit and --output or --compile-only")
