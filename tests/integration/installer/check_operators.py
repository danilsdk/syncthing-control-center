"""Observer access in the unpacked centre with two isolated Syncthing profiles."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import Request

UI = Path(__file__).resolve().parents[2] / "e2e/ui"
HERE = UI / "sharing"
sys.path.insert(0, str(HERE))
from check_panel import (  # noqa: E402
    Session,
    center_picker,
    disconnected_device,
    local_route,
    run,
    state,
    wait_for,
)


def check(kit, work, previous=None):
    start = previous or kit
    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        folder = profile / "share-demo"
        folder.mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
        (folder / f"{profile.name}.txt").write_bytes(b"fixture")
    user = {"login": "admin", "password": secrets.token_urlsafe(27)}
    (home / "share-second").mkdir()
    with (
        center_picker(start, home) as (center, main),
        disconnected_device(start, remote) as (device, proc),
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

    local_route(home, remote, binding["target"]["device_id"])
    local_route(remote, home, binding["source"]["device_id"])
    base = "/api/direct-files/" + binding["copy"]

    def page():
        return json.loads(center.call(base + "/history"))

    def active(name):
        return next(
            (v for v in page()["items"] if v["filename"] == name and v["ended_at"] is None), None
        )

    def two(name):
        current = active(name)
        if (
            current
            and len(current["recipients"]) == 2
            and all(
                r["content_check"] and r["content_check"]["current"] for r in current["recipients"]
            )
        ):
            return current
        return None

    def ready():
        wait_for(lambda: center.stage("ready"), main)
        return json.loads(center.call("/api/auth/login", body=user))["csrf_token"]

    def put(path, rule, csrf):
        req = Request(
            center.origin + path,
            json.dumps(rule).encode(),
            {"Content-Type": "application/json", "Origin": center.origin, "X-CSRF-Token": csrf},
            method="PUT",
        )
        with center.http.open(req, timeout=10) as response:
            return json.load(response)

    with run(start, home) as (center, main), run(start, remote) as (device, proc):
        csrf = ready()
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        (home / "share-demo/warmup.txt").write_bytes(b"warmup")
        wait_for(lambda: two("warmup.txt"), main)
        old_rule = json.loads(center.call(base + "/control"))
        rule = put(
            base + "/control",
            old_rule | dict(required_device_ids=[binding["target"]["device_id"]], minutes=1),
            csrf,
        )
        assert rule["minutes"] == 1

        legacy = {"login": "prepared", "password": secrets.token_urlsafe(27)}
        create = Request(
            center.origin + "/api/access/operators",
            json.dumps(legacy).encode(),
            {"Content-Type": "application/json", "Origin": center.origin, "X-CSRF-Token": csrf},
        )
        with center.http.open(create, timeout=12) as response:
            prepared = json.load(response)
        rights = dict(view_status=False, read_files=True, upload_files=False, manage_folder=False)
        grant_path = f"/api/access/operators/{prepared['id']}/folders/{binding['copy']}"
        assert put(grant_path, rights, csrf) == rights
        assert prepared["is_active"] == bool(previous)

    if not previous:
        # macOS CI has a single archive. Reproduce the A17 default on the stopped test profile.
        python = kit / ("python/python.exe" if os.name == "nt" else "python/bin/python3.12")
        subprocess.run(
            [python, "-I", "-B", "-S", UI / "local-observers/legacy.py", kit, home],
            timeout=110,
            check=True,
        )
    print("A35 prior account ready", "previous kit" if previous else "fixture", flush=True)
    viewer = {"login": "reader", "password": secrets.token_urlsafe(27)}

    def browser(phase):
        data = dict(
            phase=phase,
            origin=center.origin,
            user=user,
            viewer=viewer,
            folder=binding["copy"],
            other=other,
            prepared=prepared["id"],
        )
        subprocess.run(
            ["node", UI / "local-observers/panel.cjs"],
            input=json.dumps(data).encode(),
            timeout=150,
            check=True,
        )

    def verify_off():
        for credentials in (viewer, legacy):
            Session(home / "session").call("/api/auth/login", body=credentials, expected=401)
        assert json.loads(center.call(grant_path)) == rights

    def audit():
        return json.loads(center.call("/api/access/audit?limit=100"))["items"]

    with run(kit, home) as (center, main):
        ready()
        Session(home / "session").call("/api/auth/login", body=legacy, expected=401)
        assert json.loads(center.call(grant_path)) == rights

        def copies():
            rows = []
            for node in json.loads(center.call("/api/nodes"))["items"]:
                rows.extend(
                    item
                    for item in json.loads(center.call(f"/api/nodes/{node['id']}/folders"))["items"]
                    if item["syncthing_folder_id"] == binding["folder"]
                )
            return rows if len(rows) == 2 else None

        first, second = wait_for(copies, main)
        assert first["node_id"] != second["node_id"] and first["label"] == second["label"]
        ids = {first["id"], second["id"]}
        ids.remove(binding["copy"])
        (other,) = ids
        browser("grant")
        rows = audit()
        assert (
            sum(a["action"] == "operator_create" and a["result"] == "succeeded" for a in rows) == 2
        )
        assert sum(a["action"] == "local_login_enabled" for a in rows) == 1
        assert sum(a["action"] == "folder_grant" and a["result"] == "succeeded" for a in rows) == 2
        (home / "share-demo/after.txt").write_bytes(b"late to the receiving device")

        def missed():
            time.sleep(0.5)
            item = active("after.txt")
            return item and item["original_result"]["status"] == "missed"

        wait_for(missed, main)
        reader = Session(home / "session")
        reader.call("/api/auth/login", body=viewer)

        def delayed():
            time.sleep(0.5)
            data = json.loads(reader.call(f"/api/notifications/{binding['copy']}/alerts"))
            if not data["journal"]:
                return None
            assert len(data["journal"]) == 1 and data["journal"][0]["kind"] == "delivery_delayed"
            assert any(row["reason"] == "offline" for row in data["items"])
            assert "after.txt" not in json.dumps(data)
            return data["journal"]

        journal = wait_for(delayed, main)
        assert active("after.txt")["original_result"]["status"] == "missed"
        print("A35 private journal, offline device and deadline without VPS OK", flush=True)
    with run(kit, home) as (center, main):
        ready()
        reader = Session(home / "session")
        reader.call("/api/auth/login", body=viewer)
        assert delayed() == journal
        reader.call("lan/status", expected=403)
        reader.call("stop", body={}, expected=403)
        browser("revoke")
        reader.call("/api/auth/me", expected=401)
        rows = audit()
        assert any(
            row["action"] == "operator_state" and row["result"] == "succeeded" for row in rows
        )
        assert all(u["password"] not in json.dumps(rows) for u in (user, legacy, viewer))
    with run(kit, home) as (center, main):
        ready()
        verify_off()
        print("A35 disabled logins and independent rights survived restart", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    root = Path(tempfile.gettempdir()).resolve()
    work = root / ("scc-consent-observers-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(
            args.kit.resolve(strict=True),
            work,
            args.previous.resolve(strict=True) if args.previous else None,
        )
    finally:
        if work.resolve().parent == root and work.name.startswith("scc-consent-observers-"):
            shutil.rmtree(work)
