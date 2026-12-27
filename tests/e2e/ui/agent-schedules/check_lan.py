"""Run A33 on disposable loopback profiles with the bundled scheduler and Syncthing."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import sleep
from urllib.request import Request
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "integration/folder_consent"))
from check_share import Session, action, agent, local_route, run, state, wait_for  # noqa: E402


@contextmanager
def fixture(kit, home):
    executable = kit / ("python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12")
    command = [executable, "-I", "-B", "-S", HERE / "fixture.py", kit, home]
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
        fixture(kit, home) as (center, main),
        run(kit, remote) as (device, proc),
    ):
        subprocess.run(
            ["node", HERE / "lan.cjs", home / "session", remote / "session"],
            input=json.dumps(user).encode(),
            timeout=315,
            check=True,
        )
        center.call("/api/auth/login", body=user)
        (grant,) = json.loads((home / "pause-permissions.json").read_bytes()).values()
        folder = grant["copy"]

        def check_rights(enabled):
            peer = agent(center)
            assert len(peer["folders"]) == 2
            assert not any(p["allow_files"] for p in peer["folders"])
            return all(
                p["allow_pause"] == (enabled and p["folder_id"] == grant["folder"])
                for p in peer["folders"]
            )

        assert check_rights(True)
    members = {d.get("id") for d in ET.parse(home / "local-sync/config.xml").findall("device")}
    members.remove(grant["device"])
    (source,) = members
    local_route(home, remote, grant["device"])
    local_route(remote, home, source)
    left, right = home / "share-demo/test.txt", remote / "share-demo/test.txt"
    left.write_bytes(b"first")

    def ready():
        wait_for(lambda: center.stage("ready"), main)
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        return json.loads(center.call("/api/auth/login", body=user))["csrf_token"]

    def write(method, path, body):
        req = Request(
            center.origin + "/api/" + path,
            json.dumps(body).encode(),
            {"Content-Type": "application/json", "Origin": center.origin, "X-CSRF-Token": csrf},
            method=method,
        )
        with center.http.open(req, timeout=10) as response:
            return json.load(response)

    def observed(paused, permitted=True):
        peer = agent(center)
        if not peer["observation_fresh"]:
            return False
        rows = peer["observation"]["folders"]
        if len(rows) != 2:
            return False
        assert sum(row["folder_id"] == grant["folder"] for row in rows) == 1
        for row in rows:
            if row["folder_id"] != grant["folder"]:
                assert not row["paused"] and not row["can_pause"]
            elif row["paused"] != paused or row["can_pause"] != permitted:
                return False
        return True

    def attempts():
        return json.loads(center.call("/api/executions"))["items"]

    def confirm(count, paused):
        def proof():
            rows = attempts()
            if len(rows) < count or rows[0]["status"] != "applied":
                sleep(0.35)
                return False
            assert len(rows) == count and rows[0]["folder_id"] == folder
            assert rows[0]["observed_paused"] == paused and rows[0]["verified_at"]
            assert rows[0]["source_session_id"] and rows[0]["restart_required"] is False
            return observed(paused)

        try:
            wait_for(proof, main)
        except RuntimeError:
            print(
                "Attempt states", [(r["status"], r["error_code"]) for r in attempts()], flush=True
            )
            raise

    with run(kit, home) as (center, main), fixture(kit, remote) as (device, proc):
        csrf = ready()
        wait_for(lambda: observed(False), main)
        wait_for(lambda: right.read_bytes() == b"first", proc)
        assert check_rights(True)
        print("Restart, isolated grants and initial sync OK", flush=True)
        now = datetime.now(UTC)
        rule = write(
            "POST",
            "rules",
            dict(
                folder_id=folder,
                timezone="UTC",
                enabled=True,
                days_of_week=list(range(1, 8)),
                start_time=(now + timedelta(minutes=20)).strftime("%H:%M"),
                end_time=(now + timedelta(minutes=40)).strftime("%H:%M"),
            ),
        )
        confirm(1, True)
        print("Scheduler paused just the requested copy after closing browsers", flush=True)
        expiry = datetime.now(UTC) + timedelta(seconds=105)
        result = subprocess.run(
            ["node", HERE / "panel.cjs"],
            input=json.dumps(
                dict(
                    origin=center.origin,
                    folder=folder,
                    password=user["password"],
                    expiry=expiry.isoformat(),
                )
            ).encode(),
            stdout=subprocess.PIPE,
            timeout=45,
            check=True,
        )
        confirm(2, False)
        assert attempts()[0]["id"] == json.loads(result.stdout)["id"]
        # The panel takes full minutes. Start the confirmation timeout at expiry.
        deadline = expiry.replace(second=0, microsecond=0)
        while (remaining := (deadline - datetime.now(UTC)).total_seconds()) > 0:
            sleep(min(5, remaining))
        confirm(3, True)
        print("Manual resume in panel, automatic return to current window OK", flush=True)
        # A manual override advances the rule version. Use the current revision.
        rule = json.loads(center.call("/api/rules/" + rule["id"]))
        (remote / "interrupt").touch()
        write(
            "PATCH",
            "rules/" + rule["id"],
            dict(
                expected_version=rule["version"],
                start_time=(now - timedelta(minutes=20)).strftime("%H:%M"),
            ),
        )
        wait_for(lambda: (remote / "lost").exists(), proc)
        assert len(attempts()) == 4 and attempts()[0]["status"] != "applied"
    with run(kit, home) as (center, main), run(kit, remote) as (device, proc):
        csrf = ready()
        wait_for(lambda: observed(False), main)

        def lost():
            sleep(0.4)
            rows = attempts()
            assert len(rows) == 4 and rows[0]["status"] != "applied"
            return rows[0]["status"] == "unknown"

        wait_for(lost, main)
        (choice,) = state(device)["pauses"]
        action(device, "pause-deny", operation=choice["operation"])
        wait_for(lambda: check_rights(False) and observed(False, False), main)
        left.write_bytes(b"after revoke")
        wait_for(lambda: right.read_bytes() == b"after revoke", proc)
        assert len(attempts()) == 4 and not state(device)["pauses"]
        print("Lost receipt, unknown after restart, no replay, revocation and sync OK", flush=True)


if __name__ == "__main__":
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(Path(sys.argv[1]).resolve(strict=True), work)
    finally:
        shutil.rmtree(work)
