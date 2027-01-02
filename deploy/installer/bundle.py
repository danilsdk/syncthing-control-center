"""Add an official Syncthing archive to an unpacked SCC build, before distribution."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

EXECUTABLE = "syncthing.exe" if os.name == "nt" else "syncthing"
VERSION = "v2.1.7"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified_binary(package):
    manifest = json.loads((package / "manifest.json").read_bytes())
    name = "syncthing/" + EXECUTABLE
    binary = package / name
    if (
        manifest["versions"]["syncthing"] != VERSION
        or binary.is_symlink()
        or binary.parent.is_symlink()
        or digest(binary) != manifest["files"][name]
    ):
        raise ValueError("Invalid Syncthing package")
    return binary


def bundle(package, archive):
    release = Path(__file__).resolve().parents[1] / "syncthing/release.json"
    spec = json.loads(release.read_bytes())
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    target = {
        ("Windows", "amd64"): "windows-amd64",
        ("Darwin", "arm64"): "macos-arm64",
    }[(platform.system(), platform.machine().lower())]
    asset = spec["assets"][target]
    if (
        manifest["platform"] != platform.system()
        or manifest["arch"] != platform.machine()
        or spec["version"] != VERSION
        or asset["executable"] != EXECUTABLE
    ):
        raise ValueError("Unexpected distribution")
    out = package / "syncthing"
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != asset["sha256"]:
            raise ValueError("Unexpected Syncthing archive digest")
        with ZipFile(stream) as z:
            prefix = Path(asset["name"]).stem + "/"
            names = (EXECUTABLE, "LICENSE.txt", "AUTHORS.txt", "README.txt")
            contents = {name: z.read(prefix + name) for name in names}
    # Resolve at build time only. The portable app needs no package manager or internet.
    with tempfile.TemporaryDirectory() as temp:
        target = Path(temp) / "tls"
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--target",
                target,
                "--python",
                sys.executable,
                "--only-binary",
                ":all:",
                "--require-hashes",
                "-r",
                Path(__file__).with_name("pairing-requirements.txt"),
            ],
            check=True,
        )
        shutil.copytree(
            target,
            package / "tls",
            ignore=shutil.ignore_patterns(
                "bin", "__pycache__", "*.pyc", ".lock", ".gitignore", ".cache"
            ),
        )
    for path in (package / "tls").rglob("*"):
        if path.is_file():
            manifest["files"][path.relative_to(package).as_posix()] = digest(path)
    out.mkdir()
    for name, data in contents.items():
        path = out / name
        path.write_bytes(data)
        manifest["files"]["syncthing/" + name] = digest(path)
    (out / EXECUTABLE).chmod(0o755)
    manifest["versions"]["syncthing"] = VERSION
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    verified_binary(package)
    print("SCC with Syncthing. Manifest SHA-256:", digest(manifest_path))


def sign_update(package, private_key, output):
    # Signing imports the kit's dependencies after the file inventory is frozen.
    # Bytecode in tls/ would make a fresh signed kit fail its own removal check.
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(package / "tls"))
    try:
        _sign_update(package, private_key, output)
    finally:
        del sys.path[0]
        sys.dont_write_bytecode = previous


def _sign_update(package, private_key, output):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.from_private_bytes(private_key.read_bytes())
    raw = (package / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    if key.public_key().public_bytes_raw().hex() != manifest["updates"]["publisher"]:
        raise ValueError("Unexpected signing key")
    with ZipFile(output, "x", compression=8, compresslevel=4) as archive:
        archive.writestr("publisher.sig", key.sign(raw))
        archive.writestr("manifest.json", raw)
        for name, sha in manifest["files"].items():
            path = package / name
            if not path.resolve().is_relative_to(package.resolve()) or digest(path) != sha:
                raise ValueError("Changed package")
            archive.write(path, name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--signing-key", type=Path)
    parser.add_argument("--update", type=Path)
    args = parser.parse_args()
    if bool(args.signing_key) != bool(args.update):
        parser.error("Provide both signing key and new update path")
    bundle(args.package, args.archive)
    if args.update:
        sign_update(args.package, args.signing_key, args.update)
