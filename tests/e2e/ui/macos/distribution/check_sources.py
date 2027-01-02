"""Use the copied app's Python and a new HOME. No path to an external profile is accepted."""

import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[5]
# Test input only. This older executable is never part of SCC.app.
ARCHIVE = "syncthing-macos-arm64-v2.1.6.zip"
SHA256 = "f86bfa0bdbb5b1b13229a7e5643e898e3c4e017a4fff6dd525994ebaf28ff6e2"


def previous_binary(archive, target):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError("Unexpected external test package")
        stream.seek(0)
        with ZipFile(stream) as package:
            binary = package.read(Path(ARCHIVE).stem + "/syncthing")
    with target.open("xb") as out:
        out.write(binary)
    target.chmod(0o700)
    return target


def new_home():
    home = Path.cwd()
    if (
        sys.platform != "darwin"
        or not __debug__
        or os.getuid() == 0
        or Path.home().resolve(strict=True) != home
        or not home.name.startswith("scc-sources-")
        or any(home.iterdir())
    ):
        raise ValueError("Expected a new disposable macOS home")
    support = home / "Library/Application Support"
    support.mkdir(parents=True)
    return support / "SCC Local", support / "Syncthing", home / ".config/syncthing"


@contextmanager
def desktop(kit, profile, owner):
    from check_runtime import PROBE, Native, descriptor, wait_for

    # No --isolated-profile here. Check the actual discovery rules with the child's HOME.
    command = [
        sys.executable,
        "-I",
        "-B",
        "-S",
        "-c",
        PROBE,
        profile.parent,
        kit / "launcher.py",
        "--desktop",
    ]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = None
    try:
        client = wait_for(lambda: Native(descriptor(profile)).connect(), 45)
        yield client
    finally:
        if process.poll() is None:
            try:
                if client:
                    if client.state()["stage"] == "ready" and not client.csrf:
                        client.login(owner)
                    client.change("stop")
                    process.wait(60)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(15)
    assert process.returncode == 0
    assert not (profile / "desktop.json").exists()
    assert not (profile / "database/postmaster.pid").exists()
    assert not (profile / "lan-enabled").exists()
    assert not (profile.parent / "browser-attempt").exists()


@contextmanager
def deny_read(config):
    mode = stat.S_IMODE(config.stat().st_mode)
    try:
        config.chmod(0)
        assert not os.access(config, os.R_OK)
        yield
    finally:
        config.chmod(mode)


@contextmanager
def running(st, binary, standard, source, *, previous=False):
    from check_runtime import wait_for

    child = subprocess.Popen(
        [binary, "serve", "--home", standard, "--no-browser", "--no-upgrade", "--no-restart"],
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
            assert not previous
            return True

        wait_for(ready, 30)
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(15)


def exercise(kit, profile, standard, legacy, older):
    import local_syncthing as st
    from check_existing import add_test_folder
    from check_runtime import wait_for

    assert st.ROOT.resolve() == kit
    owner = {"login": "demoowner", "password": secrets.token_hex(24)}
    pin = profile / "local-source.json"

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

        return wait_for(read, 55)["syncthing"]

    with desktop(kit, profile, owner) as client:
        assert client.state()["stage"] == "choose"
        client.change("center")
        assert stage(client, "source")["choices"] == ["managed", "skip"]
        client.call("/setup/source/standard", {}, expected=409)
        assert not pin.exists() and not standard.exists()

    binary = st.verified_binary(kit)
    legacy.parent.mkdir(exist_ok=True)
    for path, executable in ((standard, binary), (legacy, older)):
        st.initialize(executable, path, True)
        (path / "scc-owned").unlink()
    source = st.connection(binary, standard, None)
    peer = st.connection(older, legacy, None)
    add_test_folder(standard, source.expected_device_id, peer.expected_device_id)
    config = standard / "config.xml"
    stopped = config.read_bytes()
    with desktop(kit, profile, owner) as client:
        assert stage(client, "source")["choices"] == ["standard", "legacy", "managed", "skip"]
        with deny_read(config):
            client.change("source/standard")
            assert stage(client, "source")["problem"] == "profile"
        client.change("source/standard")
        assert stage(client, "source")["problem"] in ("timeout", "unreachable")
        assert not pin.exists() and config.read_bytes() == stopped
        with running(st, older, legacy, peer, previous=True) as child:
            external = (legacy / "config.xml").read_bytes()
            client.change("source/legacy")
            assert stage(client, "source")["problem"] == "version"
            assert not pin.exists() and child.poll() is None
            assert (legacy / "config.xml").read_bytes() == external
    print("PASS macOS empty sources, two profiles, read denial and stopped service", flush=True)
    print("PASS macOS incompatible Syncthing refused", flush=True)

    other = (legacy / "config.xml").read_bytes()
    with running(st, binary, standard, source) as child:
        before = config.read_bytes()
        key = source.api_key.get_secret_value().encode()
        for attempt in range(2):
            with desktop(kit, profile, owner) as client:
                if not attempt:
                    stage(client, "source")
                    client.change("source/standard")
                    stage(client, "owner")
                    client.call("/setup/owner", owner)
                state = stage(client, "ready")
                assert state["source"] == "standard" and state["capabilities"] == ["observe"]
                client.login(owner)
                client.call("/health/ready")
                nodes = client.call("/api/nodes")
                (node,) = json.loads(nodes)["items"]
                assert node["syncthing_device_id"] == source.expected_device_id
                folders = client.call(f"/api/nodes/{node['id']}/folders")
                (folder,) = json.loads(folders)["items"]
                assert folder["syncthing_folder_id"] == "fixture"
                for data in (
                    nodes,
                    folders,
                    client.call("/setup/state"),
                    pin.read_bytes(),
                    (profile / "postgres.log").read_bytes(),
                ):
                    assert key and key not in data
            assert child.poll() is None and config.read_bytes() == before
            assert (legacy / "config.xml").read_bytes() == other
            assert not (profile / "local-sync").exists()
            st.check_service(source)
    print("PASS macOS external Syncthing, folder, restart and preserved process", flush=True)

    saved = pin.read_bytes()
    standard.rename(profile.parent / "preserved")
    legacy.rename(standard)
    with desktop(kit, profile, owner) as client:
        state = stage(client, "source")
        assert state["problem"] == "identity_mismatch" and not state["capabilities"]
        assert pin.read_bytes() == saved and (standard / "config.xml").read_bytes() == other
    print("PASS macOS different identity refused on restart", flush=True)


def main():
    profile, standard, legacy = new_home()
    kit = Path(sys.argv[1]).resolve(strict=True)
    if not Path(sys.executable).samefile(kit / "python/bin/python3.12"):
        raise ValueError("Expected the interpreter from this copy")
    sys.path[:0] = [
        str(ROOT / "tests/integration/desktop/runtime"),
        str(ROOT / "tests/integration/installer"),
        str(kit),
        str(kit / "library"),
        str(kit / "tls"),
    ]
    older = previous_binary(Path(sys.argv[2]), Path.cwd() / "previous")
    exercise(kit, profile, standard, legacy, older)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Do not log paths, credentials, API responses or session descriptors.
        frame = error.__traceback__
        while frame.tb_next and frame.tb_next.tb_frame.f_code.co_filename == __file__:
            frame = frame.tb_next
        raise SystemExit(
            f"macOS sources failed at {frame.tb_lineno}: {type(error).__name__}"
        ) from None
