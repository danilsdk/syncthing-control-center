"""Isolated Windows/macOS portable packages only. Never use a user's installation."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "recovery"))
from lab import browser, external, launch, run, seed, snapshot, temporary, wait_for  # noqa: E402


def unpack(package, dest):
    shutil.copytree(package, dest, ignore=shutil.ignore_patterns("__pycache__"))


def login_item(kit, home):
    import local_stack

    root = local_stack.ROOT
    old = getattr(local_stack, "ENTRY", None)
    try:
        local_stack.ROOT = local_stack.ENTRY = kit
        path, data = local_stack.autostart()
    finally:
        local_stack.ROOT, local_stack.ENTRY = root, old
    item = home / "lab-startup" / path.name
    item.parent.mkdir(exist_ok=True)
    item.write_bytes(data)
    return item


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def discard(kit, home, role, owner=None, *, interrupt=False):
    item = login_item(kit, home)
    client, proc = launch(kit, home)
    try:
        wait_for(lambda: client.stage("ready" if owner else "paired"), proc)
        if owner:
            client.call("removal/check", body={"role": role}, expected=401)
        client.call("removal/check", body={"role": role}, key="incorrect", expected=403)
        client.call(
            "removal/check", body={"role": role}, origin="https://invalid.example", expected=403
        )
        if role == "device":
            unknown = kit / "ui/private.txt"
            unknown.write_bytes(b"preserve")
            client.call("removal/check", body={"role": role}, expected=409)
            assert unknown.read_bytes() == b"preserve"
            unknown.unlink()
            original = item.read_bytes()
            item.write_bytes(b"foreign")
            client.call("removal/check", body={"role": role}, expected=409)
            assert item.read_bytes() == b"foreign"
            item.write_bytes(original)
            client.call(
                "removal/apply",
                body={"role": role, "confirm": True, "stamp": "expired"},
                expected=409,
            )
        if interrupt:
            import threading

            stopped = threading.Event()

            def kill_before_handoff():
                while not stopped.wait(0.01):
                    if (home / ".removal-runtime").exists():
                        proc.kill()
                        return

            interrupter = threading.Thread(target=kill_before_handoff, daemon=True)
            interrupter.start()
        try:
            browser(HERE / "uninstall.cjs", home, dict(owner=owner, role=role, interrupt=interrupt))
        finally:
            if interrupt:
                stopped.set()
                interrupter.join()
        proc.wait(timeout=45)
        if interrupt:
            assert proc.returncode != 0 and item.exists() and kit.exists()
            assert not (home / "removal-result.json").exists()
            return
        assert proc.returncode == 0
        assert not item.exists() and not kit.exists()
        assert not (home / "database/postmaster.pid").exists()
        assert not (home / "session").exists()
        assert not (home / "removal-pending.json").exists()
        receipt = json.loads((home / "removal-result.json").read_bytes())
        assert receipt["status"] == "removed" and receipt["role"] == role
    finally:
        if proc.poll() is None:
            client.change("stop")
            proc.wait(timeout=45)


def center(package, baseline, work):
    home, kit = work / "center", work / "SCC"
    unpack(package, kit)
    with external(package, home) as device_id:
        owner, rows = seed(baseline, home)
        with run(kit, home) as (client, proc):
            wait_for(lambda: client.stage("ready"), proc)
            assert snapshot(home) == rows
        retained = [home / name for name in ("database.key", "local-source.json", "role")]
        retained.extend((home / "center-backups").glob("*.zip"))
        assert len(retained) > 3
        before = {p: checksum(p) for p in retained}
        discard(kit, home, "center", owner, interrupt=True)
        assert before == {p: checksum(p) for p in retained}
        discard(kit, home, "center", owner)
        assert before == {p: checksum(p) for p in retained}
        unpack(package, kit)
        with run(kit, home) as (restored, proc):
            wait_for(lambda: restored.stage("ready"), proc)
            restored.call("/api/auth/login", body=owner)
            assert snapshot(home) == rows
            assert json.loads((home / "local-source.json").read_bytes())["device"] == device_id
            assert not (home / ".removal-runtime").exists()
        print(
            "Center: owner, UUIDs, backup, grants, worker, startup, external service and files OK",
            flush=True,
        )


def service(package, baseline, work):
    import secrets

    sys.path.insert(0, str(HERE.parents[1] / "pairing"))
    from check_pairing import post

    home, remote, kit = work / "control", work / "device", work / "SCC"
    unpack(package, kit)
    account = dict(login="owner", password=secrets.token_urlsafe(27))
    with external(package, remote) as device_id, run(package, home) as (center, proc):
        center.change("center")
        wait_for(lambda: center.stage("source"), proc)
        center.change("source/managed")
        wait_for(lambda: center.stage("owner"), proc)
        center.call("owner", body=account)
        csrf = json.loads(center.call("/api/auth/login", body=account))["csrf_token"]
        post(center, "invite", csrf)
        code = json.loads(center.call("lan/status"))["codes"][0]
        with run(baseline, remote) as (client, child):
            client.change("device")
            wait_for(lambda: client.stage("invitation"), child)
            client.call("lan/join", body={"code": code}, expected=204)
            wait_for(lambda: client.stage("source"), child)
            client.change("source/standard")
            wait_for(lambda: client.stage("verify"), child)
            proof = json.loads(client.call())["proof"]
            assert proof == json.loads(center.call("lan/status"))["proof"]
            client.call("lan/confirm", body={"proof": proof}, expected=204)
            wait_for(lambda: json.loads(client.call())["link"] == "waiting", child)
            post(center, "approve", csrf, {"proof": proof})
            wait_for(lambda: json.loads(client.call())["link"] == "online", child)
            agent = json.loads(center.call("/api/agents"))["items"][0]
        identity = (remote / "local-source.json").read_bytes()
        assert json.loads(identity)["device"] == device_id
        credential = json.loads((remote / "lan-device.json").read_bytes())["credential"]
        discard(kit, remote, "device")
        assert center.stage("ready")
        unpack(package, kit)
        with run(kit, remote) as (other, child):
            wait_for(lambda: json.loads(other.call())["link"] == "online", child)
            assert (remote / "local-source.json").read_bytes() == identity
            assert json.loads((remote / "lan-device.json").read_bytes())["credential"] == credential
            result = json.loads(center.call("/api/agents"))
            assert result["total"] == 1 and result["items"][0]["agent_id"] == agent["agent_id"]
            assert not (remote / ".removal-runtime").exists()
        print(
            "Service: identity, resumed existing registration, separate center, demo files OK",
            flush=True,
        )


def updated(package, old, archive, work):
    """Use a signed test package and a matching portable launcher."""
    sys.path.insert(0, str(HERE.parent / "update"))
    from check_update import stop, wait_session
    from lab import Session

    home, kit = work / "center", work / "SCC"
    unpack(old, kit)
    with external(old, home) as device_id:
        owner, rows = seed(kit, home)
        client, proc = launch(kit, home)
        try:
            wait_for(lambda: client.stage("ready"), proc)
            assert snapshot(home) == rows
            item = login_item(kit, home)
            browser(
                HERE.parent / "update/apply.cjs",
                home,
                dict(owner=owner, action="success", file=str(archive)),
            )
            client = wait_session(home, "updated", client.key)
            assert snapshot(home) == rows and item.is_file()
            proc.wait(45)
            active = json.loads((home / "update.json").read_bytes())["active"]
            release = home / ("release-" + active)
            assert release.is_dir()
            assert active == checksum(package / "manifest.json").hex()
            browser(HERE / "uninstall.cjs", home, dict(owner=owner, role="center", interrupt=False))
            assert not item.exists() and not release.exists() and not kit.exists()
            assert (
                not (home / "database/postmaster.pid").exists() and not (home / "session").exists()
            )
        finally:
            if (home / "session").exists():
                stop(Session(home / "session"), home)
        unpack(package, kit)
        with run(kit, home) as (restored, again):
            wait_for(lambda: restored.stage("ready"), again)
            restored.call("/api/auth/login", body=owner)
            assert snapshot(home) == rows
            assert json.loads((home / "local-source.json").read_bytes())["device"] == device_id
            assert not (home / ".removal-runtime").exists()
        print(
            "Signed update, two program trees removed, same profile after reinstall OK", flush=True
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--updated-from", type=Path, nargs=2, metavar=("OLD", "ARCHIVE"))
    args = parser.parse_args()
    start = time.monotonic()
    for scenario in (center, service):
        with temporary() as workspace:
            scenario(args.package.resolve(), args.baseline.resolve(), workspace)
    if args.updated_from:
        with temporary() as workspace:
            updated(args.package.resolve(), *(p.resolve() for p in args.updated_from), workspace)
    print(round(time.monotonic() - start, 2), "s", flush=True)
