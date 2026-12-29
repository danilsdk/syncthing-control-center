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

from check_runtime import Native, descriptor, launch, prepare, wait_for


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


def exercise(kit, work, signing):
    home = work / "центр"
    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    process = launch(kit, home, True)
    client = None
    try:
        client = wait_for(lambda: Native(descriptor(home)).connect())
        prepare(client, owner)
        for expected in ("rolled_back", "updated"):
            package = work / (expected + ".scc")
            build(kit, signing, package, expected == "rolled_back")
            current = client.record
            data = package.read_bytes()
            report = json.loads(client.call("/setup/update/check", data))
            client.call(
                "/setup/update/apply", data, extra={"X-SCC-Build": report["build"]}, expected=202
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
            status = json.loads(client.call("/setup/maintenance"))
            assert status["database_ready"] and status["worker_alive"] and status["alerts_alive"]
            (home / "trial-started").unlink()
            print(expected, "verified in new generation, same account, API and worker", flush=True)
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
    args = parser.parse_args()
    kit = args.kit.resolve(strict=True)
    sys.path.insert(0, str(kit / "tls"))
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    signing = Ed25519PrivateKey.from_private_bytes(args.lab_key.read_bytes())
    work = Path(tempfile.gettempdir()).resolve() / ("scc-desktop-update-" + secrets.token_hex(12))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        exercise(kit, work, signing)
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)


if __name__ == "__main__":
    main()
