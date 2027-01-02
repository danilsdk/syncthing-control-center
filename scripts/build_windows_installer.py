"""Build the per-user Windows x64 preview with the native Windows Installer SDK."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections import defaultdict
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "deploy/windows"
APP = (
    "SCC.exe",
    "WebView2Loader.dll",
    "Microsoft.Web.WebView2.Core.dll",
    "Microsoft.Web.WebView2.WinForms.dll",
)
NAME = "Syncthing Control Center Preview"
FOLDER = "SCC Desktop Preview"
NAMESPACE = uuid.UUID("3830f421-7937-48d0-b249-37ac71faaddb")
RUNTIME = "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
RUNTIME_SHA = "3676000d661ef2532b384d985c4e508862f3f7c0426a9e7c66895c28d9f0c8ac"
SDK = "1.0.4402.50"
LIBRARIES = {
    APP[1]: "aab9cedc175f7c4173a864e4d8b5708ccde7a2bd5fd07ea7365e85944e6aaff3",
    APP[2]: "e0d7ce1a7cd11f5ba3ca15986eef8fee405b40b72aa69d0fa98030baa910b9e7",
    APP[3]: "8427511721a4cb7ada8d0e4466a46ef34106a20f9dfdf51f3ff0b12d969ec494",
}
SETUP = "SCC-Windows-x64.exe"
INDEX = "SCC.files"


def guid(value):
    return "{" + str(uuid.uuid5(NAMESPACE, value)).upper() + "}"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_name(name):
    if not name or not name.isascii() or len(name) > 180:
        raise ValueError("Invalid Windows package path")
    for item in name.split("/"):
        if (
            not item
            or item.endswith((" ", "."))
            or item[0] == " "
            or re.search(r'[\\:*?"<>|\x00-\x1f]', item)
            or PurePosixPath(item).name != item
            or re.match(r"^(aux|con|prn|nul|com\d|lpt\d)(\.|$)", item, re.I)
        ):
            raise ValueError("Unsafe Windows package path")


def plain(path):
    if (
        not path.is_file()
        or path.is_symlink()
        or (hasattr(path, "is_junction") and path.is_junction())
        or path.resolve(strict=True) != path.absolute()
    ):
        raise ValueError("Expected an ordinary file")
    return path


def sources(kit, app):
    metadata = json.loads(plain(kit / "manifest.json").read_bytes())
    if (metadata["platform"], metadata["arch"].lower()) != ("Windows", "amd64"):
        raise ValueError("Windows AMD64 core required")
    expected_contract = {"kind": "core", "host": 1, "protocol": 1, "profile": 1}
    contract = metadata.get("compatibility")
    if contract != expected_contract or any(
        type(contract[key]) is not type(value) for key, value in expected_contract.items()
    ):
        raise ValueError("Unsupported core contract")
    required = {
        "launcher.py",
        "library/desktop/channel.py",
        "ui/index.html",
        "python/pythonw.exe",
        "python/Lib/urllib/__init__.py",
        "python/Lib/email/mime/__init__.py",
        "python/Lib/pydoc_data/__init__.py",
        "postgres/bin/postgres.exe",
        "syncthing/syncthing.exe",
    }
    expected = metadata["files"]
    if not required <= expected.keys() or "manifest.json" in expected:
        raise ValueError("Incomplete core")
    paths = {}
    seen = set()
    for name, checksum in sorted(expected.items()):
        validate_name(name)
        path = plain(kit / name)
        if name.lower() in seen or name.lower() == "manifest.json" or digest(path) != checksum:
            raise ValueError("Changed, linked or duplicate core file")
        paths["Core/" + name] = path
        seen.add(name.lower())
    paths["Core/manifest.json"] = kit / "manifest.json"
    for name in APP:
        paths[name] = plain(app / name)
    if any(digest(paths[name]) != expected for name, expected in LIBRARIES.items()):
        raise ValueError("Incorrect WebView2 SDK")
    exe = paths["SCC.exe"].read_bytes()
    if "SCC Preview A45".encode("utf-16le") not in exe or any(
        tag in exe for tag in (b"InterceptPrompts", b"ProbeExchange", b"laboratoryStarted")
    ):
        raise ValueError("Use the separate -Preview host, not a lab or release build")
    return paths, metadata


def msi_name(index, value):
    if len(value) > 255:
        raise ValueError("Filename too long")
    return f"S{index:07d}|{value}"


def package(target, paths, version, product):
    # The SCC build uses native Windows CPython 3.12. This module is not shipped with SCC.
    import msilib as m
    from msilib import schema, sequence

    if not m.Win64 or target.exists():
        raise ValueError("Use a new MSI path and x64 Python")
    db = m.init_database(str(target), schema, NAME, product, version, "SCC Project")
    summary = db.GetSummaryInformation(3)
    summary.SetProperty(m.PID_PAGECOUNT, 500)
    # Long filenames, compressed source, no elevated privileges required.
    summary.SetProperty(m.PID_WORDCOUNT, 10)
    summary.Persist()
    del summary
    tables = defaultdict(list)
    for table in sequence.tables:
        for action, condition, order in getattr(sequence, table):
            if action == "LaunchConditions":
                order = 350
            if action == "RemoveExistingProducts":
                # Place the major upgrade inside the transaction before writing new files.
                order = 1501
            if action in {"ExitDialog", "FatalError", "UserExit"}:
                continue
            tables[table].append((action, condition, order))

    upgrade = guid("preview-upgrade")
    tables["Property"] = [
        ("UpgradeCode", upgrade),
        ("SecureCustomProperties", "SCCOLDER;SCCNEWER"),
        ("ARPNOMODIFY", "1"),
        ("ARPNOREPAIR", "1"),
        ("REBOOT", "ReallySuppress"),
        ("MSIRESTARTMANAGERCONTROL", "DisableShutdown"),
    ]
    tables["Upgrade"] = [
        (upgrade, None, version, None, 0, None, "SCCOLDER"),
        (upgrade, version, None, None, 258, None, "SCCNEWER"),
    ]
    tables["LaunchCondition"] = [
        ("Installed OR (VersionNT64 AND NOT ALLUSERS)", "Use per-user Windows x64 setup."),
        ("Installed OR NOT SCCNEWER", "The same or a newer SCC Preview is already installed."),
    ]
    tables["Directory"] = [
        ("TARGETDIR", None, "SourceDir"),
        ("LocalAppDataFolder", "TARGETDIR", "."),
        ("ProgramMenuFolder", "TARGETDIR", "."),
        ("ProgramsDir", "LocalAppDataFolder", "Programs"),
        ("SccDir", "ProgramsDir", "SCCPREV|" + FOLDER),
    ]
    tables["Feature"] = [("Desktop", None, NAME, "SCC Windows x64", 1, 1, "SccDir", 0)]
    directories = {"": "SccDir"}
    cabinet = []
    for i, (name, path) in enumerate(sorted(paths.items()), start=1):
        parent = ""
        for part in name.split("/")[:-1]:
            child = parent + part + "/"
            if child not in directories:
                number = len(directories)
                directories[child] = "D" + str(number)
                tables["Directory"].append(
                    (directories[child], directories[parent], msi_name(number, part))
                )
            parent = child
        directory = directories[parent]
        file_id = "Host" if name == "SCC.exe" else "F" + str(i)
        component = "C" + directory
        filename = name.rsplit("/", 1)[-1]
        tables["File"].append(
            (
                file_id,
                component,
                msi_name(100000 + i, filename),
                path.stat().st_size,
                None,
                None,
                512,
                i,
            )
        )
        cabinet.append((str(path), file_id))
    # One per-user component per directory. The profile is never part of the MSI.
    for folder, directory in directories.items():
        key = "K" + directory
        component = "C" + directory
        tables["Component"].append(
            (component, guid("preview/" + folder), directory, 260, None, key)
        )
        tables["FeatureComponents"].append(("Desktop", component))
        tables["Registry"].append(
            (key, 1, r"Software\SCC\DesktopPreview", guid(folder), version, component)
        )
    tables["Registry"].extend(
        [
            (
                "OwnedFiles",
                1,
                r"Software\SCC\DesktopPreview",
                "Inventory",
                digest(paths[INDEX]),
                "CSccDir",
            ),
            ("OwnedProduct", 1, r"Software\SCC\DesktopPreview", "Product", product, "CSccDir"),
            ("OwnedVersion", 1, r"Software\SCC\DesktopPreview", "Version", version, "CSccDir"),
        ]
    )
    tables["Shortcut"] = [
        (
            "StartMenu",
            "ProgramMenuFolder",
            "SCCPREV|SCC Preview",
            "CSccDir",
            "[#Host]",
            None,
            NAME,
            None,
            None,
            None,
            1,
            "SccDir",
        )
    ]
    tables["Media"] = [(1, len(cabinet), None, "#Desktop.cab", None, None)]
    for table, rows in tables.items():
        m.add_data(db, table, rows)
    # Avoid an unreserved global temporary filename from msilib.CAB.commit.
    cab = target.with_suffix(".cab")
    m.FCICreate(str(cab), cabinet)
    m.add_stream(db, "Desktop.cab", str(cab))
    db.Commit()
    del db
    cab.unlink()


def index(path, paths):
    with path.open("x", encoding="ascii", newline="\n") as out:
        for name, file in sorted(paths.items()):
            out.write(f"{digest(file)} {name}\n")


def prepare_runtime(runtime, host, icon):
    if runtime.name != RUNTIME or digest(plain(runtime)) != RUNTIME_SHA:
        raise ValueError("Unexpected Microsoft WebView2 x64 offline installer")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = Join-Path $PSHOME 'Modules'
$s = Get-AuthenticodeSignature -LiteralPath $env:SCC_RUNTIME
if ($s.Status -ne 'Valid' -or !$s.TimeStamperCertificate -or
    $s.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Microsoft Corporation') {
    throw 'Expected a trusted Microsoft signature and timestamp'
}
Add-Type -AssemblyName System.Drawing
$icon = [System.Drawing.Icon]::ExtractAssociatedIcon($env:SCC_HOST)
$f = [System.IO.File]::Open($env:SCC_ICON,[System.IO.FileMode]::CreateNew)
try { $icon.Save($f) } finally { $f.Dispose(); $icon.Dispose() }
"""
    subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(os.environ, SCC_RUNTIME=str(runtime), SCC_HOST=str(host), SCC_ICON=str(icon)),
        check=True,
        timeout=120,
    )


def core_identity(manifest):
    publisher = ""
    if "updates" in manifest:
        updates = manifest["updates"]
        if not isinstance(updates, dict) or not isinstance(updates.get("publisher"), str):
            raise ValueError("Invalid core publisher")
        publisher = updates["publisher"]
        if not re.fullmatch("[0-9a-f]{64}", publisher):
            raise ValueError("Invalid core publisher")
    major = manifest["versions"]["postgres"].rsplit(" ", 1)[-1].split(".")[0]
    if not re.fullmatch("[1-9][0-9]{0,2}", major):
        raise ValueError("Invalid PostgreSQL version")
    return publisher, major


def bootstrap(stage, runtime, msi, inventory, product, version, identity):
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    output = stage / SETUP
    config = stage / "Config.cs"
    if digest(runtime) != RUNTIME_SHA:
        raise ValueError("WebView2 file changed")
    config.write_text(
        f'''[assembly: System.Reflection.AssemblyVersion("{version}.0")]
[assembly: System.Reflection.AssemblyProduct("{NAME}")]
[assembly: System.Reflection.AssemblyDescription("Unsigned test build for Windows x64")]
internal static class Config {{
    internal const string Version = "{version}";
    internal const string Product = "{product}";
    internal const string RuntimeHash = "{RUNTIME_SHA}";
    internal const string PackageHash = "{digest(msi)}";
    internal const string Inventory = "{digest(inventory)}";
    internal const string Publisher = "{identity[0]}";
    internal const string PostgresMajor = "{identity[1]}";
}}
''',
        encoding="ascii",
    )
    subprocess.run(
        [
            str(csc),
            "/nologo",
            "/target:winexe",
            "/platform:x64",
            "/optimize+",
            "/warnaserror+",
            "/codepage:65001",
            "/reference:System.Windows.Forms.dll",
            "/reference:System.Drawing.dll",
            "/reference:System.Web.Extensions.dll",
            "/reference:Microsoft.CSharp.dll",
            f"/win32manifest:{WINDOWS / 'app/app.manifest'}",
            f"/win32icon:{stage / 'SCC.ico'}",
            f"/resource:{runtime},WebView.exe",
            f"/resource:{msi},Desktop.msi",
            f"/out:{output}",
            str(config),
            str(WINDOWS / "installer/Setup.cs"),
        ],
        check=True,
        timeout=180,
    )
    subprocess.run([str(output), "--verify"], check=True, timeout=120)
    return output


def build(kit, app, runtime, output, sequence_number):
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12):
        raise SystemExit("Use Windows x64 CPython 3.12")
    if not 1 <= sequence_number <= 65535:
        raise ValueError("Use a new sequence number in 1..65535")
    if output.exists() or any(output.is_relative_to(path) for path in (kit, app)):
        raise ValueError("Use a fresh output directory outside the source trees")
    paths, manifest = sources(kit, app)
    identity = core_identity(manifest)
    version = f"0.1.{sequence_number}"
    with tempfile.TemporaryDirectory(prefix="scc-build-") as work:
        stage = Path(work)
        prepare_runtime(runtime, paths[APP[0]], stage / "SCC.ico")
        inventory = stage / INDEX
        index(inventory, paths)
        paths[INDEX] = inventory
        product = guid("preview:" + version + ":" + digest(inventory))
        msi = stage / "Desktop.msi"
        package(msi, paths, version, product)
        exe = bootstrap(stage, runtime, msi, inventory, product, version, identity)
        report = {
            "channel": "preview",
            "signed": False,
            "target": "windows-x64",
            "version": version,
            "product": product,
            "versions": manifest["versions"],
            "sdk": SDK,
            "sha256": {
                name: digest(path)
                for name, path in (
                    (SETUP, exe),
                    (INDEX, inventory),
                    (RUNTIME, runtime),
                    (msi.name, msi),
                    ("Core/manifest.json", paths["Core/manifest.json"]),
                    *((name, paths[name]) for name in APP),
                )
            },
        }
        output.mkdir()
        shutil.copyfile(exe, output / SETUP)
        checksum = report["sha256"][SETUP]
        if digest(output / SETUP) != checksum:
            raise OSError("Copy verification failed")
        (output / (SETUP + ".sha256")).write_text(f"{checksum}  {SETUP}\n", encoding="ascii")
        (output / "versions.json").write_text(json.dumps(report, indent=2) + "\n", encoding="ascii")
        print(f"Unsigned SCC {version} preview, {len(paths)} files. SHA-256 {checksum}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("kit", "app", "runtime", "output"):
        parser.add_argument("--" + argument, required=True, type=Path)
    parser.add_argument("--sequence", required=True, type=int)
    args = parser.parse_args()
    build(
        args.kit.absolute(),
        args.app.absolute(),
        args.runtime.absolute(),
        args.output.absolute(),
        args.sequence,
    )
