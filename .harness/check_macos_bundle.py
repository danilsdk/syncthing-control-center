"""Build, relocate and exercise the full Apple Silicon kit on a native runner."""

import argparse
import base64
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PG_URL = (
    "https://registry.npmjs.org/@embedded-postgres/darwin-arm64/-/darwin-arm64-17.11.0-beta.19.tgz"
)
PG_DIGEST = (
    "t7SxepOERtwqrkt0lfqLWjeDdYoOvjYRuVFVke7vYJ7XSxMq1sRLRekG6zvcN/zm46XouzXkmrd/E5/RPhlAvw=="
)
UV_DIGEST = "facb765f1064d5831935155ff350e181a691aeb57671edac3df03e4fc19c43ee"
KIT = "SCC-macOS-arm64.tar.gz"


def fetch(url, target, digest):
    with urllib.request.urlopen(url, timeout=60) as response, target.open("xb") as out:
        while chunk := response.read(1024 * 256):
            if out.tell() + len(chunk) > 150 * 1024**2:
                raise ValueError("Unexpected archive size")
            out.write(chunk)
            digest.update(chunk)
    return digest.digest()


def run(*args, env):
    subprocess.run(args, cwd=ROOT, env=env, check=True)


def runtimes(stage, env):
    # Use the ARM64 wheel only, without modifying the developer's environment.
    lock = stage / "tools.txt"
    lock.write_text(f"uv==0.14.0 --hash=sha256:{UV_DIGEST}\n", encoding="ascii")
    tools = stage / "tools"
    run(
        sys.executable,
        "-m",
        "pip",
        "install",
        "--target",
        tools,
        "--no-deps",
        "--only-binary=:all:",
        "--require-hashes",
        "-r",
        lock,
        env=env,
    )
    env["PATH"] = str(tools / "bin") + os.pathsep + env["PATH"]
    python = stage / "python"
    run(
        tools / "bin/uv",
        "python",
        "install",
        "--install-dir",
        python,
        "--no-bin",
        "3.12.16",
        env=env,
    )
    archive = stage / "postgres.tgz"
    if fetch(PG_URL, archive, hashlib.sha512()) != base64.b64decode(PG_DIGEST):
        raise ValueError("Unexpected PostgreSQL distribution")
    # No npm lifecycle scripts. This pinned build has no links to hydrate.
    with tarfile.open(archive, "r:gz") as tgz:
        tgz.extractall(stage / "pg", filter="data")
    pg = stage / "pg/package/native"
    if json.loads((pg / "pg-symlinks.json").read_bytes()) != []:
        raise ValueError("Unexpected PostgreSQL symlinks")
    return python / "cpython-3.12.16-macos-aarch64-none", pg


def check_launch_agent(package, home, env):
    # Exercise the packaged implementation without registering with launchd.
    home.mkdir()
    probe = """
import plistlib, sys
from pathlib import Path
root, home = map(Path, sys.argv[1:])
sys.path[:0] = [str(root), str(root / "library"), str(root / "tls")]
from local_stack import autostart, set_autostart

path, _ = autostart()
if path != home / "Library/LaunchAgents/local.scc.launcher.plist":
    raise RuntimeError("Unexpected LaunchAgent path")
set_autostart(True)
data = plistlib.loads(path.read_bytes())
args = data["ProgramArguments"]
assert data["RunAtLoad"] and data["Label"] == "local.scc.launcher"
assert Path(args[0]).samefile(sys.executable)
assert args[1:] == ["-I", "-B", "-S", str(root / "launcher.py"), "--background"]
set_autostart(False)
assert not path.exists()
"""
    run(
        package / "python/bin/python3.12",
        "-I",
        "-B",
        "-S",
        "-c",
        probe,
        package,
        home,
        env=env | {"HOME": str(home)},
    )
    print("LaunchAgent plist in temporary home OK", flush=True)


def verify(stage, output):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCC_", "PG", "PYTHONPATH"))}
    python, pg = runtimes(stage, env)
    source = stage / "build/SCC"
    run(
        sys.executable,
        "scripts/build_installer.py",
        "--python-root",
        python,
        "--postgres-root",
        pg,
        "--output",
        source,
        env=env,
    )
    release = json.loads((ROOT / "deploy/syncthing/release.json").read_bytes())
    asset = release["assets"]["macos-arm64"]
    archive = stage / "syncthing.zip"
    if fetch(asset["url"], archive, hashlib.sha256()).hex() != asset["sha256"]:
        raise ValueError("Unexpected Syncthing distribution")
    run(sys.executable, "deploy/installer/bundle.py", source, archive, env=env)

    # Exercise the actual archive after moving it away from its build location.
    kit = stage / KIT
    with tarfile.open(kit, "x:gz", compresslevel=4) as tgz:
        tgz.add(source, arcname="SCC")
    moved = stage / "Проверка SCC"
    with tarfile.open(kit, "r:gz") as tgz:
        tgz.extractall(moved, filter="data")
    package = moved / "SCC"
    script = package / "SCC.command"
    if not os.access(script, os.X_OK):
        raise RuntimeError("The launcher is not executable after unpacking")
    run("/bin/sh", "-n", script, env=env)
    check_launch_agent(package, stage / "home", env)
    for check, options in [
        ("integration/installer/check_package.py", ["--browser"]),
        ("integration/pairing/check_pairing.py", ["--browser"]),
        ("integration/registry/check_agent_package.py", []),
        ("integration/provisioning/check_preview.py", []),
        ("integration/provisioning/check_apply.py", []),
        ("integration/folder_consent/check_share.py", ["--browser"]),
        ("e2e/ui/setup/check_wizard.py", []),
        ("e2e/ui/pairing/check_devices.py", []),
        ("e2e/ui/sharing/check_panel.py", []),
        ("e2e/ui/agent-schedules/check_lan.py", []),
        ("integration/installer/check_local_alerts.py", []),
    ]:
        print(f"macOS bundle: {check}", flush=True)
        run(sys.executable, f"tests/{check}", package, *options, env=env)
    # Use the same binaries for the device API checks, with fresh profiles in each run.
    for check, options in [
        ("direct_files/check_inventory.py", []),
        ("executions/check_agent_schedule.py", ["--browser"]),
    ]:
        print(f"macOS bundle: {check}", flush=True)
        run(
            sys.executable,
            f"tests/integration/{check}",
            "--pg-bin",
            package / "postgres/bin",
            "--syncthing",
            package / "syncthing/syncthing",
            *options,
            env=env | {"PYTHONPATH": str(ROOT / "backend")},
        )
    if output:
        with output.open("xb") as dest, kit.open("rb") as src:
            shutil.copyfileobj(src, dest)
    with kit.open("rb") as src:
        print(f"Verified {KIT}, SHA-256 {hashlib.file_digest(src, 'sha256').hexdigest()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ci", action="store_true")
    mode.add_argument("--output", type=Path, help="New .tar.gz path for a verified local build")
    args = parser.parse_args()
    if args.ci and (os.getenv("GITHUB_ACTIONS") != "true" or sys.platform != "darwin"):
        print("macOS bundle not run here. Use --output on an Apple Silicon Mac.")
        return
    if sys.version_info[:2] != (3, 12) or (platform.system(), platform.machine()) != (
        "Darwin",
        "arm64",
    ):
        parser.error("Use native CPython 3.12 on an Apple Silicon Mac")
    if args.output and (args.output.exists() or not args.output.parent.is_dir()):
        parser.error("Choose a new archive path in an existing directory")
    print(f"macOS bundle: {platform.mac_ver()[0]} arm64", flush=True)
    with tempfile.TemporaryDirectory(prefix="scc-mac-") as directory:
        verify(Path(directory).resolve(), args.output)


if __name__ == "__main__":
    main()
