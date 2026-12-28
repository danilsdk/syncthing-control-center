"""Exercise both local panels against real loopback-only services and disposable profiles."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / name) for name in ("registry", "provisioning")]
from check_agent_package import join, post, run, wait_for  # noqa: E402
from check_apply import local_route  # noqa: E402
from check_package import Session  # noqa: E402


def action(client, name, csrf="", expected=200, **fields):
    req = Request(
        client.origin + "/setup/share/" + name,
        json.dumps(fields).encode(),
        {
            "Content-Type": "application/json",
            "Origin": client.origin,
            "X-SCC-Setup": client.key,
            "X-CSRF-Token": csrf,
        },
    )
    try:
        result = client.http.open(req, timeout=60)
    except HTTPError as exc:
        result = exc
    with result:
        assert result.code == expected, (name, result.code)
        return json.load(result)


def state(client):
    return json.loads(client.call("share/status"))


def agent(center):
    (row,) = json.loads(center.call("/api/agents"))["items"]
    return row


@contextmanager
def disconnected_device(package, home):
    python = package / ("python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12")
    command = [python, "-I", "-B", "-S", HERE / "disconnect.py", package, home]
    with subprocess.Popen(command, cwd=home.parent) as proc:

        def connect():
            client = Session(home / "session")
            client.call()
            return client

        client = None
        try:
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


def check(package, work, browser):
    python = package / ("python/python.exe" if os.name == "nt" else "python/bin/python3.12")
    subprocess.run(
        [python, "-I", "-B", "-S", HERE / "fresh_registry.py", package, work / "registry"],
        check=True,
        timeout=100,
        cwd=work,
    )
    if os.name == "nt":
        subprocess.run(
            [package / "python/python.exe", "-I", "-B", "-S", HERE / "windows_picker.py", package],
            check=True,
            timeout=30,
        )
    home, remote = work / "center", work / "device"
    user = {"login": "owner", "password": secrets.token_urlsafe(27)}
    left, right = home / "share-demo", remote / "share-demo"
    for folder in (left, right):
        folder.mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
    (left / "public.txt").write_bytes(b"forward")
    (right / "second.txt").write_bytes(b"reverse")
    (left / ".stignore").write_bytes(b"excluded.txt\n")
    (left / "excluded.txt").write_bytes(b"local only")

    with (
        run(package, home) as (center, main),
        disconnected_device(package, remote) as (device, proc),
    ):
        center.change("center")
        wait_for(lambda: center.stage("source"), main)
        center.change("source/managed")
        wait_for(lambda: center.stage("owner"), main)
        center.call("owner", body=user)
        center.call("share/status", expected=401)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        join(center, device, proc, csrf)
        row = agent(center)
        key = row["agent_id"]
        action(center, "start", agent=key, expected=403)
        action(center, "start", csrf, agent=key, path="forbidden", expected=409)
        print("Paired, session and CSRF checks OK", flush=True)

        idle = state(center)
        assert idle["phase"] == "idle" and idle["source_node_id"] != row["node_id"]

        def start(**fields):
            data = action(center, "start", csrf, agent=key, **fields)
            assert data["source_node_id"] == idle["source_node_id"]
            assert data["target_node_id"] == row["node_id"] and data["agent_id"] == key
            assert data["phase"] == "waiting"
            wait_for(lambda: state(device)["phase"] == "offered", proc)
            assert state(device)["operation"] == data["operation"]
            return data["operation"]

        def approve(op):
            action(device, "choose", operation=op, path="forbidden", expected=409)
            choice = action(device, "choose", operation=op)
            assert choice["phase"] == "selected" and choice["target"] in ("nonempty", "configured")
            assert state(center)["phase"] == "waiting"
            action(device, "allow", operation=op, choice=choice["choice"])
            wait_for(lambda: state(center)["phase"] == "review", main)
            return state(center)["confirmation"]

        occupied = remote / "SCC Sync"
        occupied.mkdir()
        op = start()
        suggestion = Path(state(device)["suggestion"])
        assert suggestion == remote / "SCC Sync (2)" and not suggestion.exists()
        assert "suggestion" not in state(center)
        action(device, "create", operation=op, path="forbidden", expected=409)
        assert not suggestion.exists()
        fresh = action(device, "create", operation=op)
        assert Path(fresh["path"]) == suggestion and fresh["target"] == "empty"
        assert suggestion.is_dir() and occupied.is_dir()
        action(device, "decline", operation=op)
        wait_for(lambda: state(center)["phase"] == "declined", main)
        action(center, "cancel", csrf, operation=op)
        assert not agent(center)["folders"]
        print("Local decline, no access OK", flush=True)
        op = start()
        token = approve(op)
        assert state(center)["outcomes"] == []
        right.rename(remote / "previous")
        right.mkdir()
        (right / "second.txt").write_bytes(b"replacement")
        outcome = action(center, "apply", csrf, operation=op, confirmation=token)
        assert outcome["phase"] == "changed", outcome["phase"]
        action(center, "cancel", csrf, operation=op)
        wait_for(lambda: state(device)["phase"] == "changed", proc)
        assert state(device)["operation"] == op
        action(device, "allow", operation=op, choice=state(device)["choice"], expected=409)
        if browser:
            subprocess.run(
                ["node", HERE / "share.cjs", "--changed", remote / "session"],
                timeout=60,
                check=True,
            )
        right.rename(remote / "unused")
        (remote / "previous").rename(right)
        print("Both panels rejected the replaced directory after dismissal OK", flush=True)
        op = start()
        token = approve(op)
        result = action(center, "apply", csrf, operation=op, confirmation=token)
        assert result["phase"] == "pending", result["phase"]
        assert [(a["node_id"], a["action"], a["status"]) for a in result["outcomes"]] == [
            (idle["source_node_id"], "add_device", "verified"),
            (row["node_id"], "add_device", "unknown"),
        ]
        assert (remote / "disconnected").is_file()
        assert json.loads(device.call())["link"] == "offline"
        assert not agent(center)["folders"]
        action(center, "apply", csrf, operation=op, confirmation=token, expected=409)
        (remote / "restored").touch()
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        result = action(center, "apply", csrf, operation=op, confirmation=result["confirmation"])
        print(
            "Lost write response, reconnect and journal reconciliation",
            result["phase"],
            result["completed"],
            flush=True,
        )
        assert result["phase"] == "verified"
        action(center, "apply", csrf, operation=op, confirmation=token, expected=409)
        wait_for(lambda: state(device)["phase"] == "verified", proc)
        assert result["completed"] == 4
        (folder,) = agent(center)["folders"]
        assert not folder["allow_files"] and not folder["allow_pause"]
        fid = folder["folder_id"]
        assert result["syncthing_folder_id"] == fid
        assert len(result["outcomes"]) == 4 and all(
            s["status"] == "verified" for s in result["outcomes"]
        )

        def observed():
            path = f"/api/nodes/{row['node_id']}/folders"
            return any(
                f["syncthing_folder_id"] == fid for f in json.loads(center.call(path))["items"]
            )

        wait_for(observed, main)
        assert json.loads((remote / "lan-device.json").read_bytes())["watch"] == [fid]
        for value in (
            ET.parse(remote / "local-sync/config.xml").findtext("gui/apikey"),
            ET.parse(home / "local-sync/config.xml").findtext("gui/apikey"),
            json.loads((remote / "lan-device.json").read_bytes())["credential"],
            user["password"],
        ):
            for payload in [
                center.call("share/status"),
                device.call("share/status"),
                center.call("/api/agents"),
                (home / "postgres.log").read_bytes(),
            ]:
                assert value.encode() not in payload
        print("Read-only registry and secret checks OK", flush=True)
        nodes = json.loads(center.call("/api/nodes"))["items"]
        (source,) = [n for n in nodes if n["id"] != row["node_id"]]

    local_route(home, remote, row["device_id"])
    local_route(remote, home, source["syncthing_device_id"])
    with run(package, home) as (center, main), run(package, remote) as (device, proc):
        wait_for(lambda: center.stage("ready"), main)
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        wait_for(
            lambda: (
                (left / "second.txt").read_bytes() == b"reverse"
                and (right / "public.txt").read_bytes() == b"forward"
            ),
            proc,
        )
        assert not (right / "excluded.txt").exists()
        assert (left / ".stignore").read_bytes() == b"excluded.txt\n"
        print("Both directions and ignore policy OK", flush=True)
        if browser:
            subprocess.run(
                ["node", HERE / "share.cjs", home / "session", remote / "session"],
                input=json.dumps(user).encode(),
                timeout=140,
                check=True,
            )
            csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]

        def copy(node_id):
            items = json.loads(center.call(f"/api/nodes/{node_id}/folders"))["items"]
            return next((f["id"] for f in items if f["syncthing_folder_id"] == fid), None)

        local_copy = wait_for(lambda: copy(source["id"]), main)
        peer_copy = wait_for(lambda: copy(row["node_id"]), main)
        action(center, "start", csrf, agent=key, folder=peer_copy, expected=409)
        op = start(folder=local_copy)
        assert state(center)["syncthing_folder_id"] == fid
        token = approve(op)
        post(center, f"/api/agents/{key}/revoke", csrf)
        result = action(center, "apply", csrf, operation=op, confirmation=token)
        assert result["phase"] == "cancelled"
        wait_for(lambda: json.loads(device.call())["link"] == "denied", proc)
        print("Revocation OK", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.package.resolve(strict=True), work, args.browser)
    finally:
        shutil.rmtree(work)
