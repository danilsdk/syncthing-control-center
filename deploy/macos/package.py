"""Wrap a verified Apple Silicon portable kit in an SCC.app and drag-install DMG."""

import argparse
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORTABLE = Path("Contents/Resources/Portable")
NATIVE = (
    "python/bin/python3.12",
    "postgres/bin/postgres",
    "postgres/bin/initdb",
    "postgres/bin/pg_ctl",
    "syncthing/syncthing",
)
MACH_MAGIC = {
    bytes.fromhex(value)
    for value in (
        "feedface",
        "cefaedfe",
        "feedfacf",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
        "bfbafeca",
    )
}


def run(*args, capture=False):
    return subprocess.run(args, check=True, text=True, capture_output=capture).stdout


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def files(root):
    for path in sorted(root.rglob("*")):
        if path.is_symlink() and (
            Path(os.readlink(path)).is_absolute()
            or not path.resolve(strict=True).is_relative_to(root)
        ):
            raise ValueError(f"Non-portable symlink: {path.relative_to(root)}")
        if path.is_file() and path != root / "manifest.json":
            yield path


def hashes(root):
    return {path.relative_to(root).as_posix(): digest(path) for path in files(root)}


def verify_payload(root):
    manifest = json.loads((root / "manifest.json").read_bytes())
    if (manifest["platform"], manifest["arch"]) != ("Darwin", "arm64"):
        raise ValueError("The complete Apple Silicon portable kit is required")
    if "syncthing" not in manifest["versions"] or any(
        not (root / name).is_file()
        for name in (
            *NATIVE,
            "launcher.py",
            "ui/index.html",
            "tls/cryptography/__init__.py",
        )
    ):
        raise ValueError("The portable kit is missing a required component")
    for name in NATIVE:
        if not os.access(root / name, os.X_OK):
            raise ValueError(f"Native component is not executable: {name}")
    actual = hashes(root)
    expected = manifest["files"]
    if actual != expected:
        names = sorted(
            name
            for name in actual.keys() | expected.keys()
            if actual.get(name) != expected.get(name)
        )
        raise ValueError(f"Portable manifest mismatch: {', '.join(names[:5])}")
    return manifest


def native_files(root):
    for path in files(root):
        if path.is_symlink():
            continue
        with path.open("rb") as source:
            magic = source.read(4)
        if magic in MACH_MAGIC and run(
            "/usr/bin/file", "-b", path, capture=True
        ).startswith("Mach-O"):
            yield path


def verify_app(app):
    verify_payload(app / PORTABLE)
    code = [app / "Contents/MacOS/SCC", *native_files(app / PORTABLE)]
    for binary in code:
        run("/usr/bin/lipo", binary, "-verify_arch", "arm64")
    run("/usr/bin/codesign", "--verify", "--strict", "--all-architectures", *code)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    print(f"Verified bundle and {len(code)} native signatures", flush=True)


def sign(path, identity, *, executable=False):
    policy = []
    if identity != "-":
        policy = ["--timestamp"]
        if executable:
            policy += ["--options", "runtime"]
    run("/usr/bin/codesign", "--force", "--sign", identity, *policy, path)


def notarize(upload, target, profile):
    result = json.loads(
        run(
            "/usr/bin/xcrun",
            "notarytool",
            "submit",
            upload,
            "--keychain-profile",
            profile,
            "--wait",
            "--output-format",
            "json",
            capture=True,
        )
    )
    print(f"Apple notarization: {result['id']} ({result['status']})", flush=True)
    if result["status"] != "Accepted":
        raise ValueError("Apple rejected the submission. Inspect its notarytool log.")
    run("/usr/bin/xcrun", "stapler", "staple", target)
    run("/usr/bin/xcrun", "stapler", "validate", target)


def build(archive, output, sha256, identity, profile, build_number):
    if digest(archive) != sha256:
        raise ValueError("Portable archive SHA-256 does not match")
    if output.exists() or output.is_symlink():
        raise ValueError("Choose a new DMG path")

    with tempfile.TemporaryDirectory(prefix="scc-dmg-") as temp:
        stage = Path(temp).resolve()
        with tarfile.open(archive, "r:gz") as source:
            source.extractall(stage / "input", filter="data")
        kit = stage / "input/SCC"
        manifest = verify_payload(kit)

        installer = stage / "image"
        app = installer / "SCC.app"
        executable = app / "Contents/MacOS/SCC"
        executable.parent.mkdir(parents=True)
        portable = app / PORTABLE
        portable.parent.mkdir()
        kit.rename(portable)
        shutil.copyfile(HERE / "startup.py", portable.with_name("startup.py"))
        info = plistlib.loads((HERE / "Info.plist").read_bytes())
        info["CFBundleVersion"] = build_number
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        run(
            "/usr/bin/xcrun",
            "swiftc",
            "-O",
            "-target",
            "arm64-apple-macos13.0",
            HERE / "Launcher.swift",
            "-o",
            executable,
        )

        code = list(native_files(portable))
        if not {portable / name for name in NATIVE}.issubset(code):
            raise ValueError("A required native component is not Mach-O")
        for binary in code:
            sign(binary, identity, executable=True)

        # codesign rewrites Mach-O bytes, including aliased files in the manifest.
        # Seal the refreshed manifest with the outer bundle signature.
        manifest["files"] = hashes(portable)
        (portable / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        sign(app, identity, executable=True)
        verify_app(app)
        run(portable / NATIVE[0], "-I", "-B", "-S", portable / "launcher.py", "--check")
        run(portable / NATIVE[-1], "--version")

        if profile:
            upload = stage / "SCC.zip"
            run("/usr/bin/ditto", "-c", "-k", "--keepParent", app, upload)
            notarize(upload, app, profile)
            verify_app(app)

        (installer / "Applications").symlink_to(
            "/Applications", target_is_directory=True
        )
        image = stage / "SCC.dmg"
        run(
            "/usr/bin/hdiutil",
            "create",
            "-volname",
            "SCC",
            "-srcfolder",
            installer,
            "-fs",
            "HFS+",
            "-format",
            "UDZO",
            image,
        )
        if profile:
            sign(image, identity)
            notarize(image, image, profile)
            run("/usr/bin/codesign", "--verify", image)
            run(
                "/usr/sbin/spctl",
                "--assess",
                "--type",
                "open",
                "--context",
                "context:primary-signature",
                image,
            )
        run("/usr/bin/hdiutil", "verify", image)
        # A concurrent build must not overwrite previously exported evidence.
        with tempfile.TemporaryDirectory(
            prefix="scc-export-", dir=output.parent
        ) as export:
            completed = Path(export) / "SCC.dmg"
            run("/usr/bin/ditto", image, completed)
            if profile:
                run("/usr/bin/xcrun", "stapler", "validate", completed)
            os.link(completed, output)
    print(f"DMG SHA-256 {digest(output)}  {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("build", help="Build and verify a new DMG")
    pack.add_argument("archive", type=Path)
    pack.add_argument("output", type=Path)
    pack.add_argument("--sha256", required=True)
    pack.add_argument("--identity", help="Developer ID Application identity")
    pack.add_argument("--notary-profile", help="Keychain profile for notarytool")
    pack.add_argument("--build-number", default="1")
    verify = commands.add_parser(
        "verify", help="Verify an installed or mounted SCC.app"
    )
    verify.add_argument("app", type=Path)
    args = parser.parse_args()
    if sys.version_info < (3, 12) or (platform.system(), platform.machine()) != (
        "Darwin",
        "arm64",
    ):
        parser.error("Use native CPython 3.12+ on Apple Silicon")
    try:
        if args.command == "verify":
            verify_app(args.app.resolve(strict=True))
            return
        if not re.fullmatch(r"[a-fA-F0-9]{64}", args.sha256):
            parser.error(
                "--sha256 must contain the 64 hexadecimal digits of the verified kit"
            )
        if bool(args.identity) != bool(args.notary_profile):
            parser.error("Provide both --identity and --notary-profile for a release")
        if args.identity and not args.identity.startswith("Developer ID Application: "):
            parser.error("Use the full Developer ID Application identity")
        if not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[0-9]{1,2}){0,2}", args.build_number):
            parser.error("Use a positive macOS build number, for example 12 or 12.1")
        if args.output.suffix.lower() != ".dmg":
            parser.error("Choose an output path ending in .dmg")
        build(
            args.archive,
            args.output,
            args.sha256.lower(),
            args.identity or "-",
            args.notary_profile,
            args.build_number,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as error:
        parser.exit(1, f"SCC packaging: {error}\n")


if __name__ == "__main__":
    main()
