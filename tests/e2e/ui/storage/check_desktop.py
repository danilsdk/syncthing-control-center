"""Run the desktop storage form on a disposable two-profile kit, without a VPS."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARING = HERE.parent / "sharing"
sys.path[:0] = [str(SHARING), str(HERE.parents[2] / "integration/desktop/runtime")]


def check(kit, work):
    from check_panel import center_picker, disconnected_device, local_route
    from check_runtime import run, wait_for

    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        profile.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        (profile / "share-demo").mkdir()
        (profile / "share-demo" / f"{profile.name}.txt").write_bytes(b"fixture")
    (home / "share-second").mkdir()
    owner = {"login": "admin", "password": secrets.token_urlsafe(27)}
    with center_picker(kit, home), disconnected_device(kit, remote):
        subprocess.run(
            ["node", SHARING / "panel.cjs", home / "session", remote / "session"],
            input=json.dumps(owner).encode(),
            timeout=315,
            check=True,
        )
    (binding,) = json.loads((home / "center-control.json").read_bytes())["grants"].values()
    local_route(home, remote, binding["target"]["device_id"])
    local_route(remote, home, binding["source"]["device_id"])
    path = "/api/direct-files/" + binding["copy"] + "/storage"
    with run(kit, home) as center, run(kit, remote) as device:
        wait_for(lambda: center.state()["stage"] == "ready")
        wait_for(lambda: device.state()["link"] == "online")
        center.login(owner)
        before = json.loads(center.call(path))
        assert before["mode"] == "device_only" and not before["server_copy_configured"]
        assert len(before["members"]) == 2
        assert all(m["browser_origin"] is None for m in before["members"])
        payload = {
            "origin": center.origin,
            "window": center.cookies["scc_window"],
            "owner": owner,
            "folder": binding["copy"],
            "storage": before,
        }
        subprocess.run(
            ["node", HERE / "desktop.cjs"],
            input=json.dumps(payload).encode(),
            timeout=90,
            check=True,
        )
        assert json.loads(center.call(path)) == before
        assert device.state()["link"] == "online"
    print("PASS B17 desktop participants, source, no web origin, unchanged storage and revision")


if __name__ == "__main__":
    kit = Path(sys.argv[1]).resolve(strict=True)
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-storage-" + secrets.token_hex(12))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(kit, work)
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)
