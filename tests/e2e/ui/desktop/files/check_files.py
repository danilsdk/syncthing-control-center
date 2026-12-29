"""Compare the desktop delivery panel with real files in two disposable profiles."""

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

HERE = Path(__file__).resolve().parent
SHARING = HERE.parents[1] / "sharing"
sys.path[:0] = [str(SHARING), str(HERE.parents[3] / "integration/desktop/runtime")]


def check(kit, work, windows_exe=None, with_import=False):
    from check_panel import center_picker, disconnected_device, local_route
    from check_runtime import Native, run, wait_for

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
    base = "/api/direct-files/" + binding["copy"]
    name = "desktop-check.txt"
    left = home / "share-demo" / name
    right = remote / "share-demo" / name

    def history():
        return [
            item
            for item in json.loads(center.call(base + "/history"))["items"]
            if item["filename"] == name
        ]

    def matched(data):
        if not right.exists() or right.read_bytes() != data:
            return None
        digest = hashlib.sha256(data).hexdigest()
        for item in history():
            if item["ended_at"] is not None or item["sha256"] != digest:
                continue
            if len(item["recipients"]) == 2 and all(
                (r["content_check"] or {}).get("current")
                and r["content_check"]["result"] == "match"
                for r in item["recipients"]
            ):
                return item["id"]
        return None

    def panel(version, stage):
        if windows_exe:
            data = "\n".join((owner["password"], binding["copy"], version))
            marker = work / "lab"
            marker.touch(exist_ok=False)
            try:
                subprocess.run(
                    [windows_exe, kit, work, stage],
                    input=data.encode(),
                    timeout=220 if stage == "import" else 90,
                    check=True,
                )
                assert (work / "steps").read_text().splitlines()[-1] == f"{stage} verified"
                print("WebView2 OK", stage)
            finally:
                marker.unlink()
                # The real host took the single window grant. Bind again before
                # checking server history or stopping the disposable core.
                rebound = Native(center.record).connect()
                center.cookies.update(rebound.cookies)
                center.call("/api/auth/me")
            return
        payload = {
            "origin": center.origin,
            "window": center.cookies["scc_window"],
            "owner": owner,
            "folder": binding["copy"],
            "version": version,
            "stage": stage,
        }
        subprocess.run(
            ["node", HERE / "files.cjs"], input=json.dumps(payload).encode(), timeout=70, check=True
        )

    with run(kit, home) as center:
        wait_for(lambda: center.state()["stage"] == "ready")
        center.login(owner)
        with run(kit, remote) as device:
            wait_for(lambda: device.state()["link"] == "online")
            if with_import:
                (home / "import-demo").mkdir()
                (home / "import-demo" / name).write_bytes(b"first!")
                panel("00000000-0000-0000-0000-000000000000", "import")
                assert left.read_bytes() == b"first!"
            else:
                left.write_bytes(b"first!")
            first = wait_for(lambda: matched(b"first!"), 120)
            if not with_import:
                panel(first, "matched")
            left.write_bytes(b"second")
            second = wait_for(lambda: matched(b"second"), 120)
            assert second != first and left.read_bytes() == right.read_bytes() == b"second"
            assert any(row["id"] == first and row["ended_at"] for row in history())
            panel(first, "archive")
            panel(second, "changed")
        wait_for(
            lambda: any(
                row["device_id"] == binding["target"]["device_id"] and row["status"] == "offline"
                for row in json.loads(center.call("/api/agents"))["items"]
            ),
            115,
        )
        panel(second, "offline")
        assert len(history()) == 2
        print("Two six-byte versions, file contents, history and offline recipient OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument(
        "--windows-exe", type=Path, help="WebView2 lab built with this test's Lab.cs"
    )
    parser.add_argument(
        "--with-import", action="store_true", help="Exercise A46 with a fixed lab selection"
    )
    args = parser.parse_args()
    if args.with_import and not args.windows_exe:
        parser.error("--with-import needs the WebView2 lab")
    kit = args.kit.resolve(strict=True)
    if args.windows_exe and os.name != "nt":
        parser.error("--windows-exe requires Windows")
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-files-" + secrets.token_hex(12))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(
            kit,
            work,
            args.windows_exe.resolve(strict=True) if args.windows_exe else None,
            args.with_import,
        )
    except Exception:
        if (work / "steps").is_file():
            print("WebView2 steps", (work / "steps").read_text().splitlines())
        raise
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)
