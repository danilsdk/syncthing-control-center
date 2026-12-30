"""Exercise the local picker contract, disk, Syncthing and PostgreSQL on two fresh profiles."""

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
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARING = HERE.parents[2] / "e2e/ui/sharing"
sys.path[:0] = [str(SHARING), str(HERE.parent / "runtime")]


def check(kit, work, expiry=False):
    from check_panel import center_picker, disconnected_device, local_route
    from check_runtime import run, wait_for

    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        profile.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        share = profile / "share-demo"
        share.mkdir()
        (share / f"{profile.name}.txt").write_bytes(b"fixture")
    (home / "share-second").mkdir()
    owner = {"login": "admin", "password": secrets.token_urlsafe(27)}
    with center_picker(kit, home), disconnected_device(kit, remote):
        subprocess.run(
            ["node", SHARING / "panel.cjs", home / "session", remote / "session"],
            input=json.dumps(owner).encode(),
            timeout=315,
            check=True,
        )
    (binding,) = json.loads((home / "center-control.json").read_bytes())["grants"].values()
    local_route(home, remote, binding["target"]["device_id"])
    local_route(remote, home, binding["source"]["device_id"])
    copy = binding["copy"]
    chosen = home / "import-demo" / "test-import.txt"
    chosen.parent.mkdir()
    left = home / "share-demo" / chosen.name
    right = remote / "share-demo" / chosen.name
    endpoint = "/_desktop/import/"

    def request(action, expected=200, **extra):
        raw = center.call(endpoint + action, dict(copy=copy, **extra), expected=expected)
        assert str(home).encode() not in raw and b"import-demo" not in raw
        return json.loads(raw)

    def publish(ticket, expected=200):
        return request("publish", expected, id=ticket["id"], confirm_write=True)

    def history():
        return [
            row
            for row in json.loads(center.call(f"/api/direct-files/{copy}/history"))["items"]
            if row["filename"] == chosen.name
        ]

    def verified(data):
        if not right.exists() or right.read_bytes() != data:
            return None
        for item in history():
            if item["ended_at"] or item["sha256"] != hashlib.sha256(data).hexdigest():
                continue
            if len(item["recipients"]) == 2 and all(
                (r["content_check"] or {}).get("current")
                and r["content_check"]["result"] == "match"
                for r in item["recipients"]
            ):
                return item["id"]
        return None

    with run(kit, home) as center:
        wait_for(lambda: center.state()["stage"] == "ready")
        center.login(owner)
        with run(kit, remote) as device:
            wait_for(lambda: device.state()["link"] == "online")
            for headers in ({"X-CSRF-Token": ""}, {"Origin": "http://localhost.invalid"}):
                center.call(endpoint + "pick", {"copy": copy}, extra=headers, expected=403)
            center.call(endpoint + "pick", {"copy": copy}, auth=False, expected=403)
            assert request("status")["last"] is None
            assert request("pick")["state"] == "cancelled"
            request("pick", 422, path="foreign.txt")
            chosen.write_bytes(b"first!")
            before_logout = request("pick")
            center.call("/api/auth/logout", {}, expected=204)
            center.login(owner)
            publish(before_logout, 409)
            assert not left.exists()
            if expiry:
                expired = request("pick")
                time.sleep(expired["expires_in"] + 1)
                assert publish(expired, 409)["detail"] == "selection_expired"
                assert not left.exists() and not history()
                print("Expired after 120 seconds without changing the clock, no file")
            selection = request("pick")
            assert selection["local_device"] == binding["source"]["device_id"]
            assert selection["peer_device"] == binding["target"]["device_id"]
            request("publish", 403, id=selection["id"], confirm_write=False)
            assert request("cancel", id=selection["id"])["state"] == "cancelled"
            publish(selection, 409)
            stale = request("pick")
            chosen.write_bytes(b"second")
            publish(stale, 409)
            assert not left.exists() and not history()
            print("Denied wrong origin, no grant, no CSRF, path, cancellation and substitution")

            chosen.write_bytes(b"first!")
            ticket = request("pick")
            # Discard the response. Recover by reading status, never retry a write.
            publish(ticket)
            receipt = request("status")["last"]
            assert receipt["id"] == ticket["id"] and receipt["state"] == "published"
            assert receipt["observation"] == "pending" and receipt["verified"] is False
            assert left.read_bytes() == chosen.read_bytes()
            assert receipt["sha256"] == hashlib.sha256(left.read_bytes()).hexdigest()
            assert not list(left.parent.glob(".syncthing.*.tmp"))
            publish(ticket, 409)
            assert request("pick", 409)["detail"] == "file_exists"
            first = wait_for(lambda: verified(b"first!"), 120)
            status = request("status")
            assert status["last"] == receipt
            assert status["progress"] == {
                "local": "current",
                "observation": "observed",
                "version": first,
                "independent": True,
            }, status["progress"]
            print("One publication, status after discarded reply, name conflict and two copies OK")

            # A local user edits the file outside SCC. The first receipt is not
            # evidence for the next version, even though its size is unchanged.
            left.write_bytes(b"second")
            status = request("status")
            assert status["last"] == receipt
            assert status["progress"] == {
                "local": "changed",
                "observation": "unavailable",
                "independent": False,
            }
            second = wait_for(lambda: verified(b"second"), 120)
            assert first != second and left.read_bytes() == right.read_bytes() == b"second"
            assert any(row["id"] == first and row["ended_at"] for row in history())
            chosen = chosen.rename(chosen.with_name("excluded.txt"))
            (left.parent / ".stignore").write_bytes(b"excluded.txt\n")
            ignored = request("pick")
            assert ignored["ignore_rules"]
            publish(ignored)
            assert (left.parent / chosen.name).read_bytes() == chosen.read_bytes()
            status = request("status")
            assert status["last"]["id"] == ignored["id"]
            assert not status["progress"]["independent"]
            assert not (right.parent / chosen.name).exists()
            print("Ignored file published locally, no independent confirmation")
            chosen = chosen.rename(chosen.with_name("after-revocation.txt"))
            stale = request("pick")
            center.call("/setup/share/stop-control", {"operation": binding["operation"]})
            publish(stale, 409)
            request("pick", 409)
            assert not (left.parent / chosen.name).exists()
            print("Different six-byte versions, history and revocation before write OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--expiry", action="store_true")
    args = parser.parse_args()
    kit = args.kit.resolve(strict=True)
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-import-" + secrets.token_hex(12))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(kit, work, args.expiry)
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)
