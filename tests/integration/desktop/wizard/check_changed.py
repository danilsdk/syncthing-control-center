"""Two real desktop-mode profiles with a membership change after consent."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "runtime"), str(HERE.parents[1] / "provisioning")]


def window(client):
    return {"origin": client.origin, "cookie": client.cookies["scc_window"]}


def check(kit, work):
    from check_membership import add_existing_policy, add_member, with_folder
    from check_runtime import prepare, run, wait_for

    home, remote = work / "center", work / "device"
    with_folder(kit, home)
    peer = add_existing_policy(kit, home, work)
    config = home / "local-sync/config.xml"
    # The earlier A29 fixture includes this peer from the start. In this
    # fixture it must be known, but must join the group only during review.
    doc = ET.parse(config)
    folder = doc.find("folder[@id='pair-fixture']")
    member = folder.find(f"device[@id='{peer}']")
    if member is not None:
        folder.remove(member)
        doc.write(config, encoding="utf-8")
    (remote / "share-demo").mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with run(kit, home) as center, run(kit, remote) as device:
        prepare(center, owner)
        wait_for(lambda: device.state()["stage"] == "choose")
        account = dict(owner=owner, peer=peer, center=window(center), device=window(device))
        cmd = ["node", HERE / "changed.cjs"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=work) as browser:

            def signal(name):
                if browser.poll() is not None:
                    raise RuntimeError(f"Browser stopped before {name}")
                return (work / name).exists()

            try:
                browser.stdin.write(json.dumps(account).encode())
                browser.stdin.close()
                wait_for(lambda: signal("reviewing"), 120)
                plan = json.loads(center.call("/setup/share/status"))
                assert plan["phase"] == "review" and not plan["others"]
                add_member(kit, home, peer)
                (work / "changed").touch()
                wait_for(lambda: signal("blocked"))
                for client in (center, device):
                    result = json.loads(client.call("/setup/share/status"))
                    assert result["operation"] == plan["operation"]
                    assert result["phase"] == "changed"
                    assert not result.get("confirmation") and not result.get("outcomes")
                previous = {key: plan[key] for key in ("operation", "confirmation")}
                center.call("/setup/share/apply", previous, expected=409)
                (work / "retry").touch()
                assert browser.wait(timeout=115) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
                    browser.wait(timeout=10)
        (agent,) = json.loads(center.call("/api/agents"))["items"]
        (grant,) = agent["folders"]
        assert grant["folder_id"] == "pair-fixture"
        assert not grant["allow_files"] and not grant["allow_pause"]
    folder = ET.parse(config).find("folder[@id='pair-fixture']")
    ids = {item.get("id") for item in folder.findall("device")}
    assert len(ids) == 3 and {peer, agent["device_id"]} <= ids
    assert folder.find("versioning").get("type") == "simple"
    assert not (work / "browser-attempt").exists()
    print("Both desktop clients rejected stale consent. Group, versioning and rights OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    args = parser.parse_args()
    root = Path(tempfile.gettempdir()).resolve() / ("scc-wizard-change-" + secrets.token_hex(12))
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.kit.resolve(strict=True), root)
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)
