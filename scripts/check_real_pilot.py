"""Run A14 measurements in a fresh loopback PostgreSQL cluster."""

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[1]


def run(command, environment, *, timeout=60):
    # A PostgreSQL child can retain inherited Windows output handles.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            [str(value) for value in command],
            cwd=ROOT,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        output.seek(0)
        print(output.read().decode("utf-8", errors="replace"), end="", flush=True)
    result.check_returncode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", required=True, type=Path)
    parser.add_argument("--live", action="store_true", help="Also run the native Syncthing bench")
    args = parser.parse_args()
    suffix = ".exe" if os.name == "nt" else ""
    initdb, pg_ctl = (args.bin_dir.resolve() / f"{name}{suffix}" for name in ("initdb", "pg_ctl"))
    if not initdb.is_file() or not pg_ctl.is_file():
        parser.error("PostgreSQL binaries not found")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("SCC_", "PG"))
    }
    environment.update(PYTHONPATH=str(ROOT / "backend"), PYTHONIOENCODING="utf-8")
    directory = Path(tempfile.mkdtemp(prefix="scc-a14-pg-")).resolve()
    data = directory / "data"
    try:
        password = secrets.token_urlsafe(32)
        password_file = directory / "password"
        password_file.write_text(password, encoding="utf-8")
        password_file.chmod(0o600)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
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
        password_file.unlink()
        with (data / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write(
                f"\nlisten_addresses='127.0.0.1'\nport={port}\n"
                "unix_socket_directories=''\nmax_connections=20\ntimezone='UTC'\n"
            )
        run([pg_ctl, "-D", data, "-l", directory / "postgres.log", "-w", "start"], environment)
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            dbname="postgres",
            user="scc_test",
            password=password,
            autocommit=True,
            connect_timeout=3,
        ) as connection:
            print(f"Private PostgreSQL: {connection.info.server_version}", flush=True)
            connection.execute("CREATE DATABASE scc_a14_pilot")
        url = URL.create(
            "postgresql+psycopg",
            username="scc_test",
            password=password,
            host="127.0.0.1",
            port=port,
            database="scc_a14_pilot",
        )
        environment["SCC_DATABASE_URL"] = url.render_as_string(hide_password=False)
        environment["SCC_A14_PRIVATE_CLUSTER"] = directory.name
        if args.live:
            environment["SCC_A14_LIVE"] = "1"
        run(
            [sys.executable, "-m", "alembic", "-c", "backend/alembic.ini", "upgrade", "head"],
            environment,
        )
        run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "backend/pyproject.toml",
                "-q",
                "-s",
                "-o",
                f"cache_dir={directory / 'pytest-cache'}",
                "tests/integration/system/real_pilot",
            ],
            environment,
            timeout=420,
        )
    finally:
        if (data / "postmaster.pid").exists():
            run([pg_ctl, "-D", data, "-w", "-t", "30", "-m", "fast", "stop"], environment)
        if (data / "postmaster.pid").exists():
            raise RuntimeError("The A14 PostgreSQL cluster is still running")
        if directory.parent != Path(
            tempfile.gettempdir()
        ).resolve() or not directory.name.startswith("scc-a14-pg-"):
            raise RuntimeError("Refusing to remove a directory outside the private A14 cluster")
        shutil.rmtree(directory)
    print("Private A14 PostgreSQL stopped and removed.", flush=True)


if __name__ == "__main__":
    main()
