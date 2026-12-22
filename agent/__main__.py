"""Interactive enrollment and the background agent entry point."""

import argparse
import getpass
import signal
import sys
import warnings
from pathlib import Path
from secrets import token_urlsafe
from threading import Event
from urllib.parse import urlsplit
from uuid import UUID

from app.agents import protocol as wire
from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError, NodeConnection
from app.syncthing_adapter.client import HttpSyncthingAdapter
from pydantic import SecretStr, ValidationError

from agent.browser import listener
from agent.center import Center, CenterError
from agent.files import DeviceFiles, LocalFiles
from agent.profile import LOOPBACK, Profile, default_home, load_profile, save_profile
from agent.worker import Worker


def _secret(label: str) -> SecretStr:
    # Never fall back to an echoing prompt when no terminal is available.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return SecretStr(getpass.getpass(label))


def claim(args, path: Path) -> int:
    if path.exists():
        profile = load_profile(path)
        if profile.agent_id != args.invitation_id:
            raise ValueError("A different invitation is already configured")
        client = HttpSyncthingAdapter(profile.connection(), expected_device_id=profile.device_id)
        try:
            client.read_system()
        finally:
            client.close()
    else:
        connection = NodeConnection(
            node_id=args.invitation_id,
            base_url=args.syncthing,
            api_key=_secret("Local Syncthing API key: "),
            allow_commands=False,
        )
        if urlsplit(connection.base_url.get_secret_value()).hostname not in LOOPBACK:
            raise ValueError("Syncthing must be on loopback")
        client = HttpSyncthingAdapter(connection)
        try:
            local = client.read_system()
        finally:
            client.close()
        profile = Profile(
            agent_id=args.invitation_id,
            device_id=local.device_id,
            credential=token_urlsafe(32),
            center=args.center,
            loopback_http=args.allow_loopback_http,
            syncthing_url=args.syncthing,
            syncthing_key=connection.api_key,
            watch=args.watch,
            allow_pause=args.allow_pause,
        )
        save_profile(path, profile)
    center = Center(profile)
    print("Device ID:", profile.device_id, flush=True)
    print("Fingerprint:", wire.token_digest(center.credential)[:16], flush=True)
    center.claim(_secret("One-time invitation: "), profile.agent_id, profile.device_id)
    print("Claim sent. Compare the fingerprint with the administrator and confirm the device.")
    return 0


def run(profile: Profile, *, once: bool = False, file_config: LocalFiles | None = None) -> int:
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    center = Center(profile)
    adapter = HttpSyncthingAdapter(profile.connection(), expected_device_id=profile.device_id)
    files = DeviceFiles(profile, file_config, center) if file_config else None
    worker = Worker(profile, center, adapter, files=files)
    previous = None
    try:
        with listener(files if not once else None):
            while not stop.is_set():
                try:
                    status = worker.poll()
                except CenterError as error:
                    if error.status == 401:
                        print(
                            "SCC authorization ended. Local Syncthing is independent.",
                            flush=True,
                        )
                        return 1 if once else 0
                    status = (
                        "awaiting confirmation" if error.status == 403 else "center unavailable"
                    )
                if status != previous:
                    print(f"SCC agent: {status}", flush=True)
                    previous = status
                if once:
                    return 0 if status == "ok" else 1
                stop.wait(wire.POLL_SECONDS)
    finally:
        adapter.close()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=default_home())
    sub = parser.add_subparsers(dest="action", required=True)
    enroll = sub.add_parser("claim", help="Claim an administrator-issued invitation")
    enroll.add_argument("invitation_id", type=UUID)
    enroll.add_argument("--center", required=True)
    enroll.add_argument("--syncthing", default="http://127.0.0.1:8384")
    enroll.add_argument("--watch", action="append", required=True)
    enroll.add_argument("--allow-pause", action="append", default=[])
    enroll.add_argument("--allow-loopback-http", action="store_true")
    sub.add_parser("run", help="Run the background polling loop")
    sub.add_parser("poll", help="Poll once for local diagnostics")
    args = parser.parse_args()
    path = args.home / "profile.json"
    try:
        if args.action == "claim":
            return claim(args, path)
        config_path = args.home / "files.json"
        files = (
            LocalFiles.model_validate_json(config_path.read_bytes())
            if config_path.is_file()
            else None
        )
        return run(load_profile(path), once=args.action == "poll", file_config=files)
    except CenterError as error:
        print(f"Claim failed (center status {error.status}).", file=sys.stderr)
    except AdapterError as error:
        print(f"Local Syncthing is unavailable ({error.code}).", file=sys.stderr)
    except (
        AppError,
        OSError,
        EOFError,
        ValueError,
        ValidationError,
        getpass.GetPassWarning,
    ):
        print(
            "Check the local profile, permissions and interactive terminal.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
