"""Reproduce a real Windows sharing violation in a disposable, managed center."""

import argparse
import ctypes
import errno
import os
import secrets
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from check_package import Session, read_session, run, wait_for


@contextmanager
def locked_file(path):
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    create = dll.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    dll.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = create(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not dll.CloseHandle(handle):
            raise ctypes.WinError(ctypes.get_last_error())


def check_locked(path):
    with locked_file(path):
        try:
            read_session(path, timeout=0.15)
        except PermissionError as exc:
            assert exc.errno == errno.EACCES and getattr(exc, "winerror", None) in (None, 32)
        else:
            raise AssertionError("Windows did not enforce an exclusive handle")

    class Once:
        retried = False

        def read_bytes(self):
            if self.retried:
                return path.read_bytes()
            self.retried = True
            with locked_file(path):
                return path.read_bytes()

    probe = Once()
    assert read_session(probe) == path.read_text("ascii")
    assert probe.retried


def hold_during_shutdown(session, pid, acquired):
    # Wait for the real server to stop before releasing the sharing violation.
    # The extra interval keeps a reader present when the launcher removes session.
    with locked_file(session):
        acquired.set()
        deadline = time.monotonic() + 110
        while pid.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("Database did not stop")
            time.sleep(0.02)
        time.sleep(0.4)


def check(package, profile):
    session = profile / "session"
    with ThreadPoolExecutor(max_workers=1) as pool, run(package, profile) as (client, proc):
        client.change("center")
        wait_for(lambda: client.stage("source"), proc)
        client.change("source/managed")
        wait_for(lambda: client.stage("owner"), proc)
        client.call("owner", body={"login": "tester", "password": secrets.token_urlsafe(27)})
        wait_for(lambda: client.stage("ready"), proc)
        pid = profile / "database/postmaster.pid"
        before = pid.read_bytes().splitlines()[0]
        check_locked(session)
        # Intercept only the final hand-off. Never start the user's default browser.
        code = """
import runpy, sys, webbrowser
from pathlib import Path
seen = []
webbrowser.open = seen.append
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
if seen != [(Path(sys.argv[-1]) / "session").read_text("ascii")]:
    raise RuntimeError("Incorrect hand-off")
"""
        subprocess.run(
            [
                package / "python/python.exe",
                "-I",
                "-B",
                "-S",
                "-c",
                code,
                package / "launcher.py",
                "--isolated-profile",
                profile,
            ],
            cwd=profile.parent,
            env=dict(os.environ, PATH=os.defpath),
            timeout=30,
            check=True,
        )
        assert proc.poll() is None and pid.read_bytes().splitlines()[0] == before
        assert Session(session).origin == client.origin
        client.call("/health/ready")
        print("Share denial, retry, foreground hand-off and same database process OK", flush=True)
        acquired = threading.Event()
        holding = pool.submit(hold_during_shutdown, session, pid, acquired)
        if not acquired.wait(5):
            holding.result(timeout=1)
            raise TimeoutError("Session was not locked")
    holding.result()
    assert not session.exists() and not pid.exists() and proc.returncode == 0
    print("Server stopped while session was locked, hand-off removed after release")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows x64 is required")
    with tempfile.TemporaryDirectory() as work:
        # Use the normal parent ACL for PostgreSQL's restricted initdb process.
        root = Path(work)
        root.rmdir()
        root.mkdir()
        check(args.package.resolve(), root / "центр")
