"""Two real packaged processes. No accounts, folders or network interfaces of the user."""

import json
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
from check_package import run, wait_for  # noqa: E402


def post(client, route, csrf, data=None):
    target = route if route.startswith("/") else "/setup/lan/" + route
    request = Request(
        client.origin + target,
        json.dumps(data or {}).encode(),
        {
            "X-SCC-Setup": client.key,
            "Origin": client.origin,
            "X-CSRF-Token": csrf,
            "Content-Type": "application/json",
        },
    )
    with client.http.open(request, timeout=10) as response:
        return response.read()


def check(package, work):
    home, remote = work / "center", work / "device"
    user = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with run(package, home) as (center, main):
        center.change("center")
        wait_for(lambda: center.stage("source"), main)
        center.change("source/managed")
        wait_for(lambda: center.stage("owner"), main)
        center.call("owner", body=user)
        center.call("lan/invite", body={}, expected=401)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        center.call("lan/invite", body={}, expected=403)
        post(center, "invite", csrf)
        code = json.loads(center.call("lan/status"))["codes"][0]
        print("Owner, CSRF, invitation OK", flush=True)
        with run(package, remote) as (device, proc):
            device.change("device")
            wait_for(lambda: device.stage("invitation"), proc)
            assert code in json.loads(device.call("lan/find", body={}))["codes"]
            device.call("lan/join", body={"code": code}, expected=204)
            wait_for(lambda: device.stage("source"), proc)
            device.change("source/managed")
            wait_for(
                lambda: (
                    json.loads(device.call())["stage"]
                    in {"invitation", "verify", "source", "failed"}
                ),
                proc,
            )
            current = json.loads(device.call())
            assert current["stage"] == "verify", (current["stage"], current["link_error"])
            proof = current["proof"]
            assert proof and proof == json.loads(center.call("lan/status"))["proof"]
            assert json.loads(center.call("/api/agents"))["total"] == 0
            device.call("lan/confirm", body={"proof": "wrong"}, expected=409)
            device.call("lan/confirm", body={"proof": proof}, expected=204)
            wait_for(lambda: json.loads(device.call())["link"] == "waiting", proc)
            assert json.loads(center.call("/api/agents"))["total"] == 0
            print("Discovery, TLS and device confirmation without authority OK", flush=True)
            post(center, "approve", csrf, {"proof": proof})
            wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
            listing = center.call("/api/agents")
            result = json.loads(listing)
            assert result["total"] == 1 and result["items"][0]["observation_fresh"]
            agent = result["items"][0]
            assert agent["status"] == "online" and agent["folders"] == []
            assert not json.loads(center.call("lan/status"))["expires"]
            record = json.loads((remote / "lan-device.json").read_bytes())
            key = ET.parse(remote / "local-sync/config.xml").findtext("gui/apikey")
            for value in (key, record["credential"]):
                for payload in [
                    device.call(),
                    center.call(),
                    center.call("lan/status"),
                    listing,
                    (home / "postgres.log").read_bytes(),
                ]:
                    assert value.encode() not in payload
            assert key not in json.dumps(record)
            print("One live observer, no implicit folder or leaked keys OK", flush=True)
        post(center, "disable", csrf)
        assert not json.loads(center.call("lan/status"))["listening"]
        post(center, "enable", csrf)

    # Recreate an interrupted registration response, then move the same center.
    record["pending"] = True
    assert record["submitted"]
    (remote / "lan-device.json").write_text(json.dumps(record), encoding="utf-8")
    old_port = int((home / "lan-port").read_text("ascii"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert port != old_port
    (home / "lan-port").write_text(str(port), encoding="ascii")
    with run(package, home) as (center, main):
        wait_for(lambda: center.stage("ready"), main)
        csrf = json.loads(center.call("/api/auth/login", body=user))["csrf_token"]
        with run(package, remote) as (device, proc):
            wait_for(lambda: json.loads(device.call())["link"] == "online", proc)
            after = json.loads((remote / "lan-device.json").read_bytes())
            assert not after["pending"] and after["pin"] == record["pin"]
            assert after["locator"] != record["locator"]
            assert after["agent_id"] == agent["agent_id"]
            assert json.loads(center.call("/api/agents"))["total"] == 1
            print("Center relocation, persistent trust and interrupted reply OK", flush=True)
            post(center, f"/api/agents/{agent['agent_id']}/revoke", csrf)
            wait_for(lambda: json.loads(device.call())["link"] == "denied", proc)
            device.change("lan/forget")
            wait_for(lambda: device.stage("invitation"), proc)
            assert not (remote / "lan-device.json").exists()
            device.call("lan/join", body={"code": after["locator"]}, expected=204)
            wait_for(lambda: device.stage("invitation"), proc)
            assert json.loads(device.call())["link_error"] == "unavailable"
            print("Restart, single enrollment, revocation and consumed invitation OK", flush=True)


def with_folder(package, home):
    # A disposable A27 profile that already contains one real Syncthing folder.
    sys.path[:0] = [str(package), str(package / "library"), str(package / "tls")]
    import local_syncthing as st

    binary = st.verified_binary(package)
    home.mkdir()
    profile = home / "local-sync"
    st.initialize(binary, profile, True)
    source = st.connection(binary, profile, None)
    directory = home / "fixture"
    directory.mkdir()
    config = profile / "config.xml"
    doc = ET.parse(config)
    root = doc.getroot()
    folder = deepcopy(root.find("defaults/folder"))
    folder.attrib.update(id="pair-fixture", label="Pairing test", path=str(directory))
    for member in folder.findall("device"):
        folder.remove(member)
    ET.SubElement(folder, "device", id=source.expected_device_id)
    root.append(folder)
    doc.write(config, encoding="utf-8")


@contextmanager
def untrusted_source(work, origin):
    """Use a separate TLS identity on loopback. Never allow a transfer or install trust."""
    from lan_transport import identity

    from agent.browser import PATH, BrowserServer

    class ProbeServer(BrowserServer):
        def handle_error(self, request, client_address):
            # Chromium aborts this untrusted handshake before issuing an HTTP request.
            if not isinstance(sys.exception(), ssl.SSLError):
                super().handle_error(request, client_address)

    home = work / "untrusted"
    home.mkdir()
    context, _ = identity(home)
    with ProbeServer(("127.0.0.1", 0), None, "", origin, context) as server:
        server.authority = f"127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield "https://" + server.authority + PATH
        finally:
            server.shutdown()
            thread.join()


def main():
    package = Path(sys.argv[1]).resolve()
    work = Path(tempfile.gettempdir()) / ("scc-pair-" + secrets.token_hex(10))
    work.mkdir()
    try:
        check(package, work)
        if "--browser" in sys.argv:
            with_folder(package, work / "browser-device")
            with (
                run(package, work / "browser-center") as (center, _),
                run(package, work / "browser-device"),
                untrusted_source(work, center.origin) as source,
            ):
                subprocess.run(
                    [
                        "node",
                        Path(__file__).with_name("check_pairing.cjs"),
                        work / "browser-center/session",
                        work / "browser-device/session",
                        source,
                    ],
                    timeout=190,
                    check=True,
                )
    finally:
        shutil.rmtree(work)


if __name__ == "__main__":
    main()
