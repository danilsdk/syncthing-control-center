"""Run B17 in Chromium against the disposable PostgreSQL and Syncthing A19 stand."""

import importlib.util
import json
import subprocess
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "a19_live", ROOT / "tests/integration/direct_files/run_live.py"
)
a19 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a19)


def browser(action, common, **kwargs):
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("browser.cjs"))],
        cwd=ROOT,
        timeout=45,
        check=False,
        text=True,
        capture_output=True,
        input=json.dumps(common | kwargs | {"action": action}),
    )
    if result.returncode:
        raise RuntimeError(f"B17 browser action {action} failed:\n{result.stderr.strip()}")
    decoded = json.loads(result.stdout)
    common["storageState"] = decoded["storage"]
    return decoded["result"]


def exercise(api, db, mesh, nodes, roots, cert, stack, password):
    with db.session() as session:
        folder_id = str(session.scalar(a19.select(a19.Folder.id)))
    source = nodes[1]
    source_device = source.node["device_id"]
    source_name = "B17 source"
    common = {
        "panel": api.url,
        "password": password,
        "folderId": folder_id,
        "folderSyncthingId": a19.SHARED,
        "name": source_name,
        "deviceId": source_device,
        "testCertificate": cert[2],
    }
    browser("server", common)
    invite = browser("invite", common)
    config = a19.connection(source)
    credential = token_urlsafe(32)
    profile = a19.Profile(
        agent_id=UUID(invite["agent_id"]),
        device_id=source_device,
        credential=credential,
        center=api.url,
        loopback_http=True,
        syncthing_url=config["base_url"],
        syncthing_key=config["api_key"],
        watch=(a19.SHARED,),
    )
    center = a19.Center(profile)
    center.claim(invite["invitation"], profile.agent_id, profile.device_id)
    browser("confirm", common, fingerprint=a19.token_digest(credential)[:16])
    print("PASS B17 real invitation and fingerprint confirmation", flush=True)

    endpoints = [f"https://127.0.0.1:{a19.a18.free_port()}" for _ in nodes[1:]]
    files = a19.DeviceFiles(
        profile,
        a19.LocalFiles(
            roots={a19.SHARED: roots[1]},
            browser={"origin": endpoints[0], "certificate": cert[0], "private_key": cert[1]},
        ),
        center,
    )
    stack.enter_context(a19.listener(files))
    adapter = a19.HttpSyncthingAdapter(profile.connection(), expected_device_id=source_device)
    stack.callback(adapter.close)
    worker = a19.Worker(profile, center, adapter, files=files)
    headers = a19.panel_session(api, api.url, password)
    receivers = a19.devices(api, headers, endpoints[1:], cert, nodes[2:], roots[2:], stack)
    workers = [(worker, invite["agent_id"]), *receivers]

    assert not a19.bench.stop()["running"]
    mesh.detached = True
    restarted = [a19.bench.BenchClient(node) for node in a19.bench.start()["nodes"]]
    for agent, _ in workers:
        assert agent.poll() == "ok"

    members = [
        {"name": name, "deviceId": agent.profile.device_id, "endpoint": endpoint}
        for (agent, _), name, endpoint in zip(
            workers,
            [source_name, *(node.node["name"] for node in nodes[2:])],
            endpoints,
            strict=True,
        )
    ]
    browser("switchMode", common, mode="device_only", members=members, source=invite["agent_id"])
    path = f"/api/direct-files/{folder_id}"
    _, mode = api.request("GET", path + "/storage")
    assert mode["mode"] == "device_only"

    vps_before = {file.name for file in roots[0].iterdir() if file.is_file()}
    data = "B17 isolated browser upload"
    result = browser("upload", common, data=data)
    version = result["version_id"]
    assert UUID(version)
    entry = next(
        item for item in api.request("GET", path + "/history")[1]["items"] if item["id"] == version
    )
    a19.exchange(restarted, roots, entry["filename"], data.encode(), source=1, receivers=(2, 3))
    a19.evidence(api, workers, path + "/history", version, 3)
    browser(
        "download",
        common,
        mobile=True,
        version=version,
        data=data,
        recipient=receivers[0][0].profile.device_id,
    )
    assert {file.name for file in roots[0].iterdir() if file.is_file()} == vps_before
    print(
        "PASS B17 mode change, direct upload, peer checks and mobile browser download", flush=True
    )

    browser("revoke", common)
    browser("historical", common, version=version, ended=False)
    browser("switchMode", common, mode="server_copy")
    browser("historical", common, version=version, ended=True)
    _, mode = api.request("GET", path + "/storage")
    assert mode["mode"] == "server_copy"
    print(
        "PASS B17 revocation preserved historical proof and mode switch archived the version",
        flush=True,
    )


if __name__ == "__main__":
    a19.exercise = exercise
    a19.main()
