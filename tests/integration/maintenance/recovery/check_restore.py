"""Run with two full portable kits. Optional third path is a dedicated small test volume."""

import json
import sys
from pathlib import Path

from lab import (
    HERE,
    browser,
    connect,
    external,
    launch,
    limited,
    run,
    seed,
    snapshot,
    temporary,
    wait_for,
)


def check(old, new, work, bounded):
    home = work / "center"
    with external(old, home):
        owner, rows = seed(old, home)
        with run(old, home) as (client, proc):
            wait_for(lambda: client.stage("ready"), proc)
            with connect(home) as db:
                db.execute("delete from sync_rules")
        marker = home / "database/PG_VERSION"
        marker.write_bytes(b"16\n")
        with run(new, home) as (client, proc):
            wait_for(lambda: json.loads(client.call())["stage"] == "failed", proc)
            client.call("recovery/list", key="wrong", expected=403)
            client.call("recovery/apply", body={}, origin="https://invalid.example", expected=403)
            (item,) = json.loads(client.call("recovery/list"))["copies"]
            assert item["compatible"]
            payload = dict(item, password=owner["password"], confirm=True)
            client.call("recovery/apply", body=payload | {"confirm": False}, expected=400)
            client.call("recovery/apply", body=payload | {"password": "wrong"}, expected=202)
            wait_for(lambda: json.loads(client.call())["operation"] == "denied", proc)
            if bounded:
                with limited(work):
                    client.call("recovery/apply", body=payload, expected=202)
                    wait_for(lambda: json.loads(client.call())["operation"] == "space", proc)
            assert marker.read_bytes() == b"16\n"
            browser(HERE / "restore.cjs", home, owner)
            client.call("/api/auth/login", body=owner)
            assert snapshot(home) == rows
            assert (
                list(home.glob("recovery-*/previous/database/PG_VERSION"))[0].read_bytes()
                == b"16\n"
            )
        marker.write_bytes(b"16\n")
        client, proc = launch(new, home)
        try:
            wait_for(lambda: json.loads(client.call())["stage"] == "failed", proc)
            client.call("recovery/apply", body=payload, expected=202)

            def switching():
                path = home / "recovery.json"
                return path.exists() and json.loads(path.read_bytes())["phase"] == "testing"

            wait_for(switching, proc)
        finally:
            proc.kill()
            proc.wait(10)
        (home / "session").unlink(missing_ok=True)
        with run(new, home) as (client, proc):
            wait_for(lambda: json.loads(client.call())["operation"] == "restored", proc)
            assert client.stage("ready") and snapshot(home) == rows
            assert not (home / "recovery.json").exists()
            client.call("/health/ready")
    print(
        "Recovered twice, one worker, owner, grants, audit, rules, external Syncthing and files OK"
    )


if __name__ == "__main__":
    with temporary(sys.argv[3] if len(sys.argv) > 3 else None) as root:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), root, len(sys.argv) > 3)
