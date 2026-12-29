"""Use unmodified clocks and two real local profiles. Allow seven minutes."""

import argparse
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

SHARE = "/setup/share/"


def share(client, action="status", data=None, **options):
    return json.loads(client.call(SHARE + action, data, **options))


def picker(client, fields):
    ticket = share(client, "picker", fields)
    assert ticket["v"] == 1 and ticket["action"] == "pick" and ticket["purpose"] == "folder"
    return {"X-SCC-Picker": ticket["id"]}


def exercise(kit, root):
    from check_runtime import prepare, run, wait_for

    left, right = root / "center", root / "device"
    for home in (left, right):
        home.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        (home / "share-demo").mkdir()
    with run(kit, left) as center, run(kit, right) as device:
        prepare(center, dict(login="owner", password=secrets.token_urlsafe(27)))
        center.change("lan/invite")
        code = json.loads(center.call("/setup/lan/status"))["codes"][0]
        device.change("device")
        wait_for(lambda: device.state()["stage"] == "invitation")
        device.call("/setup/lan/join", {"code": code}, expected=204)
        wait_for(lambda: device.state()["stage"] == "source")
        device.change("source/managed")
        wait_for(lambda: device.state()["stage"] == "verify")
        proof = device.state()["proof"]
        assert proof and proof == json.loads(center.call("/setup/lan/status"))["proof"]
        device.call("/setup/lan/confirm", {"proof": proof}, expected=204)
        center.call("/setup/lan/approve", {"proof": proof}, expected=204)
        wait_for(lambda: (device.state().get("device_summary") or {}).get("fresh"))

        (agent,) = json.loads(center.call("/api/agents"))["items"]
        fields = {"agent": agent["agent_id"]}
        stale = picker(center, fields)
        time.sleep(31)
        center.call(SHARE + "start", fields, extra=stale, expected=409)
        assert share(center)["phase"] == "idle"
        print("Expired picker rejected without opening a request", flush=True)

        current = picker(center, fields)
        initial = share(center, "start", fields, extra=current)
        op = {"operation": initial["operation"]}
        wait_for(lambda: share(device)["phase"] == "offered")
        ticket = picker(device, op)
        chosen = share(device, "choose", op, extra=ticket)
        assert chosen["phase"] == "selected"
        device.call(SHARE + "choose", op, extra=ticket, expected=409)
        share(device, "allow", op | {"choice": chosen["choice"]})
        wait_for(lambda: share(center)["phase"] == "review")
        plan = share(center)
        assert plan["confirmation"] and plan["expires"] > 0
        print("Waiting for real consent deadline, seconds", plan["expires"], flush=True)
        time.sleep(plan["expires"] + 2)
        wait_for(lambda: share(device)["phase"] == "expired", 30)
        status = share(center)
        assert status["phase"] == "expired" and status["confirmation"] is None
        center.call(SHARE + "apply", op | {"confirmation": plan["confirmation"]}, expected=409)
        assert not share(center)["outcomes"]
        share(center, "cancel", op)
        center.call(SHARE + "start", fields, extra=current, expected=409)
        assert share(center)["phase"] == "idle"
        (agent,) = json.loads(center.call("/api/agents"))["items"]
        assert not agent["folders"]
        print("Both consents expired. No write, no new observation rights, replay blocked")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    args = parser.parse_args()
    root = Path(tempfile.gettempdir()).resolve() / ("scc-wizard-expiry-" + secrets.token_hex(12))
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        exercise(args.kit.resolve(strict=True), root)
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)
