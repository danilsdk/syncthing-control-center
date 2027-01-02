"""Exercise B32 in WebView2 against a paired A28 device with real system dialogs."""

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "integration/pairing"))
import check_direct as paired  # noqa: E402
import check_runtime as runtime  # noqa: E402
import check_save_picker as picker  # noqa: E402


def windows(root, kit, center_host, device_host, password, copy):
    (root / "lab").touch(exist_ok=False)
    payload = "\n".join((password, copy, str(uuid4()))).encode("ascii")
    with subprocess.Popen([device_host, kit, root, "device"], stdin=subprocess.DEVNULL) as other:
        try:
            subprocess.run([center_host, kit, root, "peer"], input=payload, timeout=220, check=True)
            assert other.wait(timeout=45) == 0
            assert (root / "device.steps").read_text().splitlines()[-1] == "passed"
            assert (root / "steps").read_text().splitlines()[-1] == "peer passed"
        except Exception:
            for name in ("steps", "device.steps", "native-results"):
                if (root / name).is_file():
                    print(name, (root / name).read_text().splitlines()[-4:], flush=True)
            raise
        finally:
            if other.poll() is None:
                other.terminate()
                other.wait(timeout=15)


def check(kit, work, center_host, webview):
    device_host = paired.build_lab(work, webview)
    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        (profile / "share-demo").mkdir(parents=True)
    (home / "import-demo").mkdir()
    (home / "download-demo").mkdir()
    source = home / "import-demo/Пример.txt"
    source.write_bytes(b"one-time transfer\n" * 42000)
    destination = remote / "share-demo" / source.name
    saved = home / "download-demo" / source.name
    owner = dict(login="admin", password=secrets.token_urlsafe(27))

    (work / "native-picker").touch(exist_ok=False)
    hook = HERE / "peer_dialogs.py"
    probe = (
        "import runpy\nfrom pathlib import Path\n"
        f"runpy.run_path({str(hook)!r})['install']("
        f"Path({str(kit)!r}),Path({str(home)!r}),Path({picker.__file__!r}))\n"
    )
    with ExitStack() as stack:
        with patch.object(runtime, "PROBE", probe + runtime.PROBE):
            center = stack.enter_context(runtime.run(kit, home))
        device = stack.enter_context(runtime.run(kit, remote))
        op = paired.pair(center, device, owner)

        def lookup():
            try:
                return paired.direct(center, "list", operation=op)["copy"]
            except AssertionError as error:
                if error.args != (("/_desktop/peer/list", 409, 200),):
                    raise
                return None

        copy = runtime.wait_for(lookup)
        try:
            windows(work, kit, center_host, device_host, owner["password"], copy)
        finally:
            for client in (center, device):
                client.cookies.update(runtime.Native(client.record).connect().cookies)
            center.login(owner)
        assert (work / "native-results").read_text().splitlines() == [
            "opened",
            "cancelled",
            "selected",
        ]
        assert list(saved.parent.iterdir()) == [saved]
        assert saved.read_bytes() == destination.read_bytes() == source.read_bytes()
    assert not (work / "browser-attempt").exists()
    print("WebView2 files, both dialogs, cancel, HTTPS, readback and restored receipt OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--windows-exe", type=Path, required=True)
    parser.add_argument("--webview-package", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt":
        parser.error("Windows with assertions required")
    root = Path(tempfile.gettempdir()).resolve() / ("scc-peer-test-" + uuid4().hex)
    root.mkdir()
    try:
        check(
            args.kit.resolve(strict=True),
            root,
            args.windows_exe.resolve(strict=True),
            args.webview_package.resolve(strict=True),
        )
    finally:
        if not any(root.rglob("postmaster.pid")) and not any(root.rglob("desktop.json")):
            shutil.rmtree(root)
