"""A28 real paired applications. Only temporary profiles, loopback and demo files."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "desktop/runtime"))
from check_runtime import Native, prepare, run, wait_for  # noqa: E402


def share(client, action="status", **data):
    extra = {}
    if action in ("start", "choose"):
        picker = json.loads(client.call("/setup/share/picker", data))
        extra["X-SCC-Picker"] = picker["id"]
    return json.loads(client.call("/setup/share/" + action, data or None, extra=extra))


def pair(center, device, owner):
    prepare(center, owner)
    center.change("lan/invite")
    code = json.loads(center.call("/setup/lan/status"))["codes"][0]
    device.change("device")
    wait_for(lambda: device.state()["stage"] == "invitation")
    assert code in json.loads(device.call("/setup/lan/find", {}))["codes"]
    device.call("/setup/lan/join", {"code": code}, expected=204)
    wait_for(lambda: device.state()["stage"] == "source")
    device.change("source/managed")
    wait_for(lambda: device.state()["stage"] == "verify")
    proof = device.state()["proof"]
    assert proof and proof == json.loads(center.call("/setup/lan/status"))["proof"]
    center.call("/setup/lan/approve", {"proof": proof}, expected=204)
    device.call("/setup/lan/confirm", {"proof": proof}, expected=204)
    wait_for(lambda: device.state()["link"] == "online")
    (agent,) = json.loads(center.call("/api/agents"))["items"]
    assert agent["observation_fresh"]
    center.call("/_desktop/peer/list", {"operation": str(uuid4())}, expected=409)
    print("Paired on loopback. Observation alone cannot open a transfer.", flush=True)
    job = share(center, "start", agent=agent["agent_id"], control=True)
    op = job["operation"]
    wait_for(lambda: share(device)["phase"] == "offered")
    choice = share(device, "choose", operation=op)
    share(device, "allow", operation=op, choice=choice["choice"], control=True)
    wait_for(lambda: share(center)["phase"] == "review")
    result = share(center, "apply", operation=op, confirmation=share(center)["confirmation"])
    assert result["phase"] == "verified", result["phase"]
    wait_for(lambda: any(i["active"] for i in share(device)["controls"]))
    print("New two-party folder and inventory consent OK", flush=True)
    return op


def direct(client, action, expected=200, **fields):
    raw = client.call("/_desktop/peer/" + action, fields, expected=expected)
    for name in (b'"ticket"', b'"certificate"', b'"credential"', b'"path"', b'"port"'):
        assert name not in raw
    return json.loads(raw)


def browser(center, device, work):
    def window(client):
        return dict(origin=client.origin, cookies=client.cookies)

    payload = dict(center=window(center), device=window(device))
    subprocess.run(
        ["node", HERE / "check_direct.cjs"],
        cwd=work,
        input=json.dumps(payload).encode(),
        timeout=200,
        check=True,
    )


def build_lab(work, package):
    """Keep the Windows window suite and the distribution unchanged."""
    windows = work / "deploy/windows"
    target = work / "tests/integration/desktop/windows/window"
    target.mkdir(parents=True)
    shutil.copytree(HERE.parents[2] / "deploy/windows", windows)
    shutil.copyfile(HERE / "Lab.cs", target / "Lab.cs")
    host = work / "host"
    subprocess.run(
        [
            shutil.which("pwsh.exe") or "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            windows / "build-app.ps1",
            "-Lab",
            "-Output",
            host,
            "-WebViewPackage",
            package.resolve(strict=True),
        ],
        check=True,
        timeout=90,
    )
    return host / "SCC.exe"


def windows(kit, work, host, center, device, owner):
    marker = work / "lab"
    marker.touch(exist_ok=False)
    try:
        with subprocess.Popen([host, kit, work, "device"], stdin=subprocess.DEVNULL) as peer:
            try:
                result = subprocess.run(
                    [host, kit, work, "center"],
                    input=owner["password"].encode("ascii"),
                    timeout=185,
                )
                assert result.returncode == 0
                assert peer.wait(timeout=45) == 0
            finally:
                if peer.poll() is None:
                    peer.terminate()
                    peer.wait(timeout=15)
        for role in ("center", "device"):
            assert (work / f"{role}.steps").read_text().splitlines()[-1] == "passed"
        print("WebView2: actual owner and device windows, HTTPS both ways, fresh inventory OK")
    except Exception:
        for steps in work.glob("*.steps"):
            print(steps.name, steps.read_text().splitlines()[-3:], flush=True)
        raise
    finally:
        marker.unlink()
        for client in (center, device):
            client.cookies.update(Native(client.record).connect().cookies)
        center.login(owner)


def check(kit, work, ui, host):
    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        profile.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        (profile / "share-demo").mkdir()
    (home / "import-demo").mkdir()
    (home / "download-demo").mkdir()
    source = home / "import-demo/Пример.txt"
    source.write_bytes(b"one-time transfer\n" * 42000)
    destination = remote / "share-demo" / source.name
    saved = home / "download-demo" / source.name
    owner = dict(login="owner", password=secrets.token_urlsafe(27))

    with run(kit, home) as center, run(kit, remote) as device:
        op = pair(center, device, owner)

        def available():
            try:
                return direct(center, "list", operation=op)
            except AssertionError as error:
                if error.args == (("/_desktop/peer/list", 409, 200),):
                    return None
                raise

        info = wait_for(available)
        assert not info["read"] and not info["write"] and not info["verified"]
        copy = info["copy"]
        assert direct(center, "list", copy=copy)["operation"] == op
        assert direct(center, "status", copy=copy) is None
        direct(center, "list", expected=409, copy=str(uuid4()))
        direct(center, "list", expected=409, copy=copy, operation=op)
        direct(center, "send", expected=409, copy=copy)
        center.call(
            "/_desktop/peer/send", {"operation": op}, extra={"X-CSRF-Token": ""}, expected=403
        )
        direct(center, "send", expected=409, operation=op, path="foreign")
        direct(device, "send", expected=409, operation=op)
        print("Owner, CSRF, fixed request and chooser OK", flush=True)
        if ui or host:
            if host:
                windows(kit, work, host, center, device, owner)
            else:
                browser(center, device, work)
            assert saved.read_bytes() == destination.read_bytes() == source.read_bytes()
            return

        def ask(action, **fields):
            selected = direct(center, action, operation=op, **fields)
            assert selected["phase"] == "prepared"
            assert not share(device)["direct"]
            token = selected["id"]
            assert direct(center, "confirm", id=token)["phase"] == "waiting"
            wait_for(lambda: (share(device)["direct"] or {}).get("id") == token, 55)
            assert share(center)["direct"]["phase"] == "waiting"
            assert direct(center, "status", copy=copy)["id"] == token
            assert direct(center, "status", copy=str(uuid4())) is None
            return token, share(device)["direct"]["choice"]

        token, choice_id = ask("send")
        direct(device, "allow", expected=409, id=uuid4().hex)
        direct(device, "allow", expected=409, id=token, choice=uuid4().hex)
        direct(device, "deny", id=token, choice=choice_id)
        assert share(center)["direct"]["phase"] == "decline"
        assert not destination.exists()
        direct(center, "cancel", id=token)
        print("Refusal leaves observation and files intact", flush=True)
        token, choice_id = ask("send")
        assert direct(device, "allow", id=token, choice=choice_id)["phase"] == "written"
        assert destination.read_bytes() == source.read_bytes()
        assert share(center)["direct"]["phase"] == "written"
        assert direct(center, "status", copy=copy)["phase"] == "written"
        assert not share(center)["direct"]["verified"]
        direct(device, "allow", expected=409, id=token, choice=choice_id)
        direct(center, "cancel", id=token)
        print("HTTPS outbound pull and device readback OK. Replay refused.", flush=True)

        def observed():
            listing = available()
            return listing and next(
                (v for v in listing["files"] if v["filename"] == source.name), None
            )

        version = wait_for(observed)
        assert version["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        choice = dict(filename=version["filename"], sha256=version["sha256"])
        direct(center, "fetch", expected=409, operation=op, filename=source.name, sha256="0" * 64)
        token, choice_id = ask("fetch", **choice)
        assert direct(device, "allow", id=token, choice=choice_id)["phase"] == "saved"
        assert saved.read_bytes() == destination.read_bytes() == source.read_bytes()
        assert share(center)["direct"]["phase"] == "saved"
        direct(center, "cancel", id=token)
        assert (
            direct(center, "fetch", expected=409, operation=op, **choice)["detail"] == "file_exists"
        )
        print("HTTPS upload from device, checksum and no replacement OK", flush=True)

        other = source.with_name("next.txt")
        source.rename(other)
        token, choice_id = ask("send")
        previous = other.read_bytes()
        other.write_bytes(b"changed after preview\n")
        direct(device, "allow", expected=409, id=token, choice=choice_id)
        assert share(center)["direct"]["phase"] == "failed"
        assert not (destination.parent / other.name).exists()
        direct(center, "cancel", id=token)
        other.write_bytes(previous)
        print("Changed source after preview refused", flush=True)

        token, choice_id = ask("send")
        direct(center, "cancel", id=token)
        direct(device, "allow", expected=409, id=token, choice=choice_id)
        wait_for(lambda: not share(device)["direct"])
        assert not (destination.parent / other.name).exists()
        print("Centre cancellation blocks a stale approval", flush=True)

        token, choice_id = ask("send")
        share(device, "stop-control", operation=op)
        direct(device, "allow", expected=409, id=token, choice=choice_id)
        assert not (destination.parent / other.name).exists()
        assert device.state()["link"] == "online"
        print("Local revocation after offer prevents write. Observer remains online.", flush=True)
    assert not (work / "browser-attempt").exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--browser", action="store_true")
    mode.add_argument("--windows-lab", type=Path)
    mode.add_argument("--webview-package", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Assertions required")
    root = Path(tempfile.gettempdir()).resolve() / ("scc-peer-test-" + uuid4().hex)
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        host = build_lab(root, args.webview_package) if args.webview_package else args.windows_lab
        check(args.kit.resolve(strict=True), root, args.browser, host)
        assert not (root / "browser-attempt").exists()
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)
