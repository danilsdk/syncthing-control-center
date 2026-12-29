"""A18 acceptance on two owned Syncthing instances and private PostgreSQL."""

import argparse
import os
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from pathlib import Path
from secrets import token_urlsafe
from uuid import UUID, uuid4

import psycopg
from sqlalchemy import URL, text

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "deploy/syncthing"), str(ROOT / "tests/integration/registry")]

from app.agents import protocol as wire  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.registry.admin import create_administrator  # noqa: E402
from check_live import ORIGIN, Api, bench, wait_for  # noqa: E402

from agent.center import Center, CenterError  # noqa: E402
from agent.profile import Profile, save_profile  # noqa: E402
from scripts.check_real_pilot import native_bench, run  # noqa: E402


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def private_database(bin_dir, directory, environment):
    suffix = ".exe" if os.name == "nt" else ""
    initdb, pg_ctl = (bin_dir.resolve() / (name + suffix) for name in ("initdb", "pg_ctl"))
    password = token_urlsafe(32)
    password_file = directory / "password"
    password_file.write_text(password, encoding="utf-8")
    password_file.chmod(0o600)
    data = directory / "database"
    port = free_port()
    url = URL.create(
        "postgresql+psycopg",
        username="scc_test",
        password=password,
        host="127.0.0.1",
        port=port,
        database="postgres",
    )
    try:
        try:
            run(
                [
                    initdb,
                    "-D",
                    data,
                    "--username=scc_test",
                    "--auth=scram-sha-256",
                    f"--pwfile={password_file}",
                    "--encoding=UTF8",
                    "--no-locale",
                ],
                environment,
            )
        finally:
            password_file.unlink(missing_ok=True)
        with (data / "postgresql.conf").open("a", encoding="utf-8") as file:
            file.write(
                f"\nlisten_addresses = '127.0.0.1'\nport = {port}\n"
                "unix_socket_directories = ''\nmax_connections = 20\ntimezone = 'UTC'\n"
            )
        run([pg_ctl, "-D", data, "-l", directory / "postgres.log", "-w", "start"], environment)
        with psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True
        ) as db:
            db.execute("CREATE DATABASE scc_a18_tests")
        environment["SCC_DATABASE_URL"] = url.set(database="scc_a18_tests").render_as_string(
            hide_password=False
        )
        alembic = [sys.executable, "-m", "alembic", "-c", "backend/alembic.ini"]
        for args in (("upgrade", "a170_folder_access"), ("upgrade", "head"), ("check",)):
            run([*alembic, *args], environment)
        yield Database(Settings(database_url=environment["SCC_DATABASE_URL"]))
        for args in (("downgrade", "a170_folder_access"), ("upgrade", "head"), ("check",)):
            run([*alembic, *args], environment)
    finally:
        if (data / "postmaster.pid").exists():
            run([pg_ctl, "-D", data, "-w", "-m", "fast", "stop"], environment)


@contextmanager
def background_agent(home, environment):
    instance = f"a18-{uuid4().hex[:12]}"
    if sys.platform == "darwin":
        launcher = [sys.executable, ROOT / "deploy/agent/macos.py"]
        flags = ["--home", home, "--instance", instance]
    elif sys.platform == "win32":
        launcher = [
            "powershell.exe",
            "-NoProfile",
            "-File",
            ROOT / "deploy/agent/windows.ps1",
        ]
        flags = ["-HomeDir", home, "-Instance", instance, "-Python", sys.executable]
    else:
        raise RuntimeError("The launch agent test requires macOS or Windows")
    try:
        run([*launcher, "install", *flags], environment)
        yield
    finally:
        run([*launcher, "uninstall", *flags], environment)


def scenario(api, db, work, environment, install_service):
    nodes = bench.read_state()["nodes"]
    target, direct = (bench.BenchClient(node) for node in nodes)
    device_id = target.node["device_id"]
    watched = bench.FOLDERS[0]
    password = token_urlsafe(24)
    create_administrator(db, "admin", password)
    environment["SCC_SESSION_SECRET"] = token_urlsafe(32)
    environment["SCC_ALLOWED_ORIGINS"] = f'["{ORIGIN}"]'
    api.start(
        {
            "direct": {
                "display_name": "Direct demo",
                "expected_device_id": direct.node["device_id"],
                "base_url": f"http://127.0.0.1:{direct.node['api_port']}",
                "api_key": direct.key,
                "allow_commands": False,
            }
        }
    )
    api.forbidden.extend([target.key, direct.key])
    credentials = api.login(password)

    def post(path, payload=None, expected=200):
        return api.request("POST", "/api/" + path, payload, headers=credentials, expected=expected)[
            1
        ]

    def get(path):
        return api.request("GET", "/api/" + path)[1]

    direct_node = post("nodes", {"connection_ref": "direct", "display_name": "Direct demo"}, 201)
    assert direct_node["syncthing_device_id"] == direct.node["device_id"]
    invitation = post(
        "agents",
        {
            "display_name": "Local demo",
            "device_id": device_id,
            "folders": [{"folder_id": watched, "allow_pause": True}],
        },
        201,
    )
    agent_id = UUID(invitation["agent_id"])
    path = f"agents/{agent_id}"
    secret = token_urlsafe(32)
    profile = Profile(
        agent_id=agent_id,
        device_id=device_id,
        credential=secret,
        center=api.url,
        loopback_http=True,
        syncthing_url=f"http://127.0.0.1:{target.node['api_port']}",
        syncthing_key=target.key,
        watch=(watched,),
        allow_pause=(watched,),
    )
    home = work / "profile"
    save_profile(home / "profile.json", profile)
    center = Center(profile)

    def rejected(call, status):
        try:
            call()
        except CenterError as error:
            assert error.status == status
        else:
            raise AssertionError(f"Expected agent HTTP {status}")

    rejected(
        lambda: center.claim(invitation["invitation"], agent_id, direct.node["device_id"]), 409
    )
    center.claim(invitation["invitation"], agent_id, device_id)
    center.claim(invitation["invitation"], agent_id, device_id)
    another = Center(profile)
    # The same invitation with a different process credential cannot change the pending claim.
    another.credential = token_urlsafe(32)
    rejected(lambda: another.claim(invitation["invitation"], agent_id, device_id), 409)
    api.forbidden.extend([invitation["invitation"], secret])
    rejected(center.session, 403)
    assert get(path)["status"] == "pending"
    assert get("agents")["total"] == 1
    post(path + "/confirm", {"fingerprint": "0" * 16}, 409)
    post(path + "/confirm", {"fingerprint": wire.token_digest(secret)[:16]})

    def poll(expected=0, directory=home):
        result = subprocess.run(
            [sys.executable, "-m", "agent", "--home", str(directory), "poll"],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == expected, result.stdout.decode("utf-8", errors="replace")

    def queue(paused, ttl=60, folder=watched, expected=202):
        command_id = uuid4()
        request = {
            "command_id": str(command_id),
            "folder_id": folder,
            "paused": paused,
            "ttl_seconds": ttl,
        }
        result = post(path + "/commands", request, expected)
        if expected == 202:
            assert post(path + "/commands", request, expected) == result
        return command_id

    poll()
    assert get(path)["observation_fresh"]
    assert len(get(path)["observation"]["folders"]) == 1
    assert len(get(path)["observation"]["source_session_id"]) == 64
    queue(True, folder=bench.FOLDERS[1], expected=409)
    pause = queue(True)
    with background_agent(home, environment) if install_service else nullcontext():
        if install_service:
            wait_for(lambda: get(f"{path}/commands/{pause}")["status"] == "applied", seconds=35)
        else:
            poll()
    assert get(f"{path}/commands/{pause}")["status"] == "applied"
    assert target.get(f"/rest/config/folders/{watched}")["paused"] is True
    poll()  # A new process with the persisted profile cannot replay the applied command.

    dropped = work / "disconnected"
    unavailable = f"http://127.0.0.1:{free_port()}"
    save_profile(dropped / "profile.json", profile.model_copy(update={"center": unavailable}))
    poll(expected=1, directory=dropped)
    expired = queue(False, ttl=10)
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE device_agent_commands SET expires_at = now() - interval '1 second' "
                "WHERE command_id = :id"
            ),
            {"id": expired},
        )
        conn.execute(
            text(
                "UPDATE device_agents SET last_contact_at = now() - interval '1 minute', "
                "last_observed_at = now() - interval '1 minute' WHERE id = :id"
            ),
            {"id": agent_id},
        )
    offline = get(path)
    assert offline["status"] == "offline" and not offline["observation_fresh"]
    assert offline["observation"]["folders"][0]["paused"] is True
    poll()
    assert get(f"{path}/commands/{expired}")["status"] == "expired"
    assert target.get(f"/rest/config/folders/{watched}")["paused"] is True

    replay = queue(False)
    identity = wire.AgentIdentity(device_id=device_id)

    def reserve():
        try:
            return center.start(replay, identity).valid_seconds
        except CenterError as error:
            return error.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        starts = list(pool.map(lambda _: reserve(), range(2)))
    assert starts.count(409) == 1 and 1 <= min(starts) <= wire.LEASE_SECONDS
    poll()  # A lost start reply leaves a durable claim. Even a restarted device cannot claim again.
    assert target.get(f"/rest/config/folders/{watched}")["paused"] is True
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE device_agent_commands SET lease_until = now() - interval '90 seconds' "
                "WHERE command_id = :id"
            ),
            {"id": replay},
        )
    assert get(f"{path}/commands/{replay}")["status"] == "unknown"
    resume = queue(False)
    with background_agent(home, environment) if install_service else nullcontext():
        if install_service:
            wait_for(lambda: get(f"{path}/commands/{resume}")["status"] == "applied", seconds=35)
        else:
            poll()
    assert get(f"{path}/commands/{resume}")["status"] == "applied"
    assert target.get(f"/rest/config/folders/{watched}")["paused"] is False
    post(path + "/revoke")
    rejected(center.session, 401)
    poll(expected=1)

    new = post(
        "agents",
        {
            "display_name": "Expired demo",
            "device_id": device_id,
            "folders": [{"folder_id": watched}],
        },
        201,
    )
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE device_agents SET expires_at = now() WHERE id = :id"),
            {"id": UUID(new["agent_id"])},
        )
    rejected(lambda: another.claim(new["invitation"], UUID(new["agent_id"]), device_id), 410)
    print("A18: real enrollment, direct registry, pause/resume, expiry, replay and revocation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--install-service", action="store_true")
    args = parser.parse_args()
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("SCC_", "PG", "PYTEST_"))
    }
    environment.update(PYTHONPATH=str(ROOT / "backend"), PYTHONIOENCODING="utf-8")
    with tempfile.TemporaryDirectory(prefix="scc-a18-live-") as directory:
        work = Path(directory)
        with private_database(args.bin_dir, work, environment) as db, native_bench(work):
            api = Api(environment)
            try:
                scenario(api, db, work, environment, args.install_service)
            finally:
                api.stop()
                db.close()
    print("A18: isolated processes, service registration and database cleaned up")


if __name__ == "__main__":
    main()
