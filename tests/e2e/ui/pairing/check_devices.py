"""Pair two isolated profiles from the Devices screen of a full local kit."""

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tests/integration/pairing"))
from check_pairing import run, with_folder  # noqa: E402


def check(package, work):
    center = work / "center"
    device = work / "device"
    with_folder(package, device)
    with run(package, center), run(package, device):
        subprocess.run(
            [
                "node",
                Path(__file__).with_name("devices.cjs"),
                center / "session",
                device / "session",
            ],
            timeout=200,
            check=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    work = Path(tempfile.gettempdir()) / ("scc-devices-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.package.resolve(), work)
    finally:
        shutil.rmtree(work)
