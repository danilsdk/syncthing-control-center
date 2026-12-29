"""Verify the installed panel in Chromium with a private, disposable PostgreSQL cluster."""

import argparse
import hashlib
import json
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "integration/pairing"))
from check_pairing import run, wait_for, with_folder


def start_owner(client, process):
    account = {"login": "owner", "password": secrets.token_urlsafe(27)}
    client.change("center")
    wait_for(lambda: client.stage("source"), process)
    client.change("source/managed")
    wait_for(lambda: client.stage("owner"), process)
    client.call("owner", body=account)
    wait_for(lambda: client.stage("ready"), process)
    return account


def browser(script, profile, account, **kwargs):
    subprocess.run(
        ["node", script, profile / "session"],
        input=json.dumps(dict(account=account, **kwargs)).encode(),
        check=True,
        timeout=100,
    )


def check(package, profile):
    script = Path(__file__).with_name("panel.cjs")
    folder = profile / "center-backups"
    path = folder / "state.json"
    build = hashlib.sha256((package / "manifest.json").read_bytes()).hexdigest()
    with_folder(package, profile)
    with run(package, profile) as (client, process):
        owner = start_owner(client, process)
        client.call("maintenance", expected=401)
        client.call("maintenance", key="wrong", expected=403)
        browser(script, profile, owner, build=build)
        assert json.loads(path.read_bytes())["queued"] and not list(folder.glob("*.zip"))
    with run(package, profile) as (client, process):
        wait_for(lambda: client.stage("ready"), process)
        state = json.loads(path.read_bytes())
        assert not state["queued"]
        item = state["copies"]["manual"]
        with (folder / (item["sha256"] + ".zip")).open("rb") as source:
            assert hashlib.file_digest(source, "sha256").hexdigest() == item["sha256"]
        browser(script, profile, owner, build=build, created=item["created"])
        print("Verified archive and date:", item["created"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    with tempfile.TemporaryDirectory() as work:
        check(parser.parse_args().package.resolve(strict=True), Path(work) / "center")
