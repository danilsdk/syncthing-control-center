"""Real desktop restart and rollback using a private disposable test publisher."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

from check_runtime import Native, descriptor, launch, prepare, run, wait_for


def build(kit, signing, target, fail):
    manifest = json.loads((kit / "manifest.json").read_bytes())
    assert signing.public_key().public_bytes_raw().hex() == manifest["updates"]["publisher"]
    manifest["updates"]["sequence"] += 1
    with ZipFile(target, "x", compression=8, compresslevel=2) as archive:
        for name, digest in manifest["files"].items():
            file = kit / name
            assert file.resolve(strict=True).is_relative_to(kit)
            with file.open("rb") as f:
                assert hashlib.file_digest(f, "sha256").hexdigest() == digest
            if name != "launcher.py":
                archive.write(file, name)
                continue
            data = file.read_bytes()
            # Record actual arguments inside the signed lab trial, without recording paths.
            trap = b"""
    if args.trial:
        def blocked(*params, **kwargs):
            (home / "browser-attempt").touch()
            raise RuntimeError("Unexpected browser")
        webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = blocked
        assert args.desktop and args.background
        (home / "trial-started").touch()
"""
            anchor = b"    local_stack.ENTRY = args.entry.resolve(strict=True)"
            assert data.count(anchor) == 1
            data = data.replace(anchor, trap + anchor)
            if fail:
                anchor = b"self.db = migrate(settings)"
                assert data.count(anchor) == 1
                data = data.replace(anchor, anchor + b"\n        raise RuntimeError('lab')")
            archive.writestr(name, data)
            manifest["files"][name] = hashlib.sha256(data).hexdigest()
        raw = json.dumps(manifest).encode()
        archive.writestr("manifest.json", raw)
        archive.writestr("publisher.sig", signing.sign(raw))


def check_default_entry(kit, home, client, owner):
    wait_for(lambda: client.state()["stage"] == "ready")
    client.login(owner)
    assert client.state()["startup"] is False
    startup = (
        home.parent / "Microsoft/Windows/Start Menu/Programs/Startup/Syncthing Control Center.cmd"
    )
    client.change("enable")
    assert "--background --desktop" in startup.read_text("utf8")
    assert client.state()["startup"] is True
    client.change("disable")
    assert not startup.exists() and client.state()["startup"] is False
    # A stale portable handoff must never be read by a second desktop launch.
    pid = home / "database/postmaster.pid"
    before = pid.read_bytes().splitlines()[0]
    stale = home / "session"
    try:
        with stale.open("xb") as file:
            file.write(b"invalid")
        assert launch(kit, home, windows_default=True).wait(60) == 0
    finally:
        stale.unlink(missing_ok=True)
    assert descriptor(home) == client.record and pid.read_bytes().splitlines()[0] == before
    print(
        "Default profile, startup registration and repeated desktop launch OK",
        flush=True,
    )


def exercise(kit, work, signing, windows_default=False):
    home = work / ("SCC Local" if windows_default else "центр")
    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    if windows_default:
        # Create the real managed Syncthing profile with loopback-only listeners
        # before exercising the launcher's ordinary profile selection.
        with run(kit, home) as first:
            prepare(first, owner)
    process = launch(kit, home, True, windows_default=windows_default)
    client = None
    try:
        client = wait_for(lambda: Native(descriptor(home)).connect())
        if windows_default:
            check_default_entry(kit, home, client, owner)
        else:
            prepare(client, owner)
        for expected in ("rolled_back", "updated"):
            package = work / (expected + ".scc")
            build(kit, signing, package, expected == "rolled_back")
            current = client.record
            data = package.read_bytes()
            report = json.loads(client.call("/setup/update/check", data))
            client.call(
                "/setup/update/apply",
                data,
                extra={"X-SCC-Build": report["build"]},
                expected=202,
            )
            del data

            def done(current=current, expected=expected):
                if not (home / "trial-started").exists():
                    return None
                journal = json.loads((home / "update.json").read_bytes())
                if journal.get("result") != expected:
                    return None
                record = descriptor(home)
                if record["generation"] != current["generation"]:
                    return record
                return None

            record = wait_for(done, 200)
            assert record["profile"] == current["profile"]
            assert not (home / "browser-attempt").exists()
            client = wait_for(lambda record=record: Native(record).connect())
            wait_for(
                lambda client=client, expected=expected: client.state()["operation"] == expected
            )
            assert client.state()["stage"] == "ready"
            client.login(owner)
            assert client.state()["startup"] is (False if windows_default else None)
            status = json.loads(client.call("/setup/maintenance"))
            assert status["database_ready"] and status["worker_alive"] and status["alerts_alive"]
            (home / "trial-started").unlink()
            print(
                expected,
                "verified in new generation, same account, API and worker",
                flush=True,
            )
    finally:
        if client:
            client.change("stop")
            wait_for(lambda: not (home / "desktop.json").exists(), 120)
        if process.poll() is None:
            process.wait(120)
    assert process.returncode == 0 and not (work / "browser-attempt").exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--lab-key", type=Path, required=True, help="Disposable lab key only")
    parser.add_argument(
        "--windows-default",
        action="store_true",
        help="Redirect child profile paths on Windows",
    )
    args = parser.parse_args()
    if args.windows_default and os.name != "nt":
        parser.error("--windows-default requires Windows")
    kit = args.kit.resolve(strict=True)
    sys.path.insert(0, str(kit / "tls"))
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    signing = Ed25519PrivateKey.from_private_bytes(args.lab_key.read_bytes())
    work = Path(tempfile.gettempdir()).resolve() / ("scc-desktop-update-" + secrets.token_hex(12))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        exercise(kit, work, signing, args.windows_default)
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)


if __name__ == "__main__":
    main()
