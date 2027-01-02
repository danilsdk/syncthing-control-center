"""An isolated handover must release the native menu only after its receipt."""

import hashlib
import json
import secrets
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "runtime"), str(HERE.parents[1] / "maintenance/recovery")]
from check_runtime import prepare, run, wait_for  # noqa: E402
from lab import temporary  # noqa: E402


def observe(client):
    """Sample both routes, bracketing the probe in case the operation completes."""
    startup = json.loads(client.call("/_desktop/context"))
    menu = json.loads(client.call("/_desktop/status"))
    assert not (menu["stage"] == "ready" and menu["operation"] is not None)
    if menu["operation"] == "transferring":
        assert startup["stage"] == menu["stage"] == "transferring"
    return startup, menu


def exercise(kit, work):
    owner = {"login": "owner", "password": secrets.token_hex(24)}
    home = work / "receiver"
    source = work / "source"
    with run(kit, home) as receiver:
        wait_for(lambda: receiver.state()["stage"] == "choose")
        code = json.loads(receiver.call("/setup/transfer/code", {}))["code"]
        with run(kit, source) as sender:
            prepare(sender, owner)
            sender.call("/setup/transfer/send", {"retire": True, "code": code}, expected=202)
            wait_for(lambda: sender.state()["stage"] == "retired")
            assert not (source / "database/postmaster.pid").exists()
            payload = sender.call("/setup/transfer/download", b"")
            assert payload == (source / "outgoing.sccmove").read_bytes()
        receiver.call(
            "/setup/transfer/receive", payload, extra={"X-SCC-Receive": "confirm"}, expected=202
        )
        try:
            receiver.call("/setup/stop", {}, expected=409)
            samples = 0
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                startup, menu = observe(receiver)
                state = receiver.state()
                if state["operation"] == "received":
                    break
                assert state["operation"] == "transferring" and "stop" not in state["actions"]
                assert startup["stage"] == menu["stage"] == "transferring"
                samples += 1
                time.sleep(0.05)
            else:
                raise TimeoutError("Missing transfer receipt")
            assert samples > 0
        finally:
            wait_for(lambda: receiver.state()["operation"] != "transferring")
            if receiver.state()["stage"] == "ready":
                receiver.login(owner)
        startup, menu = observe(receiver)
        assert startup["stage"] == menu["stage"] == "ready" and menu["operation"] is None
        assert (home / "received").read_bytes() == hashlib.sha256(payload).digest()
        assert not (home / "incoming.sccmove").exists()
        receiver.call("/health/ready")
        print("Transfer, blocked stop, receipt and released menu OK, active probes", samples)
    with run(kit, source) as retired:
        wait_for(lambda: retired.state()["stage"] == "retired")
        assert not (source / "database/postmaster.pid").exists()
        assert retired.call("/setup/transfer/download", b"") == payload
        print("Sender still retired after restart, identical protected file OK")


if __name__ == "__main__":
    with temporary() as workspace:
        exercise(Path(sys.argv[1]).resolve(strict=True), workspace)
