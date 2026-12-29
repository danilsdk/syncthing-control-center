"""Real two-profile pairing then native-channel checks of profile and account isolation."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from http.client import HTTPConnection
from pathlib import Path


def put(client, path, payload, expected=200, *, csrf=True):
    headers = {
        "Content-Type": "application/json",
        "Origin": client.origin,
        "Cookie": "; ".join(k + "=" + v for k, v in client.cookies.items()),
    }
    if csrf:
        headers["X-CSRF-Token"] = client.csrf
    connection = HTTPConnection("127.0.0.1", client.port, timeout=12)
    try:
        connection.request("PUT", path, json.dumps(payload).encode(), headers)
        response = connection.getresponse()
        data = response.read()
        assert response.status == expected, (path, response.status, expected)
        return json.loads(data) if data else None
    finally:
        connection.close()


def exercise(kit, root, inspect=None):
    here = Path(__file__).resolve().parent
    ui = here.parents[2] / "e2e/ui/sharing"
    sys.path.insert(0, str(here.parent / "runtime"))
    sys.path.insert(0, str(ui))
    from check_panel import center_picker, disconnected_device
    from check_runtime import Native, run, wait_for

    home, remote = root / "center", root / "device"
    for profile in (home, remote):
        profile.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        folder = profile / "share-demo"
        folder.mkdir()
        (folder / f"{profile.name}.txt").write_bytes(b"fixture")
    (home / "share-second").mkdir()
    owner = dict(login="admin", password=secrets.token_urlsafe(27))
    reader = dict(login="reader", password=secrets.token_urlsafe(27))
    # Seed a portable profile with a paired device via the existing picker and
    # lost-response fixtures. Only the local folder dialog is substituted.
    with center_picker(kit, home), disconnected_device(kit, remote):
        subprocess.run(
            ["node", ui / "panel.cjs", home / "session", remote / "session"],
            input=json.dumps(owner).encode(),
            timeout=315,
            check=True,
        )
    (binding,) = json.loads((home / "center-control.json").read_bytes())["grants"].values()
    folder = binding["copy"]
    prefs = "/_desktop/preferences"
    with run(kit, home) as client, run(kit, remote) as device:
        wait_for(lambda: client.state()["stage"] == "ready")
        background = "/_desktop/status"
        client.call(background, auth=False, expected=403)
        snapshot = json.loads(client.call(background))
        assert snapshot == {
            "v": 1,
            "role": "center",
            "stage": "ready",
            "operation": None,
            "notification_owner": "core",
        }
        client.call(prefs, expected=401)
        client.login(owner)
        wait_for(lambda: (device.state().get("device_summary") or {}).get("fresh"))
        assert device.state()["device_summary"]["contact"]
        device.call(prefs, expected=409)
        assert json.loads(device.call(background))["role"] == "device"
        picker = "/setup/share/picker"
        start = "/setup/share/start"
        fields = {"agent": binding["agent"]}
        client.call(start, fields, expected=409)
        client.call(picker, fields | {"path": "invalid"}, expected=409)
        ticket = json.loads(client.call(picker, fields))
        assert ticket["purpose"] == "folder" and ticket["action"] == "pick"
        ticket_header = {"X-SCC-Picker": ticket["id"]}
        client.call(start, fields | {"control": True}, extra=ticket_header, expected=409)
        client.call(start, fields, extra=ticket_header, expected=409)
        assert not (remote / "database").exists()
        create = json.loads(client.call("/api/access/operators", reader, expected=201))
        account = "/api/access/operators/" + create["id"]
        review = json.loads(client.call(account + "/review"))
        put(
            client,
            account + "/folders/" + folder + "/observation",
            {"action": "allow", "expected": review},
            expected=204,
        )
        assert json.loads(client.call(prefs))["theme"] == "system"
        put(client, prefs, {"theme": "dark"}, 403, csrf=False)
        put(client, prefs, {"user": create["id"], "theme": "dark"}, 422)
        put(client, prefs, {"folders": {"../escape": {}}}, 422)
        value = {
            "theme": "light",
            "featured": folder,
            "folders": {folder: {"label": "Проект", "glyph": "docs"}},
        }
        assert put(client, prefs, value)["featured"] == folder
        other = Native(client.record)
        other.cookies["scc_window"] = client.cookies["scc_window"]
        other.login(reader)
        assert not json.loads(other.call(prefs))["folders"]
        other.call("/setup/state", expected=403)
        other.call(picker, fields, expected=403)
        other.call("/setup/maintenance", expected=403)
        assert put(other, prefs, {"theme": "dark"})["theme"] == "dark"
        assert json.loads(client.call(prefs))["theme"] == "light"
        if inspect:
            inspect(client, owner, reader, "light")
        old = client.port
    with run(kit, home) as client:
        wait_for(lambda: client.state()["stage"] == "ready")
        assert client.port != old
        client.login(owner)
        settings = json.loads(client.call(prefs))
        assert settings["folders"][folder]["label"] == "Проект"
        if inspect:
            inspect(client, owner, reader, "dark")
        print(
            "Different port, same owner and preferences. Observer isolated. Device and CSRF OK",
            flush=True,
        )


def check(kit, inspect=None):
    root = Path(tempfile.gettempdir()).resolve() / ("scc-consent-wizard-" + secrets.token_hex(12))
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        exercise(kit, root, inspect)
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    check(parser.parse_args().kit.resolve(strict=True))
