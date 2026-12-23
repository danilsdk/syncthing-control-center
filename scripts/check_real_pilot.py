"""Run A14 measurements in a fresh loopback PostgreSQL cluster."""

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import warnings
import xml.etree.ElementTree as ET
from contextlib import contextmanager, nullcontext
from pathlib import Path

import psycopg
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[1]
PILOT = "tests/integration/system/real_pilot"
MEASUREMENTS = (
    "test_collection_delay.py::test_due_command_after_sequential_collection[baseline]",
    "test_collection_delay.py::test_due_command_after_sequential_collection[two-slow]",
)
NATIVE = "test_native_recovery.py::test_native_loss_and_worker_restart"


def run(command, environment, *, timeout=60, service_bench=None):
    command = [str(value) for value in command]
    # A PostgreSQL child can retain inherited Windows output handles.
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(
            command,
            cwd=ROOT,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as process:
            try:
                if service_bench is None:
                    process.wait(timeout=timeout)
                else:
                    deadline = time.monotonic() + timeout
                    while process.poll() is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        service_bench()
                        try:
                            process.wait(timeout=min(remaining, 0.1))
                        except subprocess.TimeoutExpired:
                            continue
            except BaseException:
                process.kill()
                process.wait()
                raise
            finally:
                output.seek(0)
                print(output.read().decode("utf-8", errors="replace"), end="", flush=True)
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


@contextmanager
def native_bench(directory):
    sys.path.insert(0, str(ROOT / "deploy/syncthing"))
    try:
        import bench
    finally:
        sys.path.pop(0)

    def service():
        # Pytest can be killed at any point. Only this process starts nodes,
        # so a timeout cannot interrupt a launch before A1 records ownership.
        stop = directory / "stop-primary.request"
        restart = directory / "restart.request"
        if stop.is_file():
            stop.unlink()
            primary = bench.read_state()["nodes"][0]
            bench.stop_owned_node(primary, {})
            (directory / "stop-primary.done").touch()
        if restart.is_file():
            restart.unlink()
            if bench.stop()["running"]:
                raise RuntimeError("The A14 bench did not stop before restart")
            bench.start()
            (directory / "restart.done").touch()

    with bench.operation_lock(), warnings.catch_warnings():
        if any(bench.owned(node) for node in bench.read_state()["nodes"]):
            raise RuntimeError("An existing Syncthing bench is running")
        # A1 records process identities before releasing the Popen handles.
        warnings.filterwarnings(
            "ignore", message=r"subprocess \d+ is still running", category=ResourceWarning
        )
        try:
            bench.start()
            yield service
        finally:
            if bench.stop()["running"]:
                raise RuntimeError("The A14 bench is still running")


def verify_results(report, cases):
    try:
        results = ET.parse(report).findall(".//testcase")
    except (OSError, ET.ParseError):
        raise RuntimeError("A14 pytest did not write a valid JUnit report") from None
    expected_names = sorted(case.split("::")[-1] for case in cases)
    actual_names = sorted(case.get("name", "") for case in results)
    if actual_names != expected_names or any(
        result.find(outcome) is not None
        for result in results
        for outcome in ("failure", "error", "skipped")
    ):
        raise RuntimeError("A14 pytest did not pass every requested scenario")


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
        if not key.upper().startswith(("SCC_", "PG", "PYTEST_"))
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
        run(
            [sys.executable, "-m", "alembic", "-c", "backend/alembic.ini", "upgrade", "head"],
            environment,
        )
        cases = (*MEASUREMENTS, NATIVE) if args.live else MEASUREMENTS
        report = directory / "results.xml"
        if args.live:
            environment["SCC_A14_BENCH_CONTROL"] = str(directory)
        bench_session = native_bench(directory) if args.live else nullcontext()
        with bench_session as service_bench:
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
                    f"--basetemp={directory / 'pytest-tmp'}",
                    f"--junitxml={report}",
                    *(f"{PILOT}/{case}" for case in cases),
                ],
                environment,
                timeout=420,
                service_bench=service_bench,
            )
            verify_results(report, cases)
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
