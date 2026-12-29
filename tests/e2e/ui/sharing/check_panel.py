"""Full packaged B23 flow with a disposable center and a fault-injected local device."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "integration/folder_consent"))
from check_share import Session, action, disconnected_device, local_route, run, state, wait_for  # noqa: E402


@contextmanager
def center_picker(kit, home):
    executable = kit / ("python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12")
    command = [executable, "-I", "-B", "-S", HERE / "second_choice.py", kit, home]
    with subprocess.Popen(command, cwd=home.parent) as proc:
        client = None
        try:

            def connect():
                current = Session(home / "session")
                current.call()
                return current

            client = wait_for(connect, proc)
            yield client, proc
        finally:
            try:
                if client:
                    client.change("stop")
                proc.wait(timeout=45 if client else 2)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
        assert proc.returncode == 0


def check(kit, work):
    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        folder = profile / "share-demo"
        folder.mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
        (folder / f"{profile.name}.txt").write_bytes(b"fixture")
    user = {"login": "admin", "password": secrets.token_urlsafe(27)}
    (home / "share-second").mkdir()
    with (
        center_picker(kit, home) as (center, main),
        disconnected_device(kit, remote) as (device, proc),
    ):
        subprocess.run(
            ["node", HERE / "panel.cjs", home / "session", remote / "session"],
            input=json.dumps(user).encode(),
            timeout=315,
            check=True,
        )
        center.call("/api/auth/login", body=user)
        assert state(device)["controls"][0]["active"]
        assert state(center)["controls"][0]["active"]
        (binding,) = json.loads((home / "center-control.json").read_bytes())["grants"].values()
        assert binding["copy"]
        for registration in json.loads(center.call("/api/agents"))["items"]:
            assert not any(p["allow_pause"] for p in registration["folders"])
            granted = [p["folder_id"] for p in registration["folders"] if p["allow_files"]]
            assert granted == [binding["folder"]]
            if registration["agent_id"] == binding["agent"]:
                assert len(registration["folders"]) == 2
        assert main.poll() is None and proc.poll() is None

    # Replacing a directory at its previous path must not silently renew local consent.
    original = remote / "share-demo"
    saved = remote / "original-choice"
    assert original.resolve().parent == remote.resolve() and saved.parent == remote
    original.rename(saved)
    original.mkdir()
    (original / "unapproved.txt").write_bytes(b"other directory")
    with run(kit, home) as (center, main), run(kit, remote) as (device, proc):
        wait_for(lambda: center.stage("ready"), main)
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        center.call("/api/auth/login", body=user)

        def blocked():
            peer = next(
                a
                for a in json.loads(center.call("/api/agents"))["items"]
                if a["agent_id"] == binding["agent"]
            )
            return peer["observation_fresh"] and any(
                f["folder_id"] == binding["folder"] and not f["can_verify_files"]
                for f in peer["observation"]["folders"]
            )

        wait_for(blocked, main)
        print("Replaced device root did not receive read access after restart", flush=True)
    original.rename(remote / "unapproved-root")
    saved.rename(original)
    # Only give the two isolated Syncthing processes a loopback route after shutdown.
    local_route(home, remote, binding["target"]["device_id"])
    local_route(remote, home, binding["source"]["device_id"])
    left = home / "share-demo/check.txt"
    right = remote / "share-demo/check.txt"
    left.write_bytes(b"first")
    path = "/api/direct-files/" + binding["copy"]
    with run(kit, home) as (center, main), run(kit, remote) as (device, proc):
        wait_for(lambda: center.stage("ready"), main)
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        center.call("/api/auth/login", body=user)

        def history():
            return [
                v
                for v in json.loads(center.call(path + "/history"))["items"]
                if v["filename"] == "check.txt"
            ]

        def confirmed(older=None):
            for v in history():
                if v["ended_at"] or v["id"] == older:
                    continue
                checks = [r["content_check"] for r in v["recipients"]]
                if len(checks) == 2 and all(c and c["current"] for c in checks):
                    return v
            return None

        def verify(older=None):
            try:
                return wait_for(lambda: confirmed(older), main)
            except RuntimeError:
                print(
                    "Scan statuses",
                    [
                        row["status"]
                        for row in json.loads(center.call(path + "/inventory"))["devices"]
                    ],
                    flush=True,
                )
                raise

        wait_for(lambda: right.read_bytes() == b"first", proc)
        first = verify()
        print(
            "Closed browser, restarted profiles and independent proofs on both devices OK",
            flush=True,
        )
        right.write_bytes(b"other")
        # No filesystem watcher is assumed when two writes occur in the same clock tick.
        stamp = right.stat().st_mtime + 3
        os.utime(right, (stamp, stamp))
        wait_for(lambda: left.read_bytes() == b"other", proc)
        next_version = verify(first["id"])
        assert next_version["previous_id"] == first["id"]
        assert len(history()) == 2
        print("Same-size replacement from other device and new proofs OK", flush=True)
        for payload in [
            center.call("share/status"),
            device.call("share/status"),
            center.call("/api/agents"),
            center.call(path + "/history"),
            (home / "postgres.log").read_bytes(),
        ]:
            for secret in [
                user["password"],
                json.loads((home / "center-control.json").read_bytes())["credential"],
                json.loads((remote / "lan-device.json").read_bytes())["credential"],
            ]:
                assert secret.encode() not in payload
        action(device, "stop-control", operation=binding["operation"])
        wait_for(lambda: not state(center)["controls"], main)
        assert not state(device)["controls"]
        for registration in json.loads(center.call("/api/agents"))["items"]:
            assert not any(p["allow_files"] for p in registration["folders"])
        left.write_bytes(b"after-revocation")
        wait_for(lambda: right.read_bytes() == b"after-revocation", proc)
        assert len(history()) == 2
        print(
            "Revocation preserved sync and did not publish new files. Secret checks OK", flush=True
        )


if __name__ == "__main__":
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(Path(sys.argv[1]).resolve(strict=True), work)
    finally:
        shutil.rmtree(work)
