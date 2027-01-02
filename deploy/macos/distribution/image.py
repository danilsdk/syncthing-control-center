"""Build the Finder image from a trusted native kit and the desktop window sources."""

import argparse
import importlib.util
import json
import os
import platform
import plistlib
import re
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
NAME = "SCC-macOS-arm64.dmg"
IDENTIFIER = "com.danilsdk.syncthing-control-center"
COMPATIBILITY = {"kind": "core", "profile": 1, "protocol": 1, "host": 1}


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def signing_tools(finder_root=None):
    if finder_root is None:
        return load(HERE / "distribution/native.py")
    return load(finder_root / "package.py")


def settings(manifest, build, identity, profile):
    if (manifest["platform"], manifest["arch"]) != ("Darwin", "arm64"):
        raise ValueError("Expected macOS on Apple Silicon")
    if type(build) is not int or not 1 <= build <= 9999:
        raise ValueError("Invalid bundle version")
    if "compatibility" in manifest or identity != "-":
        contract = manifest.get("compatibility")
        if contract != COMPATIBILITY or any(
            type(contract[key]) is not type(value) for key, value in COMPATIBILITY.items()
        ):
            raise ValueError("Incompatible desktop kit")
    if identity == "-":
        if profile:
            raise ValueError("Notarization requires a Developer ID")
    else:
        if not re.fullmatch(r"Developer ID Application: [^\r\n]+ \([A-Z0-9]{10}\)", identity):
            raise ValueError("Expected the full Developer ID Application identity")
        if not profile or not profile.strip() or profile.startswith("-"):
            raise ValueError("Provide the approved notary keychain profile")
        if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
            raise ValueError("No Apple credentials in this build pipeline")
        updates = manifest.get("updates", {})
        if (
            type(updates.get("sequence")) is not int
            or updates.get("sequence") != build
            or not re.fullmatch("[0-9a-f]{64}", updates.get("publisher", ""))
        ):
            raise ValueError("Expected a matching trusted update sequence and publisher")
    return identity != "-"


def verify_window(app, build):
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if (
        info.get("CFBundleIdentifier") != IDENTIFIER
        or info.get("CFBundleExecutable") != "SCC"
        or info.get("CFBundlePackageType") != "APPL"
        or info.get("CFBundleVersion") != str(build)
        or info.get("LSMinimumSystemVersion") != "13.0"
        or info.get("LSUIElement")
        or info.get("LSBackgroundOnly")
    ):
        raise ValueError("Expected the foreground desktop application")


def seal(finder, app, original, build, identity):
    # The window builder initially seals a private copy. Only touch this stage.
    portable = app / finder.PORTABLE
    manifest = finder.verify_payload(portable)
    if manifest != original or (portable / "manifest.json").is_symlink():
        raise ValueError("The staged input changed")
    plist = app / "Contents/Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info["CFBundleVersion"] = str(build)
    plist.write_bytes(plistlib.dumps(info))
    verify_window(app, build)
    code = list(finder.native_files(portable))
    if not {portable / name for name in finder.NATIVE}.issubset(code):
        raise ValueError("Incomplete native code")
    for item in code:
        finder.run("/usr/bin/lipo", item, "-verify_arch", "arm64")
        finder.sign(item, identity, executable=True)

    # Rehash aliases too. Permit byte changes only in the code we just signed.
    actual = finder.hashes(portable)
    before = manifest["files"]
    signed = {item.resolve() for item in code}
    if actual.keys() != before.keys() or any(
        before[key] != value and (portable / key).resolve() not in signed
        for key, value in actual.items()
    ):
        raise ValueError("Unexpected change while signing the kit")
    manifest["files"] = actual
    index = portable / "manifest.json"
    index.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    finder.sign(app, identity, executable=True)
    finder.verify_app(app)
    finder.run(portable / finder.NATIVE[0], "-I", "-B", "-S", portable / "launcher.py", "--check")
    finder.run(portable / finder.NATIVE[-1], "--version")
    finder.verify_payload(portable)
    print("Signed core manifest SHA-256:", finder.digest(index), flush=True)


def package(kit, output, digest, build, identity, profile, window_root, finder_root):
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise ValueError("Build on Apple Silicon")
    kit = kit.resolve(strict=True)
    output = output.parent.resolve(strict=True) / output.name
    if output.name != NAME or output.exists() or output.is_symlink() or output.is_relative_to(kit):
        raise ValueError("Choose a new SCC-macOS-arm64.dmg outside the kit")
    # These are build tools from reviewed source checkouts, never from the input kit.
    finder = signing_tools(finder_root)
    window = load(window_root / "window/build.py")
    if not (window.HERE / "DesktopSystem.swift").is_file():
        raise ValueError("Missing Mac system menu")
    index = kit / "manifest.json"
    if index.is_symlink() or finder.digest(index) != digest:
        raise ValueError("Unverified input manifest")
    manifest = finder.verify_payload(kit)
    distribute = settings(manifest, build, identity, profile)
    with tempfile.TemporaryDirectory(prefix="scc-image-") as temp:
        stage = Path(temp).resolve()
        tree = stage / "image"
        tree.mkdir()
        app = tree / "SCC.app"
        window.build(kit, app, lab=False)
        seal(finder, app, manifest, build, identity)
        if finder.digest(index) != digest or finder.verify_payload(kit) != manifest:
            raise ValueError("The input changed during the build")
        if distribute:
            upload = stage / "SCC.zip"
            finder.run("/usr/bin/ditto", "-c", "-k", "--keepParent", app, upload)
            finder.notarize(upload, app, profile)
            finder.verify_app(app)
            finder.run("/usr/sbin/spctl", "--assess", "--type", "execute", app)
        (tree / "Applications").symlink_to("/Applications", target_is_directory=True)
        image = stage / NAME
        finder.run(
            "/usr/bin/hdiutil",
            "create",
            "-volname",
            "SCC",
            "-srcfolder",
            tree,
            "-fs",
            "HFS+",
            "-format",
            "UDZO",
            image,
        )
        if distribute:
            finder.run(
                "/usr/bin/codesign",
                "--sign",
                identity,
                "--timestamp",
                "-i",
                IDENTIFIER + ".installer",
                image,
            )
            finder.notarize(image, image, profile)
            finder.run("/usr/bin/codesign", "--verify", image)
            finder.run(
                "/usr/sbin/spctl",
                "--assess",
                "--type",
                "open",
                "--context",
                "context:primary-signature",
                image,
            )
        finder.run("/usr/bin/hdiutil", "verify", image)
        checksum = finder.digest(image)
        # Keep Finder metadata off the bundle. Publish only verified image bytes,
        # without replacing an earlier build even if the destination raced us.
        with tempfile.TemporaryDirectory(prefix=".scc-export-", dir=output.parent) as export:
            completed = Path(export) / NAME
            finder.run("/usr/bin/ditto", image, completed)
            if finder.digest(completed) != checksum:
                raise ValueError("DMG changed during export")
            if distribute:
                finder.run("/usr/bin/xcrun", "stapler", "validate", completed)
            os.link(completed, output)
    print("Developer ID and notarization checked" if distribute else "AD HOC TEST ONLY")
    print("DMG SHA-256:", checksum)
    return checksum


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--build", required=True, type=int)
    parser.add_argument("--identity", default="-")
    parser.add_argument("--notary-profile")
    parser.add_argument("--window-root", type=Path, default=HERE)
    parser.add_argument("--finder-root", type=Path, help="Optional B26 source for older builds")
    args = parser.parse_args()
    package(
        args.kit,
        args.output,
        args.manifest_sha256,
        args.build,
        args.identity,
        args.notary_profile,
        args.window_root.resolve(),
        args.finder_root.resolve() if args.finder_root else None,
    )
