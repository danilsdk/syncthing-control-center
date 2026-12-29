"""Playwright on the unpacked kit, using only private, disposable profiles."""

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tests/integration/installer"))
from check_package import occupy_previous_port, run, wait_for  # noqa: E402


def browser(scenario, *profiles):
    subprocess.run(
        [
            "node",
            Path(__file__).with_name("wizard.cjs"),
            scenario,
            *(p / "session" for p in profiles),
        ],
        timeout=200,
        check=True,
    )


def check(package, work):
    center = work / "center"
    device = work / "device"
    with run(package, center) as (app, _), run(package, device):
        browser("install", center, device)
        port = int(app.origin.rsplit(":", 1)[1])
        assert app.stage("ready")
        assert not (device / "database").exists()
        assert not (center / "local-sync").exists()

    with socket.socket() as busy:
        occupy_previous_port(busy, port)
        with run(package, center) as (app, _):
            assert app.origin != f"http://127.0.0.1:{port}"
            browser("resume", center)
            assert app.stage("ready")
            assert not (center / "local-sync").exists()

    # Supply a deliberately incomplete, empty database in a third test profile.
    # This never touches a running cluster, a password or a user's own profile.
    blocked = work / "interrupted"
    blocked.mkdir()
    (blocked / "role").write_text("center", encoding="ascii")
    (blocked / "center-without-source").write_bytes(b"1")
    empty = blocked / "database"
    empty.mkdir()
    with run(package, blocked) as (app, proc):
        wait_for(lambda: json.loads(app.call())["stage"] == "failed", proc)
        assert json.loads(app.call())["failure"] == "database"
        empty.rmdir()
        browser("retry", blocked)
        assert app.stage("owner")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    # On Windows initdb drops the elevated token. Inherit the same per-user
    # temp directory permissions as the installer integration tests.
    work = Path(tempfile.gettempdir()) / ("scc-wizard-" + secrets.token_hex(10))
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(args.package.resolve(), work)
    finally:
        shutil.rmtree(work)
