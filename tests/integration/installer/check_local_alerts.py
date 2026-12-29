"""Run against the unpacked kit, including its real OS notification adapter."""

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
from check_panel import center_picker, disconnected_device, local_route, run, state, wait_for  # noqa: E402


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

    def put(rule, csrf):
        req = Request(
            center.origin + base + "/control",
            json.dumps(rule).encode(),
            {"Content-Type": "application/json", "Origin": center.origin, "X-CSRF-Token": csrf},
            method="PUT",
        )
        with center.http.open(req, timeout=10) as response:
            return json.load(response)

    with run(kit, home) as (center, main), run(kit, remote) as (device, proc):
        csrf = ready()
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        (home / "share-demo/warmup.txt").write_bytes(b"warmup")
        wait_for(lambda: two("warmup.txt"), main)
        old_rule = json.loads(center.call(base + "/control"))
        rule = put(
            old_rule | dict(required_device_ids=[binding["target"]["device_id"]], minutes=1), csrf
        )
        assert rule["minutes"] == 1

    def browser(phase):
        data = dict(
            phase=phase,
            origin=center.origin,
            user=user,
            folder=binding["copy"],
            id=late["id"] if phase != "subscribe" else None,
        )
        subprocess.run(
            ["node", UI / "local-alerts/panel.cjs"],
            input=json.dumps(data).encode(),
            timeout=160,
            check=True,
        )

    alerts = "/api/delivery-alerts/" + binding["copy"]
    delay, recovery = "delivery_delayed", "delivery_recovered"

    def journal(*expected):
        time.sleep(0.5)
        report = json.loads(center.call(alerts))
        assert report["desktop_enabled"] is True
        receipts = report["journal"]
        if len(receipts) < len(expected) or any(row["state"] == "pending" for row in receipts):
            return None
        assert sorted(row["kind"] for row in receipts) == sorted(expected)
        assert all(row["attempts"] == 1 and row["state"] in {"sent", "failed"} for row in receipts)
        print(
            "A36 OS adapter",
            sys.platform,
            [(row["kind"], row["state"], row["attempts"]) for row in receipts],
            flush=True,
        )
        return receipts

    with run(kit, home) as (center, main):
        ready()
        assert json.loads(center.call(base + "/control")) == rule
        assert json.loads(center.call(alerts + "/desktop")) == {"enabled": False, "available": True}
        browser("subscribe")
        assert json.loads(center.call("/api/notifications/" + binding["copy"] + "/settings")) == {
            "enabled": True,
            "delay_seconds": 60,
        }
        assert journal() == []
        (home / "share-demo/after.txt").write_bytes(b"late delivery")
        new = wait_for(lambda: active("after.txt"), main)
        assert new["history_complete"] and new["original_result"]["status"] == "pending"

        def missed():
            time.sleep(0.45)
            item = active("after.txt")
            return item if item["original_result"]["status"] == "missed" else None

        late = wait_for(missed, main)
        warning = wait_for(lambda: journal(delay), main)
        report = json.loads(center.call(alerts))
        assert any(
            item["state"] == "delayed" and item["overdue"] and item["version_id"] == late["id"]
            for item in report["items"]
        )
        print("A36 deadline missed with browser closed and recipient offline", flush=True)
        old_origin = center.origin
    with run(kit, home) as (center, main):
        ready()
        assert active("after.txt")["original_result"]["status"] == "missed"
        assert journal(delay) == warning
        print("A36 restart, new port:", old_origin != center.origin, flush=True)
        with run(kit, remote) as (device, proc):
            wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
            wait_for(
                lambda: (remote / "share-demo/after.txt").read_bytes() == b"late delivery", proc
            )
            result = wait_for(lambda: two("after.txt"), main)
            assert result["original_result"] == late["original_result"]
            both = wait_for(lambda: journal(delay, recovery), main)
            assert warning[0] in both
            assert not (remote / "desktop-alerts.json").exists()
            browser("edit")
            updated = active("after.txt")
            assert (
                updated["original_result"] == late["original_result"]
                and not updated["deadline_missed"]
            )
            summary = page()["summary"]
    with run(kit, home) as (center, main), run(kit, remote) as (device, proc):
        ready()
        wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
        wait_for(lambda: two("after.txt"), main)
        assert page()["summary"] == summary
        browser("verify")
        assert journal(delay, recovery) == both
        print("A36 recovered, two revisions, original miss and no duplicate on restart", flush=True)


if __name__ == "__main__":
    root = Path(tempfile.gettempdir()).resolve()
    work = root / ("scc-consent-alerts-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(Path(sys.argv[1]).resolve(strict=True), work)
    finally:
        if work.resolve().parent == root and work.name.startswith("scc-consent-alerts-"):
            shutil.rmtree(work)
