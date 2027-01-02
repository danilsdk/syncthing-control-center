"""Verify the preview in a disposable administrative image, without installing software."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(ROOT / "scripts"))
import build_windows_installer as build  # noqa: E402


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def extract(exe, msi):
    script = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
$a = [Reflection.Assembly]::ReflectionOnlyLoadFrom($env:SCC_EXE)
$s = $a.GetManifestResourceStream('Desktop.msi')
$t = [IO.File]::Open($env:SCC_MSI,[IO.FileMode]::CreateNew)
try { $s.CopyTo($t) } finally { $t.Dispose(); $s.Dispose() }
"""
    system = Path(os.environ["SystemRoot"]) / "System32"
    subprocess.run(
        [
            str(system / "WindowsPowerShell/v1.0/powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ],
        env=dict(os.environ, SCC_EXE=str(exe), SCC_MSI=str(msi)),
        check=True,
        timeout=90,
    )


def image(msi, target):
    target.mkdir()
    program = Path(os.environ["SystemRoot"]) / "System32/msiexec.exe"
    # MSI property values must be quoted after the equal sign.
    command = f'"{program}" /a "{msi}" /qn TARGETDIR="{target}"'
    subprocess.run(
        command,
        executable=str(program),
        check=True,
        timeout=240,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return target / "Programs" / build.FOLDER


def changed_copy(exe, msi, output):
    # Flip a byte inside the MSI resource. Do not edit PE headers or executable code.
    with msi.open("rb") as package:
        prefix = package.read(256)
    with exe.open("rb") as stream:
        import mmap

        with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            start = data.find(prefix)
            require(start >= 0 and data.find(prefix, start + 1) == -1, "Cannot identify unique MSI")
    shutil.copyfile(exe, output)
    with output.open("r+b") as stream:
        stream.seek(start + 128)
        stream.write(bytes([prefix[128] ^ 1]))
    result = subprocess.run([str(output), "--verify"], timeout=120)
    require(result.returncode == 1, "Changed resource was not rejected by setup")


def verify(folder, kit, app):
    exe = folder / build.SETUP
    report = json.loads((folder / "versions.json").read_text(encoding="ascii"))
    hashes = report["sha256"]
    require(report["channel"] == "preview" and report["signed"] is False, "Preview only")
    require(hashes[build.RUNTIME] == build.RUNTIME_SHA, "Unexpected runtime")
    require(build.digest(exe) == hashes[build.SETUP], "Changed EXE")
    require(
        (folder / (build.SETUP + ".sha256")).read_text().split()
        == [hashes[build.SETUP], build.SETUP],
        "Unexpected checksum",
    )
    paths, manifest = build.sources(kit, app)
    require(
        report["versions"] == manifest["versions"] and report["sdk"] == build.SDK,
        "Different components",
    )
    subprocess.run([str(exe), "--verify"], check=True, timeout=120)
    result = subprocess.run([str(exe), "--unexpected"], timeout=30)
    require(result.returncode == 2, "Unexpected arguments accepted")
    with tempfile.TemporaryDirectory(prefix="scc-image-") as work:
        stage = Path(work)
        msi = stage / "Desktop.msi"
        extract(exe, msi)
        require(build.digest(msi) == hashes[msi.name], "Changed embedded MSI")
        changed_copy(exe, msi, stage / "Changed.exe")
        print("PASS embedded SHA-256, rejected damaged MSI and unexpected arguments", flush=True)
        index = stage / build.INDEX
        build.index(index, paths)
        paths[build.INDEX] = index
        require(build.digest(index) == hashes[build.INDEX], "Wrong file inventory")
        target = stage / "Образ SCC 例"
        installed = image(msi, target)
        actual = {
            file.relative_to(installed).as_posix()
            for file in installed.rglob("*")
            if file.is_file()
        }
        require(actual == paths.keys(), "Missing or unexpected file")
        require(
            all(
                build.digest(installed / name) == build.digest(source)
                for name, source in paths.items()
            ),
            "Payload changed",
        )
        print(f"PASS administrative image with Unicode path and {len(paths)} matching files")
        print("NOT TESTED per-user installation, update, startup, removal or missing WebView2")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("folder", "kit", "app"):
        parser.add_argument("--" + argument, required=True, type=Path)
    args = parser.parse_args()
    verify(args.folder.absolute(), args.kit.absolute(), args.app.absolute())
