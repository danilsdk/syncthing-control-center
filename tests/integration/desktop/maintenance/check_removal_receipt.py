"""Use A42's independent client and a disposable copy, never the supplied kit in place."""

import json
import secrets
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "runtime"), str(HERE.parents[1] / "maintenance/recovery")]
from check_runtime import prepare, run, wait_for  # noqa: E402
from lab import temporary  # noqa: E402


def exercise(package, root):
    kit = root / "SCC"
    home = root / "profile"
    owner = {"login": "owner", "password": secrets.token_urlsafe(27)}
    shutil.copytree(package, kit, symlinks=True)
    with run(kit, home) as client:
        prepare(client, owner)
        profile = client.record["profile"]
        generation = client.record["generation"]
        endpoint = "/setup/removal/"
        role = {"role": "center"}
        client.call(endpoint + "check", role, extra={"X-CSRF-Token": ""}, expected=403)
        preview = json.loads(client.call(endpoint + "check", role))
        confirmation = role | {"stamp": preview["stamp"], "confirm": True}
        foreign = kit / "ui/unknown.txt"
        foreign.write_bytes(b"demo")
        client.call(endpoint + "apply", confirmation, expected=409)
        assert foreign.read_bytes() == b"demo" and client.state()["stage"] == "ready"
        foreign.unlink()
        ticket = json.loads(client.call(endpoint + "apply", confirmation))
        assert ticket == {"v": 1, "id": ticket["id"], "action": "removal", "status": "unknown"}
        assert not (home / ".removal-port").exists()
        wait_for(lambda: not (home / "desktop.json").exists(), 120)
        wait_for(lambda: not (home / "removal-pending.json").exists(), 120)
        sys.path.insert(0, str(package))
        from removal import desktop_result

        assert desktop_result(home, ticket["id"], profile, generation) == ticket | {
            "status": "retained"
        }
        assert desktop_result(home, ticket["id"], profile, "0" * 32) == ticket
        assert not kit.exists() and not (home / "database/postmaster.pid").exists()
        assert not (home / "removal-pending.json").exists()
    assert not (root / "browser-attempt").exists()
    shutil.copytree(package, kit, symlinks=True)
    with run(kit, home) as fresh:
        wait_for(lambda: fresh.state()["stage"] == "ready")
        assert fresh.record["profile"] == profile
        fresh.login(owner)
        fresh.call("/health/ready")
    print("Desktop removal, private receipt, unknown file refusal and reinstall OK")


if __name__ == "__main__":
    with temporary() as workspace:
        exercise(Path(sys.argv[1]).resolve(strict=True), workspace)
