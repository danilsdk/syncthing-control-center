"""Register or remove the current user's SCC launchd agent."""

import argparse
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

LABEL = "io.syncthing-control-center.device-agent"
ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("--home", type=Path)
    parser.add_argument("--instance", default="")
    args = parser.parse_args()
    if args.instance and not re.fullmatch(r"[a-z0-9-]{1,32}", args.instance):
        parser.error("Use a lowercase instance name of at most 32 characters")
    label = f"{LABEL}.{args.instance}" if args.instance else LABEL
    if sys.platform != "darwin" or os.getuid() == 0:
        parser.error("Use this command on macOS as the signed-in user")
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{label}"
    plist = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    launchctl = "/bin/launchctl"
    if subprocess.run([launchctl, "print", target], capture_output=True).returncode == 0:
        subprocess.run([launchctl, "bootout", target], check=True)
    if args.action == "uninstall":
        plist.unlink(missing_ok=True)
        return 0
    profile_home = (
        args.home.resolve()
        if args.home is not None
        else Path.home() / "Library" / "Application Support" / "SCC Device Agent"
    )
    if not (profile_home / "profile.json").is_file():
        parser.error("Claim an invitation before installing the launch agent")
    plist.parent.mkdir(parents=True, exist_ok=True)
    with plist.open("wb") as file:
        plistlib.dump(
            {
                "Label": label,
                "WorkingDirectory": str(ROOT),
                "ProgramArguments": [
                    sys.executable,
                    "-m",
                    "agent",
                    "--home",
                    str(profile_home),
                    "run",
                ],
                "RunAtLoad": True,
                "KeepAlive": {"SuccessfulExit": False},
                "ThrottleInterval": 10,
                "StandardOutPath": str(profile_home / "agent.log"),
                "StandardErrorPath": str(profile_home / "agent.log"),
            },
            file,
        )
    subprocess.run([launchctl, "bootstrap", domain, str(plist)], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
