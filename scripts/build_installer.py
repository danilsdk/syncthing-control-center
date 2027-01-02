"""Build the native, relocatable SCC directory from clean, trusted runtime distributions."""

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

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {
    "app/delivery/tracker.py",
    "app/file_gateway/service.py",
    "app/reconciliation/service.py",
    "app/main.py",
}
WIN = sys.platform == "win32"
PYTHON = Path("python.exe" if WIN else "bin/python3.12")


def verify_wheel(wheel: Path) -> None:
    with ZipFile(wheel) as archive:
        missing = REQUIRED.difference(archive.namelist())
        if missing:
            raise ValueError(f"Incomplete SCC wheel: {sorted(missing)}")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_modules(source, target):
    for file in source.rglob("*.py"):
        if file.is_symlink() or not file.resolve().is_relative_to(source.resolve()):
            raise ValueError("Unexpected module link")
        dest = target / file.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)


def build(options, stage):
    def run(*cmd, cwd=stage):
        subprocess.run(cmd, check=True, cwd=cwd)

    backend = ROOT / "backend"
    source = stage / "source"
    copy_modules(backend / "app", source / "app")
    shutil.copyfile(backend / "pyproject.toml", source / "pyproject.toml")
    run("uv", "build", "--wheel", "--python", sys.executable, "--out-dir", stage, source)
    (wheel,) = stage.glob("*.whl")
    verify_wheel(wheel)
    package = stage / "SCC"
    library = package / "library"
    run(
        "uv",
        "pip",
        "install",
        "--target",
        library,
        "--python",
        sys.executable,
        "--only-binary",
        ":all:",
        "--no-deps",
        "-r",
        backend / "requirements.txt",
        wheel,
    )
    # CLI entry points and local wheel URLs embed absolute paths from the build host.
    for path in library.glob("*.dist-info/direct_url.json"):
        path.unlink()
    if (library / "bin").is_dir():
        shutil.rmtree(library / "bin")
    copy_modules(backend / "migrations", library / "migrations")
    copy_modules(ROOT / "agent", library / "agent")
    copy_modules(ROOT / "deploy/installer/desktop", library / "desktop")
    shutil.copyfile(ROOT / "deploy/compose/image/runtime.py", library / "runtime.py")
    for path in (ROOT / "deploy/installer").iterdir():
        if path.suffix in {".py", ".js", ".css", ".html"}:
            shutil.copyfile(path, package / path.name)

    run(
        sys.executable,
        "scripts/run_node.py",
        "npm",
        "ci",
        "--no-audit",
        "--no-fund",
        cwd=ROOT / "frontend",
    )
    run(sys.executable, "scripts/run_node.py", "npm", "run", "build", cwd=ROOT / "frontend")
    shutil.copytree(ROOT / "frontend/dist", package / "ui")
    for subset in ("latin", "cyrillic"):
        font = f"inter-{subset}.woff2"
        shutil.copyfile(ROOT / "frontend/src/fonts" / font, package / font)
    shutil.copytree(options.postgres_root, package / "postgres", symlinks=True)
    shutil.copytree(
        options.python_root,
        package / "python",
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "site-packages", "*.pyc", "Scripts"),
    )
    for link in package.rglob("*"):
        if link.is_symlink() and (
            Path(os.readlink(link)).is_absolute()
            or not link.resolve(strict=True).is_relative_to(package)
        ):
            raise ValueError(f"Non-portable symlink: {link.name}")
    for path in (
        package / "python" / PYTHON,
        package / "postgres/bin" / ("postgres.exe" if WIN else "postgres"),
    ):
        if not path.is_file():
            raise ValueError(f"Missing native executable: {path.name}")
    if WIN:
        if not (package / "python/pythonw.exe").is_file():
            raise ValueError("Missing windowless Python runtime")
        (package / "SCC.cmd").write_text(
            '@echo off\nstart "" "%~dp0python\\pythonw.exe" -I -B -S "%~dp0launcher.py"\n',
            encoding="ascii",
        )
    else:
        script = package / "SCC.command"
        script.write_text(
            '#!/bin/sh\ncd "$(dirname "$0")" || exit 1\n'
            "nohup ./python/bin/python3.12 -I -B -S ./launcher.py "
            "</dev/null >/dev/null 2>&1 &\n"
        )
        script.chmod(0o755)
    check = subprocess.check_output(
        [package / "python" / PYTHON, "-I", "-B", "-S", package / "launcher.py", "--check"],
        cwd=stage,
        timeout=60,
        text=True,
    )
    manifest = {
        "platform": platform.system(),
        "arch": platform.machine(),
        "versions": json.loads(check),
        "wheel_sha256": digest(wheel),
        "files": {
            p.relative_to(package).as_posix(): digest(p)
            for p in sorted(package.rglob("*"))
            if p.is_file()
        },
    }
    if "library/desktop/channel.py" in manifest["files"]:
        manifest["compatibility"] = {"kind": "core", "profile": 1, "protocol": 1, "host": 1}
    if getattr(options, "publisher_key", None):
        key = options.publisher_key.read_bytes()
        if len(key) != 32 or options.sequence < 1:
            raise ValueError("Provide raw Ed25519 public key and positive build sequence")
        manifest["updates"] = {"publisher": key.hex(), "sequence": options.sequence}
    (package / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("python-root", "postgres-root", "output"):
        parser.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--publisher-key", type=Path)
    parser.add_argument("--sequence", type=int, default=1)
    options = parser.parse_args()
    if sys.version_info[:2] != (3, 12) or sys.platform not in {"win32", "darwin"}:
        parser.error("Use native CPython 3.12 on Windows or macOS")
    out = options.output
    if out.exists() or any(
        out.is_relative_to(p) for p in (options.python_root, options.postgres_root, ROOT)
    ):
        parser.error("Choose a new directory outside the sources and runtime inputs")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as stage:
        package = build(options, Path(stage))
        if WIN:
            # A directory moved out of a private temp tree retains its restrictive ACL.
            # Let the installed files inherit the destination user's permissions.
            shutil.copytree(package, out)
        else:
            package.rename(out)
    print(f"SCC built. Manifest SHA-256: {digest(out / 'manifest.json')}")


if __name__ == "__main__":
    main()
