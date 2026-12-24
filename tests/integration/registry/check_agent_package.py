"""Run a packaged center and two agents against disposable local Syncthing profiles."""

import json
import secrets
import shutil
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pairing"))
from check_pairing import post, run, wait_for, with_folder  # noqa: E402


def join(center, device, process, csrf):
    post(center, "invite", csrf)
    code = json.loads(center.call("lan/status"))["codes"][0]
    device.change("device")
    wait_for(lambda: device.stage("invitation"), process)
    device.call("lan/join", body={"code": code}, expected=204)
    wait_for(lambda: device.stage("source"), process)
    device.change("source/managed")
    wait_for(lambda: device.stage("verify"), process)
    proof = json.loads(device.call())["proof"]
    assert proof and proof == json.loads(center.call("lan/status"))["proof"]
    device.call("lan/confirm", body={"proof": proof}, expected=204)
    post(center, "approve", csrf, {"proof": proof})
    wait_for(lambda: json.loads(device.call())["link"] == "online", process)


def registry(center):
    assert json.loads(center.call("/api/connections"))["total"] == 0
    nodes = json.loads(center.call("/api/nodes"))
    assert nodes["total"] == 2
    copies = {}
    for node in nodes["items"]:
        assert node["via_agent"] and not node.get("allow_commands") and not node["is_stale"]
        (folder,) = json.loads(center.call(f"/api/nodes/{node['id']}/folders"))["items"]
        assert folder["label"] == "Pairing test" and not folder["is_stale"]
        assert folder["syncthing_folder_id"] == "pair-fixture" and folder["present"]
        access = folder["agent_access"]
        assert not any(access[k] for k in ("can_pause", "can_verify_files", "can_transfer_files"))
        copies[node["syncthing_device_id"]] = (node["id"], folder["id"], access["agent_id"])
        topology = center.call(f"/api/topology/nodes/{node['id']}/folders/{folder['id']}")
        assert [p["relationship"] for p in json.loads(topology)["participants"]] == ["anchor"]
    assert len(copies) == 2
    assert all(len(set(ids)) == 2 for ids in zip(*copies.values(), strict=True))
    return copies


def check(package, work):
    home = work / "center"
    user = {"login": "owner", "password": secrets.token_urlsafe(27)}
    profiles = [work / "first", work / "second"]
    for profile in profiles:
        with_folder(package, profile)
    with run(package, home) as (center, main), ExitStack() as devices:
        center.change("center")
        wait_for(lambda: center.stage("source"), main)
        center.change("source/skip")
        wait_for(lambda: center.stage("owner"), main)
        center.call("owner", body=user)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        assert json.loads(center.call("/api/nodes"))["total"] == 0
        for profile in profiles:
            device, proc = devices.enter_context(run(package, profile))
            join(center, device, proc, csrf)
        original = registry(center)
        print(
            "Two real services, distinct copies, no direct connection or write access OK",
            flush=True,
        )
    with run(package, home) as (center, main), ExitStack() as devices:
        # A center without a local instance may ask whether to add one on restart.
        wait_for(lambda: center.stage("ready") or center.stage("source"), main)
        if center.stage("source"):
            assert not json.loads(center.call())["syncthing"]["problem"]
            center.change("source/skip")
            wait_for(lambda: center.stage("ready"), main)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        for profile in profiles:
            device, proc = devices.enter_context(run(package, profile))
            wait_for(lambda device=device: json.loads(device.call())["link"] == "online", proc)
        assert registry(center) == original
        node_id, _, agent_id = next(iter(original.values()))
        post(center, f"/api/agents/{agent_id}/revoke", csrf)
        assert json.loads(center.call(f"/api/nodes/{node_id}"))["is_stale"]
        (folder,) = json.loads(center.call(f"/api/nodes/{node_id}/folders"))["items"]
        assert folder["is_stale"] and not folder.get("agent_access")
        print("Persistent node and folder UUIDs after restart, immediate revocation OK", flush=True)


if __name__ == "__main__":
    work = Path(tempfile.gettempdir()) / ("scc-registry-" + secrets.token_hex(10))
    work.mkdir()
    try:
        check(Path(sys.argv[1]).resolve(), work)
    finally:
        shutil.rmtree(work)
