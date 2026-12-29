"""Private PostgreSQL, Chromium and Syncthing. No production service is contacted."""

# ruff: noqa: E402

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from contextlib import ExitStack, contextmanager
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [
    str(ROOT),
    str(ROOT / "deploy/syncthing"),
    str(ROOT / "tests/integration/registry"),
]

from alembic import command
from alembic.config import Config
from app.agents.protocol import token_digest
from app.contracts.interfaces import SystemClock
from app.models import DeliveryVersion, FileUpload, Folder, ManagedNode
from app.registry.admin import create_administrator
from app.syncthing_adapter.client import HttpSyncthingAdapter
from check_live import Api, bench, wait_for
from sqlalchemy import func, select

from agent.browser import listener
from agent.center import Center
from agent.files import DeviceFiles, LocalFiles
from agent.profile import Profile
from agent.worker import Worker

A18 = importlib.util.spec_from_file_location(
    "a18_acceptance", ROOT / "tests/integration/agent/check_live.py"
)
a18 = importlib.util.module_from_spec(A18)
A18.loader.exec_module(a18)
SHARED = "a19-isolated"


def prepare_bench(directory, binary):
    bench.RUNTIME = directory / "syncthing"
    bench.STATE = bench.RUNTIME / "state.json"
    bench.FOLDERS = (SHARED,)
    # Reserve distinct ports together before giving them to the private processes.
    with ExitStack() as stack:
        ports = []
        for _ in range(8):
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports.append(sock.getsockname()[1])
    bench.NODES = tuple(
        (name, ports[2 * idx], ports[2 * idx + 1])
        for idx, name in enumerate(("vps", "source", "first", "second"))
    )
    executable = bench.RUNTIME / "bin" / binary.name
    executable.parent.mkdir(parents=True)
    shutil.copy2(binary, executable)
    bench.prepare = lambda: executable
    configure = bench.configure

    def mesh(binary, previous):
        state = configure(binary, previous)
        for node in state["nodes"]:
            path = Path(node["home"]) / "config.xml"
            config = ET.parse(path)
            root = config.getroot()
            folder = root.find("folder")
            if mesh.detached:
                if node["name"] == "vps":
                    root.remove(folder)
                else:
                    vps = state["nodes"][0]["device_id"]
                    folder.remove(
                        next(child for child in folder.findall("device") if child.get("id") == vps)
                    )
            present = {entry.get("id") for entry in root.findall("device")}
            for peer in state["nodes"]:
                if peer["device_id"] not in present:
                    device = ET.SubElement(root, "device", {"id": peer["device_id"]})
                    ET.SubElement(device, "address").text = f"tcp://127.0.0.1:{peer['sync_port']}"
            config.write(path, encoding="utf-8", xml_declaration=True)
        return state

    mesh.detached = False
    bench.configure = mesh
    return mesh


def certificate(directory):
    cert, key = directory / "browser.crt", directory / "browser.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    public = subprocess.check_output(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"])
    der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=public)
    return cert, key, base64.b64encode(hashlib.sha256(der).digest()).decode()


def panel_session(api, origin, password, user="admin"):
    _, session = api.request(
        "POST",
        "/api/auth/login",
        {"login": user, "password": password},
        headers={"Origin": origin},
    )
    return {"Origin": origin, "X-CSRF-Token": session["csrf_token"]}


def playwright(panel, fingerprint, ticket, payload=None):
    run = subprocess.run(
        ["node", str(Path(__file__).with_name("browser.cjs"))],
        cwd=ROOT,
        timeout=40,
        check=False,
        text=True,
        capture_output=True,
        input=json.dumps(
            {
                "panel": panel,
                "testCertificate": fingerprint,
                "ticket": ticket,
                "payload": payload,
            }
        ),
    )
    if run.returncode:
        raise RuntimeError(f"Chromium test failed: {run.stderr.strip()}")
    return json.loads(run.stdout)


def connection(node):
    return {
        "display_name": node.node["name"],
        "expected_device_id": node.node["device_id"],
        "base_url": f"http://127.0.0.1:{node.node['api_port']}",
        "api_key": node.key,
        "allow_commands": False,
    }


def devices(api, headers, origins, keys, nodes, roots, stack, *, track=False):
    result = []
    for node, root, endpoint in zip(nodes, roots, origins, strict=True):
        config = connection(node)
        payload = {
            "display_name": node.node["name"],
            "device_id": config["expected_device_id"],
            "folders": [{"folder_id": SHARED, "allow_files": True}],
        }
        _, invitation = api.request("POST", "/api/agents", payload, headers=headers, expected=201)
        credential = token_urlsafe(32)
        profile = Profile(
            agent_id=UUID(invitation["agent_id"]),
            device_id=config["expected_device_id"],
            credential=credential,
            center=api.url,
            loopback_http=True,
            syncthing_url=config["base_url"],
            syncthing_key=config["api_key"],
            watch=(SHARED,),
        )
        center = Center(profile)
        center.claim(invitation["invitation"], profile.agent_id, profile.device_id)
        api.request(
            "POST",
            f"/api/agents/{profile.agent_id}/confirm",
            {"fingerprint": token_digest(credential)[:16]},
            headers=headers,
        )
        # Bind CORS to the panel origin used by the browser. The agent's
        # outgoing calls use the identical API origin in this isolated test.
        files = DeviceFiles(
            profile,
            LocalFiles(
                roots={SHARED: root},
                track=(SHARED,) if track else (),
                browser=None
                if endpoint is None
                else {
                    "origin": endpoint,
                    "certificate": keys[0],
                    "private_key": keys[1],
                },
            ),
            center,
        )
        stack.enter_context(listener(files))
        adapter = HttpSyncthingAdapter(profile.connection(), expected_device_id=profile.device_id)
        stack.callback(adapter.close)
        worker = Worker(profile, center, adapter, files=files)
        assert worker.poll() == "ok"
        result.append((worker, invitation["agent_id"]))
    return result


def exchange(nodes, roots, filename, data, source=0, receivers=(1, 2, 3)):
    def observed():
        for idx in (source, *receivers):
            nodes[idx].request(f"/rest/db/scan?folder={SHARED}", method="POST")
        return all(
            (roots[idx] / filename).is_file() and (roots[idx] / filename).read_bytes() == data
            for idx in receivers
        )

    wait_for(observed, 35)


def evidence(api, workers, history_path, version_id, expected):
    def collect():
        for worker, _ in workers:
            worker.poll()
        _, history = api.request("GET", history_path)
        version = next((row for row in history["items"] if row["id"] == version_id), None)
        if version is None:
            return False
        return (
            sum(
                bool(row["content_check"] and row["content_check"]["current"])
                for row in version["recipients"]
            )
            == expected
        )

    wait_for(collect, 25)


def exercise(api, db, mesh, nodes, roots, cert, stack, password):
    panel = api.url
    headers = panel_session(api, panel, password)
    endpoints = [f"https://127.0.0.1:{a18.free_port()}" for _ in nodes[1:]]
    workers = devices(api, headers, endpoints, cert, nodes[1:], roots[1:], stack)
    with db.session() as session:
        folder_id = session.scalar(select(Folder.id))
    direct = f"/api/direct-files/{folder_id}"
    gateway = f"/api/files/{folder_id}"
    history = f"/api/deliveries/{folder_id}"
    members = [
        {"agent_id": agent_id, "browser_origin": endpoint}
        for (_, agent_id), endpoint in zip(workers, endpoints, strict=True)
    ]
    change = {
        "mode": "device_only",
        "expected_revision": 0,
        "confirm": True,
        "source_agent_id": members[0]["agent_id"],
        "members": members,
    }

    api.request("PUT", direct + "/storage", change, headers=headers, expected=409)
    legacy = b"VPS demonstration copy"
    part = {
        "id": "0123456789abcdef",
        "name": "legacy.txt",
        "offset": 0,
        "size": len(legacy),
        "sha256": hashlib.sha256(legacy).hexdigest(),
        "data": base64.b64encode(legacy).decode(),
    }
    _, response = api.request("POST", gateway + "/uploads", part, headers=headers)
    exchange(nodes, roots, response["saved"]["filename"], legacy)
    wait_for(lambda: bool(api.request("GET", history)[1]["items"]), 15)
    version = api.request("GET", history)[1]["items"][0]
    evidence(api, workers, history, version["id"], 3)
    print(
        "PASS server copy synchronized to the source device and both recipients",
        flush=True,
    )

    assert not bench.stop()["running"]
    mesh.detached = True
    restarted = bench.start()["nodes"]
    nodes = [bench.BenchClient(node) for node in restarted]
    api.request(
        "PUT",
        direct + "/storage",
        change | {"confirm": False},
        headers=headers,
        expected=409,
    )
    status, state = api.request("PUT", direct + "/storage", change, headers=headers, expected=None)
    assert status == 200, state
    assert state["mode"] == "device_only" and state["existing_files_preserved"]
    api.request("POST", gateway + "/uploads", part, headers=headers, expected=409)
    vps_before = {path.name: path.read_bytes() for path in roots[0].iterdir() if path.is_file()}

    data = b"Isolated direct demonstration"
    metadata = {
        "name": "direct.txt",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    for worker, _ in workers:
        assert worker.poll() == "ok"
    _, ticket = api.request("POST", direct + "/uploads", metadata, headers=headers)
    interrupt(ticket, panel, cert[0], data[:3])
    with db.session() as session:
        assert session.get(DeliveryVersion, UUID(ticket["version_id"])) is None
    assert playwright(panel, cert[2], ticket, data.decode()) == {
        "status": 204,
        "text": "",
    }
    filename = api.request("GET", direct + "/history")[1]["items"][0]["filename"]
    exchange(nodes, roots, filename, data, source=1, receivers=(2, 3))
    evidence(api, workers, direct + "/history", ticket["version_id"], 3)
    download = (
        f"{direct}/versions/{ticket['version_id']}/download/{workers[2][0].profile.device_id}"
    )
    _, download_ticket = api.request("POST", download, headers=headers)
    assert playwright(panel, cert[2], download_ticket) == {
        "status": 200,
        "text": data.decode(),
    }
    assert {
        path.name: path.read_bytes() for path in roots[0].iterdir() if path.is_file()
    } == vps_before
    with db.session() as session:
        assert session.scalar(select(func.sum(func.octet_length(FileUpload.data)))) == 0
    print(
        "PASS TLS browser upload/download, interrupted transfer, and two recipient checks",
        flush=True,
    )

    replacement = roots[2] / filename
    replacement.write_bytes(b"x" * len(data))
    evidence(api, workers, direct + "/history", ticket["version_id"], 2)
    item = api.request("GET", direct + "/history")[1]["items"][0]
    result = next(
        row["content_check"]
        for row in item["recipients"]
        if row["device_id"] == workers[1][0].profile.device_id
    )
    assert result["verified_at"] and result["result"] == "mismatch" and not result["current"]

    bench.stop_owned_node(nodes[3].node, {})
    workers[2][0].poll()
    api.request("POST", download, headers=headers, expected=503)
    assert playwright(panel, cert[2], download_ticket)["status"] == 403
    print(
        "PASS equal-size replacement invalidated proof, and offline download was unavailable",
        flush=True,
    )

    operator_password = token_urlsafe(24)
    _, operator = api.request(
        "POST",
        "/api/access/operators",
        {"login": "tester", "password": operator_password},
        headers=headers,
        expected=201,
    )
    grant_path = f"/api/access/operators/{operator['id']}/folders/{folder_id}"
    grant = {"view_status": True, "read_files": True, "upload_files": True, "manage_folder": False}
    api.request("PUT", grant_path, grant, headers=headers)
    operator_api = Api(api.env)
    operator_api.url = api.url
    operator_headers = panel_session(operator_api, panel, operator_password, user="tester")
    _, operator_ticket = operator_api.request(
        "POST", direct + "/uploads", metadata, headers=operator_headers
    )
    api.request("PUT", grant_path, grant | {"upload_files": False}, headers=headers)
    assert playwright(panel, cert[2], operator_ticket, data.decode())["status"] == 403
    operator_api.request(
        "POST", direct + "/uploads", metadata, headers=operator_headers, expected=404
    )

    _, revoke_ticket = api.request("POST", direct + "/uploads", metadata, headers=headers)
    api.request("POST", f"/api/agents/{members[0]['agent_id']}/revoke", headers=headers)
    assert playwright(panel, cert[2], revoke_ticket, data.decode())["status"] == 403
    api.request("POST", direct + "/uploads", metadata, headers=headers, expected=503)
    print("PASS operator and device revocation blocked issued and new tickets", flush=True)

    _, restored = api.request(
        "PUT",
        direct + "/storage",
        {"mode": "server_copy", "expected_revision": state["revision"], "confirm": True},
        headers=headers,
    )
    assert restored["mode"] == "server_copy"
    api.request("POST", direct + "/uploads", metadata, headers=headers, expected=404)
    versions = api.request("GET", direct + "/history")[1]["items"]
    assert {version["id"] for version in versions} >= {ticket["version_id"], version["id"]}
    assert all(row["ended_at"] for row in versions)
    print("PASS switching back kept historical versions and existing files", flush=True)


def interrupt(ticket, panel, cert, partial):
    from urllib.parse import urlsplit

    origin = urlsplit(ticket["browser_origin"])
    message = (
        f"PUT /scc-file/v1 HTTP/1.1\r\nHost: {origin.netloc}\r\n"
        f"Origin: {panel}\r\nAuthorization: Bearer {ticket['ticket']}\r\n"
        f"Content-Length: {len(b'Isolated direct demonstration')}\r\n\r\n"
    )
    context = ssl.create_default_context(cafile=str(cert))
    with (
        socket.create_connection((origin.hostname, origin.port), timeout=5) as raw,
        context.wrap_socket(raw, server_hostname=origin.hostname) as tls,
    ):
        tls.sendall(message.encode() + partial)


def stop_bench():
    if bench.stop()["running"]:
        raise RuntimeError("The A19 test Syncthing processes are still running")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--syncthing", required=True, type=Path)
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory(prefix="scc-a19-live-") as work,
        ExitStack() as stack,
    ):
        directory = Path(work).resolve()
        os.chdir(ROOT)
        mesh = prepare_bench(directory, args.syncthing.resolve())
        stack.enter_context(bench.operation_lock())
        stack.callback(stop_bench)
        nodes = [bench.BenchClient(node) for node in bench.start()["nodes"]]
        roots = [Path(node.node["home"]) / "data" / SHARED for node in nodes]
        initial_environment = {
            **os.environ,
            "SCC_ENVIRONMENT": "test",
            "SCC_FOLDER_OPERATORS_ENABLED": "1",
            "SCC_OBSERVATION_INTERVAL_SECONDS": "1",
        }
        db = stack.enter_context(a18.private_database(args.pg_bin, directory, initial_environment))
        stack.callback(db.close)
        environment = dict(initial_environment)
        with db.engine.begin() as conn:
            config = Config(str(ROOT / "backend/alembic.ini"))
            config.attributes["connection"] = conn
            command.downgrade(config, "a180_device_agent")
            command.upgrade(config, "head")
            command.check(config)
        folder_id = uuid4()
        password = token_urlsafe(24)
        create_administrator(db, "admin", password)
        with db.session() as session:
            node = ManagedNode(
                display_name="Private VPS test copy",
                connection_ref="vps",
                syncthing_device_id=nodes[0].node["device_id"],
                api_status="ok",
                last_seen_at=SystemClock().now_utc(),
            )
            session.add(node)
            session.flush()
            session.add(
                Folder(
                    id=folder_id,
                    node_id=node.id,
                    syncthing_folder_id=SHARED,
                    label=SHARED,
                )
            )
            session.commit()
        info = roots[0].stat()
        environment.update(
            {
                "SCC_SESSION_SECRET": token_urlsafe(32),
                "SCC_FILE_ROOT": str(roots[0].parent),
                "SCC_FILE_TARGETS": json.dumps(
                    {
                        str(folder_id): {
                            "connection_ref": "vps",
                            "device_id": nodes[0].node["device_id"],
                            "syncthing_folder_id": SHARED,
                            "syncthing_path": str(roots[0]),
                            "directory": SHARED,
                            "directory_device": info.st_dev,
                            "directory_inode": info.st_ino,
                        }
                    }
                ),
            }
        )
        api = Api(environment)
        stack.callback(api.stop)
        # Reserve the API port ourselves so its exact Origin is known to both
        # protected routes and the browser listener before startup.
        port = a18.free_port()
        environment["SCC_ALLOWED_ORIGINS"] = json.dumps([f"http://127.0.0.1:{port}"])
        with override_api_port(port):
            api.start({"vps": connection(nodes[0])})
        assert api.url == f"http://127.0.0.1:{port}"
        exercise(api, db, mesh, nodes, roots, certificate(directory), stack, password)


@contextmanager
def override_api_port(port):
    """Reuse the accepted API process helper with the preselected test port."""
    original = socket.socket

    class Probe(original):
        def bind(self, addr):
            if addr == ("127.0.0.1", 0):
                return super().bind((addr[0], port))
            return super().bind(addr)

    socket.socket = Probe
    try:
        yield
    finally:
        socket.socket = original


if __name__ == "__main__":
    main()
