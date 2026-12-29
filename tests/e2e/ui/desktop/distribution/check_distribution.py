"""Use A42's real center with a disposable profile and a simulated save dialog."""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "integration/desktop/runtime"))


def check(kit, work):
    from check_runtime import prepare, run

    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    with run(kit, work / "center") as client:
        prepare(client, owner)
        settings = {
            "origin": client.origin,
            "window": client.cookies["scc_window"],
            "owner": owner,
        }
        subprocess.run(
            ["node", HERE / "distribution.cjs"],
            cwd=work,
            input=json.dumps(settings).encode(),
            timeout=100,
            check=True,
        )
        assert not (work / "browser-attempt").exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    kit = parser.parse_args().kit.resolve(strict=True)
    work = Path(tempfile.gettempdir()).resolve() / (
        "scc-distribution-" + secrets.token_hex(12)
    )
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(kit, work)
    finally:
        if not any(work.rglob("postmaster.pid")) and not any(
            work.rglob("desktop.json")
        ):
            shutil.rmtree(work)
