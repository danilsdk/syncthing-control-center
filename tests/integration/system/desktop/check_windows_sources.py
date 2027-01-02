"""Exercise ordinary Windows source discovery with child-only paths and real services."""

import argparse
import ctypes
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[4]
# Official syncthing-windows-amd64-v2.1.6.zip, used ONLY as the rejected external source.
PREVIOUS = "589098269cabb9a5a1703a934305b4153609d7623e978e1c94f0f49d77ae5e9f"


def previous_binary(archive, work):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != PREVIOUS:
            raise ValueError("Unexpected external test package")
        stream.seek(0)
        target = work / "previous" / "syncthing.exe"
        target.parent.mkdir()
        with ZipFile(stream) as package, target.open("xb") as out:
            out.write(package.read("syncthing-windows-amd64-v2.1.6/syncthing.exe"))
    return target


@contextmanager
def locked(path):
    # Deny sharing of this disposable file. No ACL or user setting is changed.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def _deny_read(copy):
    if os.name == "posix":
        # Exercise the same swap and cleanup on Unix in the offline test suite.
        copy.chmod(0)
        return
    command = """
$ErrorActionPreference = 'Stop'
$file = $env:SCC_DENIED_COPY
$acl = Get-Acl -LiteralPath $file
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$rule = [System.Security.AccessControl.FileSystemAccessRule]::new($user, 'ReadData', 'Deny')
$acl.AddAccessRule($rule)
Set-Acl -LiteralPath $file -AclObject $acl
"""
    subprocess.run(
        [
            "pwsh.exe",
            "-WindowStyle",
            "Hidden",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
        ],
        env=dict(os.environ, SCC_DENIED_COPY=str(copy)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )


def _check_denial(config):
    if os.name == "posix":
        assert config.stat().st_mode & 0o777 == 0
        return
    # The CRT maps both access denial and a sharing violation to EACCES.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    handle = kernel.CreateFileW(str(config), 0x80000000, 7, None, 3, 0, None)
    if handle != ctypes.c_void_p(-1).value:
        kernel.CloseHandle(ctypes.c_void_p(handle))
        raise AssertionError("Test copy remained readable")
    assert ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED


@contextmanager
def denied_copy(work):
    """Restrict only a fresh copy. The generated original keeps its permissions."""
    root = Path(tempfile.gettempdir()).resolve()
    if work.parent != root or not work.name.startswith("scc-sources-") or work.resolve() != work:
        raise ValueError("Expected disposable source directory")
    config = work / "пользователь 1/Syncthing/config.xml"
    if config.resolve(strict=True) != config or not config.is_file():
        raise ValueError("Expected generated test config")
    with tempfile.TemporaryDirectory(dir=work) as folder:
        copy = Path(folder) / "copy.xml"
        original = Path(folder) / "original.xml"
        with copy.open("xb") as target:
            target.write(config.read_bytes())
        _deny_read(copy)
        config.rename(original)
        try:
            copy.rename(config)
            _check_denial(config)
            unmodified = config.stat()
            yield
            after = config.stat()
            assert unmodified.st_ino == after.st_ino and unmodified.st_mtime_ns == after.st_mtime_ns
        finally:
            original.replace(config)


@contextmanager
def desktop(kit, home, owner):
    from check_runtime import Native, descriptor, launch, wait_for

    # windows_default overrides LOCALAPPDATA, APPDATA, HOME and USERPROFILE in the child.
    process = launch(kit, home, windows_default=True)
    client = None
    try:
        client = wait_for(lambda: Native(descriptor(home)).connect())
        yield client
    finally:
        if process.poll() is None:
            try:
                if client:
                    if client.state()["stage"] == "ready" and not client.csrf:
                        client.login(owner)
                    client.change("stop")
                    process.wait(120)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(15)
    assert process.returncode == 0
    assert not (home / "desktop.json").exists()
    assert not (home.parent / "browser-attempt").exists()
    assert not (home / "lan-enabled").exists()


@contextmanager
def external(st, binary, path, source, *, previous=False):
    from check_runtime import wait_for

    child = subprocess.Popen(
        [binary, "serve", "--home", path, "--no-browser", "--no-upgrade", "--no-restart"],
        **st.native(worker=True),
    )
    try:

        def ready():
            assert child.poll() is None
            try:
                st.check_service(source)
            except st.AdapterError:
                return False
            except st.SetupIssue as error:
                assert previous and str(error) == "version"
                return True
            return not previous

        wait_for(ready, 30)
        before = (path / "config.xml").read_bytes()
        yield child
        assert child.poll() is None and (path / "config.xml").read_bytes() == before
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(15)


def exercise(kit, work, older):
    import local_syncthing as st
    from check_existing import add_test_folder
    from check_runtime import wait_for

    root = work / "пользователь 1"
    root.mkdir()
    home, standard, legacy = root / "SCC Local", root / "Syncthing", root / ".config/syncthing"
    owner = {"login": "demoowner", "password": secrets.token_hex(24)}
    pin = home / "local-source.json"

    def stage(client, expected):
        def read():
            state = client.state()
            if state["stage"] == "failed":
                reason = state.get("failure")
                if reason in (
                    "database",
                    "database_path",
                    "checkpoint",
                    "migrations",
                    "worker",
                    "api",
                    "registering",
                    "starting",
                ):
                    print("Failure during", reason, flush=True)
                raise AssertionError("Unexpected setup failure")
            return state if state["stage"] == expected else None

        return wait_for(read)["syncthing"]

    with desktop(kit, home, owner) as client:
        assert client.state()["stage"] == "choose"
        client.change("center")
        assert stage(client, "source")["choices"] == ["managed", "skip"]
        client.call("/setup/source/standard", {}, expected=409)
        assert not pin.exists() and not standard.exists()
    print("PASS empty Windows source list and rejection of missing profile", flush=True)

    binary = st.verified_binary(kit)
    legacy.parent.mkdir()
    for path, executable in ((standard, binary), (legacy, older)):
        st.initialize(executable, path, True)
        (path / "scc-owned").unlink()
    source = st.connection(binary, standard, None)
    other = st.connection(older, legacy, None)
    add_test_folder(standard, source.expected_device_id, other.expected_device_id)
    marker = standard / "test-folder" / "пример.txt"
    marker.write_bytes(secrets.token_bytes(128))
    original = marker.read_bytes()
    config = standard / "config.xml"
    before = config.read_bytes()
    with desktop(kit, home, owner) as client:
        assert stage(client, "source")["choices"] == ["standard", "legacy", "managed", "skip"]
        with locked(config):
            client.change("source/standard")
            assert stage(client, "source")["problem"] == "profile"
        with denied_copy(work):
            client.change("source/standard")
            assert stage(client, "source")["problem"] == "profile"
            assert not pin.exists() and not (home / "local-sync").exists()
        assert before == config.read_bytes()
        print("PASS denied ReadData on disposable config, no profile selected", flush=True)
        client.change("source/standard")
        assert stage(client, "source")["problem"] in ("timeout", "unreachable")
        assert not pin.exists() and before == config.read_bytes()
        print("PASS locked file, two profiles and stopped service", flush=True)
        with external(st, older, legacy, other, previous=True):
            client.change("source/legacy")
            assert stage(client, "source")["problem"] == "version"
            assert not pin.exists()
        print("PASS incompatible external service refused", flush=True)

    with external(st, binary, standard, source) as child:
        for index in range(2):
            with desktop(kit, home, owner) as client:
                if index == 0:
                    stage(client, "source")
                    client.change("source/standard")
                    stage(client, "owner")
                    client.call("/setup/owner", owner)
                state = stage(client, "ready")
                assert state["source"] == "standard" and state["capabilities"] == ["observe"]
                client.login(owner)
                client.call("/health/ready")
                data = client.call("/api/nodes")
                (node,) = json.loads(data)["items"]
                assert node["syncthing_device_id"] == source.expected_device_id
                folders = client.call(f"/api/nodes/{node['id']}/folders")
                (folder,) = json.loads(folders)["items"]
                assert folder["syncthing_folder_id"] == "fixture"
                key = source.api_key.get_secret_value().encode()
                assert key and all(
                    key not in raw
                    for raw in (
                        data,
                        folders,
                        client.call("/setup/state"),
                        pin.read_bytes(),
                        (home / "postgres.log").read_bytes(),
                    )
                )
            assert child.poll() is None and marker.read_bytes() == original
            assert not (home / "local-sync").exists()
        st.check_service(source)
    print("PASS actual external service, folder, restart and preserved process", flush=True)

    bound = pin.read_bytes()
    standard.rename(root / "preserved")
    legacy.rename(standard)
    with desktop(kit, home, owner) as client:
        state = stage(client, "source")
        assert state["problem"] == "identity_mismatch" and state["choices"] == ["resume", "skip"]
        assert pin.read_bytes() == bound and not state["capabilities"]
    print("PASS different identity rejected on restart", flush=True)


def check(kit, previous):
    if os.name != "nt" or not __debug__:
        raise ValueError("Requires Windows with assertions")
    sys.path[:0] = [
        str(ROOT / "tests/integration/desktop/runtime"),
        str(ROOT / "tests/integration/installer"),
        str(kit),
        str(kit / "library"),
        str(kit / "tls"),
    ]
    import local_syncthing as st

    assert st.ROOT.resolve() == kit
    print("Kit manifest SHA-256:", hashlib.sha256((kit / "manifest.json").read_bytes()).hexdigest())
    # Inherit the test account's TEMP permissions like check_runtime. Windows
    # initdb starts a subprocess under a restricted token.
    work = Path(tempfile.gettempdir()).resolve() / ("scc-sources-" + secrets.token_hex(12))
    work.mkdir()
    try:
        exercise(kit, work, previous_binary(previous, work))
    finally:
        if not any(work.rglob("desktop.json")) and not any(work.rglob("postmaster.pid")):
            shutil.rmtree(work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--previous", type=Path, required=True)
    args = parser.parse_args()
    try:
        check(args.kit.resolve(strict=True), args.previous.resolve(strict=True))
    except Exception as error:
        # Keep names, paths, credentials, API responses and connection metadata out of logs.
        entry = error.__traceback__
        while entry.tb_next and entry.tb_next.tb_frame.f_code.co_filename == __file__:
            entry = entry.tb_next
        raise SystemExit(
            f"Source test failed: {type(error).__name__} at {entry.tb_lineno}"
        ) from None
