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
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SHARING = HERE.parents[1] / "sharing"
sys.path[:0] = [str(SHARING), str(HERE.parents[3] / "integration/desktop/runtime")]


def check(
    kit, work, windows_exe=None, with_import=False, close_during_delivery=False, native_picker=False
):
    import check_runtime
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
                    timeout=220 if stage in ("import", "pending") else 90,
                    check=True,
                )
                last = "pending" if stage == "pending" else "verified"
                assert (work / "steps").read_text().splitlines()[-1] == f"{stage} {last}"
                if native_picker and stage in ("import", "pending"):
                    assert (work / "native-results").read_text("ascii").splitlines() == [
                        "cancelled",
                        "selected",
                        "selected",
                    ]
                    print("Windows dialog cancellation and two native selections OK")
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

    with ExitStack() as processes:
        if native_picker:
            (work / "native-picker").touch(exist_ok=False)
            # Only the test center uses the dialog driver. Keep the receiver,
            # browser blocker and --isolated-profile settings unchanged.
            hook = HERE / "windows_dialog.py"
            probe = (
                "import runpy\nfrom pathlib import Path\n"
                f"runpy.run_path({str(hook)!r})['install']("
                f"Path({str(kit)!r}), Path({str(home)!r}))\n"
            )
            with patch.object(check_runtime, "PROBE", probe + check_runtime.PROBE):
                center = processes.enter_context(run(kit, home))
        else:
            center = processes.enter_context(run(kit, home))
        wait_for(lambda: center.state()["stage"] == "ready")
        center.login(owner)
        if with_import:
            (home / "import-demo").mkdir()
            (home / "import-demo" / name).write_bytes(b"first!")
        if close_during_delivery:
            # Keep the receiver stopped through the first window's entire lifetime.
            panel("00000000-0000-0000-0000-000000000000", "pending")
            assert left.read_bytes() == b"first!" and not right.exists()

            def receipt():
                raw = center.call("/_desktop/import/status", {"copy": binding["copy"]})
                return json.loads(raw)["last"]

            initial = receipt()
            assert initial["state"] == "published" and initial["verified"] is False
            assert initial["sha256"] == hashlib.sha256(left.read_bytes()).hexdigest()
            before = left.stat()
        with run(kit, remote) as device:
            wait_for(lambda: device.state()["link"] == "online")
            if close_during_delivery:
                first = wait_for(lambda: matched(b"first!"), 120)
                panel(first, "resume")
                assert receipt() == initial and len(history()) == 1
                assert os.path.samestat(before, left.stat()) and left.read_bytes() == b"first!"
                print("Closed before delivery, reopened with same receipt and one version OK")
                return
            if with_import:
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
    parser.add_argument(
        "--close-during-delivery", action="store_true", help="Reopen after deferred delivery"
    )
    parser.add_argument(
        "--native-picker",
        action="store_true",
        help="Drive the real Windows common dialog on a private desktop",
    )
    args = parser.parse_args()
    if args.native_picker and not args.with_import:
        parser.error("--native-picker needs --with-import")
    if args.close_during_delivery and not args.with_import:
        parser.error("--close-during-delivery needs --with-import")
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
            args.close_during_delivery,
            args.native_picker,
        )
    except Exception:
        if (work / "steps").is_file():
            print("WebView2 steps", (work / "steps").read_text().splitlines())
        raise
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
            shutil.rmtree(work)
