"""Change a disposable group's membership while two installed panels show a plan."""

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import uuid4

from check_apply import (
    ProvisioningAdapter,
    Selection,
    add_existing_policy,
    configured_connection,
    with_folder,
)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "folder_consent"))
from check_share import action, agent, join, run, state, wait_for  # noqa: E402


def add_member(kit, home, peer):
    import local_syncthing as st
    from app.syncthing_adapter.provisioning import LocalEndpoint

    settings = st.connection(st.verified_binary(kit), home / "local-sync", None)
    identity = settings.expected_device_id
    node = uuid4()
    link = configured_connection(settings, node).model_copy(update={"allow_commands": True})
    adapter = ProvisioningAdapter(link, expected_device_id=identity)
    try:
        local = Selection(node_id=node, directory_id=uuid4(), device_id=identity)
        other = Selection(node_id=uuid4(), directory_id=uuid4(), device_id=peer)
        endpoint = LocalEndpoint(local, home / "fixture", adapter, lambda _: True)
        side = endpoint.observe(other, "pair-fixture")
        assert side.steps == ("add_member",) and not side.conflicts
        endpoint.send(side, lambda: True)
        assert set(endpoint.observe(other, "pair-fixture").members) == {peer, identity}
    finally:
        adapter.close()


def check(kit, work):
    home, remote = work / "center", work / "device"
    with_folder(kit, home)
    peer = add_existing_policy(kit, home, work)
    config = home / "local-sync/config.xml"
    doc = ET.parse(config)
    folder = doc.find("folder[@id='pair-fixture']")
    folder.remove(folder.find(f"device[@id='{peer}']"))
    doc.write(config, encoding="utf-8")
    (remote / "share-demo").mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
    user = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with run(kit, home) as (center, main), run(kit, remote) as (device, proc):
        center.change("center")
        wait_for(lambda: center.stage("source"), main)
        center.change("source/managed")
        wait_for(lambda: center.stage("owner"), main)
        center.call("owner", body=user)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        join(center, device, proc, csrf)
        cmd = ["node", HERE / "membership.cjs", home / "session", remote / "session"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=work) as browser:
            try:
                browser.stdin.write(json.dumps([user, peer]).encode())
                browser.stdin.close()
                wait_for(lambda: (work / "reviewing").exists(), browser)
                plan = state(center)
                assert plan["phase"] == "review" and not plan["others"]
                add_member(kit, home, peer)
                (work / "changed").touch()
                wait_for(lambda: (work / "blocked").exists(), browser)
                result = state(center)
                assert result["phase"] == "changed" and not result["confirmation"]
                assert not result["outcomes"] and not agent(center)["folders"]
                action(
                    center,
                    "apply",
                    csrf,
                    operation=plan["operation"],
                    confirmation=plan["confirmation"],
                    expected=409,
                )
                (work / "retry").touch()
                assert browser.wait(timeout=100) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()
                    browser.wait(timeout=10)
        registration = agent(center)
        (grant,) = registration["folders"]
        assert grant["folder_id"] == "pair-fixture"
        assert not grant["allow_files"] and not grant["allow_pause"]
    group = ET.parse(config).find("folder[@id='pair-fixture']")
    ids = {item.get("id") for item in group.findall("device")}
    assert len(ids) == 3 and {peer, registration["device_id"]} <= ids
    print("New consent preserved the added member and granted observation only")


if __name__ == "__main__":
    work = Path(tempfile.gettempdir()).resolve() / ("scc-members-" + uuid4().hex)
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(Path(sys.argv[1]).resolve(strict=True), work)
    finally:
        shutil.rmtree(work)
