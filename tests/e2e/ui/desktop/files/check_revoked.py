"""Revoke a disposable device after consent. Never touch an existing SCC profile."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parents[3] / "integration"
sys.path[:0] = [str(INTEGRATION / "desktop/runtime"), str(INTEGRATION / "pairing")]


def window(client):
    return {"origin": client.origin, "cookie": client.cookies["scc_window"]}


def check(kit, work):
    from check_pairing import with_folder
    from check_runtime import prepare, run, wait_for

    home, remote = work / "center", work / "device"
    with_folder(kit, home)
    demo = home / "fixture" / "sample.txt"
    demo.write_bytes(b"demo")
    other = remote / "share-demo"
    other.mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
    owner = {"login": "demoowner", "password": secrets.token_hex(24)}
    with run(kit, home) as center, run(kit, remote) as device:
        prepare(center, owner)
        wait_for(lambda: device.state()["stage"] == "choose")
        account = dict(owner=owner, center=window(center), device=window(device))
        cmd = ["node", HERE / "revoked.cjs"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=work) as browser:
            try:
                browser.stdin.write(json.dumps(account).encode())
                browser.stdin.close()
                wait_for(lambda: (work / "reviewing").exists() or browser.poll() is not None, 150)
                if not (work / "reviewing").is_file():
                    raise RuntimeError("No review in the browser")
                plan = json.loads(center.call("/setup/share/status"))
                assert plan["phase"] == "review" and plan["confirmation"]
                (agent,) = json.loads(center.call("/api/agents"))["items"]
                assert agent["agent_id"] == plan["agent_id"]
                assert agent["node_id"] == plan["target_node_id"] and agent["status"] == "online"
                route = "/api/agents/" + plan["agent_id"]
                center.call(route + "/revoke", {})
                assert json.loads(center.call(route))["status"] == "revoked"
                (work / "revoked").touch()
                if browser.wait(timeout=100) != 0:
                    raise RuntimeError("The screens did not confirm the stopped request")
            finally:
                if browser.poll() is None:
                    browser.kill()
                    browser.wait(timeout=10)
        state = json.loads(center.call("/setup/share/status"))
        assert state["operation"] == plan["operation"] and state["phase"] == "cancelled"
        assert not state["confirmation"] and state["outcomes"] == []
        old = {field: plan[field] for field in ("operation", "confirmation")}
        center.call("/setup/share/apply", old, expected=409)
        assert not json.loads(center.call("/setup/share/status"))["outcomes"]
        assert not json.loads(center.call(route))["folders"]
        assert demo.read_bytes() == b"demo" and not any(other.iterdir())
    print("PASS revoked registration, previous approval refused and no attempts or grants")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Checks must be enabled")
    root = Path(tempfile.gettempdir()).resolve() / ("scc-revoked-" + secrets.token_hex(12))
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.kit.resolve(strict=True), root)
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)
