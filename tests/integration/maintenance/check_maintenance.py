"""Exercise the local wizard against two unpacked kits and disposable stopped clusters."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import Request
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
from check_package import run, wait_for  # noqa: E402


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect_copy(home, kind):
    folder = home / "center-backups"
    item = json.loads((folder / "state.json").read_bytes())["copies"][kind]
    archive = folder / (item["sha256"] + ".zip")
    assert sha(archive) == item["sha256"]
    with ZipFile(archive) as source:
        record = json.loads(source.read("checkpoint.json"))
        assert record["kind"] == kind
        assert {"database.key", "role", "center-without-source"} <= record["files"].keys()
        assert "database/postmaster.pid" not in source.namelist()
        for name in source.namelist():
            assert name.startswith("database/") or name in {
                "database.key",
                "role",
                "center-without-source",
                "checkpoint.json",
                "desktop-alerts.json",
                "lan-port",
                "lan-identity.pem",
                "center-control.json",
                "pause-permissions.json",
                "lan-enabled",
            }
    return archive


def restore_fixture(archive, target):
    # Test-only reader of our own fresh archive. Never accept an external archive.
    target.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    with ZipFile(archive) as source:
        checksums = json.loads(source.read("checkpoint.json"))["files"]
        for name in source.namelist():
            if name == "checkpoint.json":
                continue
            path = target / name
            assert path.resolve().is_relative_to(target)
            if name.endswith("/"):
                path.mkdir(mode=0o777 if os.name == "nt" else 0o700)
            else:
                with source.open(name) as src, path.open("xb") as dest:
                    shutil.copyfileobj(src, dest)
                assert sha(path) == checksums[name]


def audit(client):
    return [
        json.loads(client.call("/api/access/" + name))["items"] for name in ("operators", "audit")
    ]


def check(old, new, work):
    home, restored = work / "original", work / "restored"
    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    observer = {"login": "observer", "password": secrets.token_urlsafe(27)}
    with run(old, home) as (client, proc):
        client.change("center")
        wait_for(lambda: client.stage("source"), proc)
        client.change("source/skip")
        wait_for(lambda: client.stage("owner"), proc)
        client.call("owner", body=owner)
        first = json.loads(client.call("/api/auth/login", body=owner))
        request = Request(
            client.origin + "/api/access/operators",
            json.dumps(observer).encode(),
            {
                "Origin": client.origin,
                "X-CSRF-Token": first["csrf_token"],
                "Content-Type": "application/json",
            },
        )
        with client.http.open(request, timeout=12) as result:
            assert result.status == 201
        entries, history = audit(client)
        assert len(entries) == 1 and history
    for name in ("share-demo", "local-sync", "Syncthing"):
        (home / name).mkdir()
        (home / name / "private.txt").write_bytes(b"fixture")
    (home / "unrelated.txt").write_bytes(b"unrelated")
    marker = home / "database/PG_VERSION"
    before = marker.read_bytes()
    marker.write_bytes(b"16\n")
    with run(new, home) as (client, proc):
        wait_for(lambda: json.loads(client.call())["stage"] == "failed", proc)
        assert json.loads(client.call())["failure"] == "checkpoint"
        assert not (home / "database/postmaster.pid").exists()
        assert not list((home / "center-backups").glob("*.zip"))
        marker.write_bytes(before)
        client.change("retry")
        wait_for(lambda: client.stage("ready"), proc)
        client.call("maintenance", key="wrong", expected=403)
        client.call("maintenance", expected=401)
        assert json.loads(client.call("/api/auth/login", body=owner))["user"] == first["user"]
        client.call("maintenance/backup", body={}, expected=403)
        client.call("maintenance/backup", body={}, origin="http://example.invalid", expected=403)
        current = json.loads(client.call("maintenance"))
        assert current["build"] == sha(new / "manifest.json")
        assert not current["queued"] and set(current["copies"]) == {"update"}
        assert current["worker_alive"] and current["database_ready"] and current["alerts_alive"]
        assert str(home) not in json.dumps(current)
        assert audit(client)[0][0]["id"] == entries[0]["id"]
        checkpoint = inspect_copy(home, "update")
        subprocess.run(
            ["node", Path(__file__).with_name("wizard.cjs"), home / "session"],
            input=json.dumps(owner).encode(),
            timeout=80,
            check=True,
        )
        assert json.loads(client.call("maintenance"))["queued"]
        assert list(checkpoint.parent.glob("*.zip")) == [checkpoint]
        client.call("/health/ready")
    with run(new, home) as (client, proc):
        wait_for(lambda: client.stage("ready"), proc)
        client.call("/api/auth/login", body=owner)
        after = json.loads(client.call("maintenance"))
        assert not after["queued"] and set(after["copies"]) == {"update", "manual"}
        assert inspect_copy(home, "update") == checkpoint
        manual = inspect_copy(home, "manual")
        assert checkpoint != manual
        client.call("/health/ready")
    assert (home / "share-demo/private.txt").read_bytes() == b"fixture"
    assert not (home / "database/postmaster.pid").exists()
    restore_fixture(checkpoint, restored)
    with run(old, restored) as (client, proc):
        wait_for(lambda: client.stage("ready"), proc)
        assert json.loads(client.call("/api/auth/login", body=owner))["user"] == first["user"]
        assert audit(client) == [entries, history]
        client.call("/health/ready")
        assert not (home / "database/postmaster.pid").exists()
        assert not (restored / "local-sync").exists()
    assert inspect_copy(home, "update") == checkpoint
    print("Verified stopped backup, manual queue, PG recovery, UUIDs and original audit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    root = Path(tempfile.gettempdir()).resolve()
    work = root / ("scc-maintenance-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.previous.resolve(strict=True), args.package.resolve(strict=True), work)
    finally:
        if not any(
            (profile / name).exists()
            for profile in work.iterdir()
            for name in ("session", "database/postmaster.pid")
        ):
            shutil.rmtree(work)
