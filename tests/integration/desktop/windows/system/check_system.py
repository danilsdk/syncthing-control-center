"""Run the Windows integration build only in a fresh SCC lab profile."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

HERE = Path(__file__).resolve().parent


def connect_device(center, device, wait_for):
    center.change("lan/invite")
    code = json.loads(center.call("/setup/lan/status"))["codes"][0]
    device.call("/setup/lan/join", {"code": code}, expected=204)
    wait_for(lambda: device.state()["stage"] == "source")
    device.change("source/managed")
    wait_for(lambda: device.state()["stage"] == "verify")
    proof = device.state()["proof"]
    assert proof and proof == json.loads(center.call("/setup/lan/status"))["proof"]
    device.call("/setup/lan/confirm", {"proof": proof}, expected=204)
    center.call("/setup/lan/approve", {"proof": proof}, expected=204)
    wait_for(lambda: (device.state().get("device_summary") or {}).get("fresh"))


def withdrawn_request(center, log, wait_for):
    (agent,) = json.loads(center.call("/api/agents"))["items"]
    fields = {"agent": agent["agent_id"]}
    ticket = json.loads(center.call("/setup/share/picker", fields))
    plan = json.loads(
        center.call("/setup/share/start", fields, extra={"X-SCC-Picker": ticket["id"]})
    )
    wait_for(lambda: "notification-request" in log.read_text("utf8"), 38)
    wait_for(lambda: "checked-again" in log.read_text("utf8"), 20)
    assert log.read_text("utf8").count("notification-request") == 1
    cancelled = json.loads(center.call("/setup/share/cancel", {"operation": plan["operation"]}))
    assert cancelled["phase"] == "cancelled" and not cancelled["outcomes"]
    (log.parent / "withdrawn").touch()


def file_request(center, operation, log, wait_for):
    from check_direct import direct

    pending = direct(center, "send", operation=operation)
    assert pending["phase"] == "prepared"
    token = pending["id"]
    assert direct(center, "confirm", id=token)["phase"] == "waiting"
    wait_for(lambda: "file-opened" in log.read_text("utf8"), 65)
    # Opening the matching section must not accept, reject or copy anything.
    assert direct(center, "status", copy=pending["copy"])["phase"] == "waiting"
    direct(center, "cancel", id=token)
    (log.parent / "withdrawn").touch()


def check(exe, kit, mode):
    sys.path.insert(0, str(HERE.parents[1] / "runtime"))
    from check_runtime import Native, descriptor, launch, prepare, run, wait_for

    root = Path(tempfile.gettempdir()).resolve() / ("scc-system-" + secrets.token_hex(12))
    root.mkdir()
    home = root / "profile"
    log = root / "result"
    owner = dict(login="demoowner", password=secrets.token_hex(24))
    (root / "lab").write_text(owner["password"], "ascii")
    (root / "Выбор 例.txt").write_bytes(b"demo for WebView2")
    (root / "Проверка 例.scc").write_bytes(b"not an update")
    contexts = ExitStack()
    process = launch(kit, home)
    try:
        channel = wait_for(lambda: Native(descriptor(home)).connect())
        if mode in {"center", "move"}:
            prepare(channel, owner)
            if mode == "move":
                receiver = contexts.enter_context(run(kit, root / "receiver"))
                wait_for(lambda: receiver.state()["stage"] == "choose")
                code = json.loads(receiver.call("/setup/transfer/code", {}))["code"]
                channel.call("/setup/transfer/send", {"retire": True, "code": code}, expected=202)
                wait_for(lambda: channel.state()["stage"] == "retired")
                assert not (home / "database/postmaster.pid").exists()
        elif mode == "file":
            sys.path.insert(0, str(HERE.parents[2] / "pairing"))
            from check_direct import pair

            hub = root / "hub"
            (hub / "share-demo").mkdir(parents=True)
            (home / "share-demo").mkdir()
            (hub / "import-demo").mkdir()
            (hub / "import-demo/Пример.txt").write_bytes(b"requires local consent")
            center = contexts.enter_context(run(kit, hub))
            wait_for(lambda: channel.state()["stage"] == "choose")
            operation = pair(center, channel, owner)
        else:
            wait_for(lambda: channel.state()["stage"] == "choose")
            channel.change("device")
            wait_for(lambda: channel.state()["stage"] == "invitation")
        if mode == "paired":
            hub = root / "hub"
            (hub / "share-demo").mkdir(parents=True)
            center = contexts.enter_context(run(kit, hub))
            prepare(center, owner)
            connect_device(center, channel, wait_for)
        initial = descriptor(home)
        args = [exe, kit, root, mode]
        with subprocess.Popen(args) as window:
            try:
                wait_for(
                    lambda: (
                        window.poll() is not None
                        or (log.exists() and "hidden" in log.read_text("utf8"))
                    ),
                    100,
                )
                assert window.poll() is None
                assert descriptor(home) == initial
                if mode == "paired":
                    withdrawn_request(center, log, wait_for)
                elif mode == "file":
                    file_request(center, operation, log, wait_for)
                else:
                    subprocess.run(args, timeout=12, check=True)
                assert window.wait(135) == 0
            finally:
                if window.poll() is None:
                    window.terminate()
                    window.wait(12)
        assert process.wait(40) == 0
        if mode in {"paired", "file"}:
            assert "stale-notification" in log.read_text("utf8")
            assert log.read_text("utf8").count("notification-request") == 1
        if mode == "file":
            assert not (home / "share-demo/Пример.txt").exists()
            assert not (hub / "share-demo/Пример.txt").exists()
        if mode == "paired":
            (agent,) = json.loads(center.call("/api/agents"))["items"]
            assert not agent["folders"] and not any((hub / "share-demo").iterdir())
        assert not (home / "database/postmaster.pid").exists()
        assert not (home / "desktop.json").exists()
        assert not list(root.rglob("*.part"))
        assert not (root / "browser-attempt").exists()
        assert not list((home / "lab-startup").glob("*.lnk"))
        if mode == "move":
            data = (root / "Перенос 例.sccmove").read_bytes()
            assert data == (home / "outgoing.sccmove").read_bytes()
            try:
                subprocess.run([exe, kit, root, "receive"], timeout=155, check=True)
            finally:
                # The second window took over the receiver's native channel.
                receiver.cookies.clear()
                receiver.csrf = ""
                receiver.connect()
                wait_for(lambda: receiver.state()["operation"] != "transferring")
                if receiver.state()["stage"] == "ready":
                    receiver.login(owner)
            assert "received-in-wizard" in log.read_text("utf8")
            assert receiver.state()["operation"] == "received"
            assert receiver.state()["stage"] == "ready"
            assert not (root / "receiver/incoming.sccmove").exists()
            assert (root / "receiver/received").read_bytes() == hashlib.sha256(data).digest()
            receiver.call("/health/ready")
            print("Transfer opened on fresh receiver, login confirmed")
        elif mode == "center":
            assert (root / "Отчёт 例.txt").read_text("utf8").startswith("Диагностика SCC\n")
            assert (root / "Обмен 例.txt").read_bytes() == b"demo for WebView2"
            assert not (root / "Отмена.txt").exists()
            assert "same-build-after-rejection" in log.read_text("utf8")
        else:
            assert not (home / "database").exists()
    finally:
        if log.exists():
            print(mode, log.read_text("utf8"), flush=True)
        if process.poll() is None:
            try:
                current = Native(descriptor(home)).connect()
                if current.state()["stage"] == "ready":
                    current.login(owner)
                current.change("stop")
                process.wait(90)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(10)
        # Forward the original error if shutdown also fails.
        contexts.__exit__(*sys.exc_info())
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            for attempt in range(120):
                try:
                    shutil.rmtree(root)
                    break
                except PermissionError:
                    if attempt == 119:
                        raise
                    time.sleep(0.25)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows x64 required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("system_lab", type=Path)
    parser.add_argument("kit", type=Path)
    modes = ("center", "device", "paired", "file", "move")
    parser.add_argument("--mode", choices=modes)
    options = parser.parse_args()
    for scenario in [options.mode] if options.mode else modes:
        check(options.system_lab.resolve(strict=True), options.kit.resolve(strict=True), scenario)
