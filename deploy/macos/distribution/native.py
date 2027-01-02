"""Apple Silicon bundle checks and signing for the desktop image.

Keep the portable layout and signing order used by B26. This module has no
installer UI, archive extraction, launch agent or runtime profile access.
"""

import hashlib
import json
import os
import subprocess
from itertools import batched
from pathlib import Path

PORTABLE = Path("Contents/Resources/Portable")
NATIVE = (
    "python/bin/python3.12",
    "postgres/bin/postgres",
    "postgres/bin/initdb",
    "postgres/bin/pg_ctl",
    "syncthing/syncthing",
)
REQUIRED = {
    *NATIVE,
    "launcher.py",
    "library/desktop/channel.py",
    "tls/cryptography/__init__.py",
    "ui/index.html",
}
MAGIC = {
    number.to_bytes(4, order)
    for number in (0xFEEDFACE, 0xFEEDFACF, 0xCAFEBABE, 0xCAFEBABF)
    for order in ("little", "big")
}


def run(*args, capture=False):
    return subprocess.run(args, check=True, capture_output=capture, text=True).stdout


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def files(root):
    """Match the kit's inventory, including aliases but not the manifest itself."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid bundle payload")
    resolved = root.resolve(strict=True)
    pending = [root]
    while pending:
        for path in sorted(pending.pop().iterdir()):
            if path.is_symlink():
                try:
                    target = path.resolve(strict=True)
                except (OSError, RuntimeError) as error:
                    raise ValueError("Unreadable bundle link") from error
                if (
                    path == root / "manifest.json"
                    or Path(os.readlink(path)).is_absolute()
                    or not target.is_relative_to(resolved)
                ):
                    raise ValueError("Unexpected bundle link")
                if path.is_dir():
                    continue
            elif path.is_dir():
                pending.append(path)
                continue
            if not path.is_file():
                raise ValueError("Special file in bundle")
            if path != root / "manifest.json":
                yield path


def hashes(root):
    return {path.relative_to(root).as_posix(): digest(path) for path in files(root)}


def verify_payload(root):
    index = root / "manifest.json"
    if root.is_symlink() or index.is_symlink() or not index.is_file():
        raise ValueError("Unexpected bundle manifest")
    manifest = json.loads(index.read_bytes())
    if (manifest["platform"], manifest["arch"]) != ("Darwin", "arm64"):
        raise ValueError("Expected macOS on Apple Silicon")
    expected = manifest["files"]
    if "syncthing" not in manifest["versions"] or not REQUIRED <= expected.keys():
        raise ValueError("Incomplete desktop payload")
    if hashes(root) != expected:
        raise ValueError("Bundle inventory mismatch")
    if any(not os.access(root / name, os.X_OK) for name in NATIVE):
        raise ValueError("Missing executable permission")
    return manifest


def native_files(root):
    for path in files(root):
        if path.is_symlink():
            continue
        with path.open("rb") as stream:
            prefix = stream.read(4)
        # Universal binaries and Java class files can share a magic value.
        if prefix in MAGIC and run("/usr/bin/file", "-b", path, capture=True).startswith("Mach-O"):
            yield path


def verify_app(app):
    root = app / PORTABLE
    verify_payload(root)
    code = [app / "Contents/MacOS/SCC", *native_files(root)]
    if not {root / name for name in NATIVE}.issubset(code):
        raise ValueError("Missing native code")
    for path in code:
        run("/usr/bin/lipo", path, "-verify_arch", "arm64")
    for batch in batched(code, 64):
        run("/usr/bin/codesign", "--verify", "--strict", "--all-architectures", *batch)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)


def sign(path, identity, *, executable=False):
    flags = ["--timestamp=none"] if identity == "-" else ["--timestamp"]
    if executable and identity != "-":
        flags.extend(["--options", "runtime"])
    run("/usr/bin/codesign", "--force", "--sign", identity, *flags, path)


def notarize(upload, target, profile):
    if not profile or os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        raise ValueError("Notarization requires a release host")
    result = run(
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
    if json.loads(result).get("status") != "Accepted":
        raise ValueError("Apple did not accept the uploaded package")
    for action in ("staple", "validate"):
        run("/usr/bin/xcrun", "stapler", action, target)
