"""Full packaged B23 flow with a disposable center and a fault-injected local device."""

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "integration/folder_consent"))
from check_share import disconnected_device, run  # noqa: E402


def check(kit, work):
    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        folder = profile / "share-demo"
        folder.mkdir(parents=True, mode=0o777 if os.name == "nt" else 0o700)
        (folder / f"{profile.name}.txt").write_bytes(b"fixture")
    with run(kit, home), disconnected_device(kit, remote):
        subprocess.run(
            ["node", HERE / "panel.cjs", home / "session", remote / "session"],
            timeout=255,
            check=True,
        )


if __name__ == "__main__":
    work = Path(tempfile.gettempdir()).resolve() / ("scc-consent-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(Path(sys.argv[1]).resolve(strict=True), work)
    finally:
        shutil.rmtree(work)
