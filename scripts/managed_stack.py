"""Operate a separate SCC stack using server-prepared Syncthing connections."""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

from dev_stack import ROOT, Stack, StackError, docker_binary

PROJECT = re.compile(r"scc-managed-[a-z0-9][a-z0-9-]{0,30}")
RUNTIME = ROOT / "runtime"


def project_directory(project):
    if not PROJECT.fullmatch(project):
        raise StackError("Use a project name beginning with scc-managed-")
    directory = RUNTIME / project
    if RUNTIME.is_symlink() or directory.is_symlink() or directory.resolve() != directory:
        raise StackError("Managed runtime must stay within the checkout")
    return directory


def load_state(directory):
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    owner = json.loads((directory / "private/owner.json").read_text(encoding="utf-8"))
    if (
        owner != {"schema": 1, "project": directory.name, "owner": state["owner"]}
        or state["root"] != str(ROOT)
        or (directory / "private").resolve() != directory / "private"
    ):
        raise StackError("Managed runtime ownership does not match this checkout")
    uuid.UUID(state["owner"])
    return state


def prepare(directory, port, ui_port):
    if port == ui_port or not all(1024 <= value <= 65535 for value in (port, ui_port)):
        raise StackError("API and UI need distinct loopback ports between 1024 and 65535")
    if directory.exists():
        state = load_state(directory)
        if (state["port"], state["ui_port"]) != (port, ui_port):
            raise StackError("Prepared project uses different ports")
        return
    directory.mkdir(parents=True, mode=0o700)
    private = directory / "private"
    private.mkdir(mode=0o700)
    owner = {"schema": 1, "project": directory.name, "owner": str(uuid.uuid4())}
    for name, value in {
        "database-password": secrets.token_urlsafe(36),
        "session-secret": secrets.token_urlsafe(48),
        "owner.json": json.dumps(owner),
        "connections.json": "{}",
    }.items():
        path = private / name
        path.write_text(value + "\n", encoding="utf-8", newline="\n")
        path.chmod(0o644 if name == "connections.json" else 0o444)
    state = {**owner, "root": str(ROOT), "port": port, "ui_port": ui_port}
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")


class ManagedStack(Stack):
    def __init__(self, directory, *, docker=None, context=None):
        self.directory, self.project = directory, directory.name
        self.state = load_state(directory)
        executable = docker_binary(docker)
        self.docker = [executable]
        context = context or ("desktop-linux" if os.name == "nt" else None)
        if context:
            self.docker += ["--context", context]
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("SCC_", "COMPOSE_"))
        }
        self.env.update(
            PATH=str(Path(executable).parent) + os.pathsep + self.env.get("PATH", ""),
            SCC_PROJECT=self.project,
            SCC_OWNER=self.state["owner"],
            SCC_PRIVATE_DIR=(directory / "private").as_posix(),
            SCC_API_PORT=str(self.state["port"]),
            SCC_UI_PORT=str(self.state["ui_port"]),
        )
        self.compose_args = [
            "compose",
            "--project-name",
            self.project,
            "--env-file",
            str(ROOT / "deploy/compose/defaults.env"),
            "--file",
            str(ROOT / "compose.yaml"),
            "--file",
            str(ROOT / "deploy/compose/managed.yaml"),
        ]

    def up(self):
        self.build()
        self.assert_owned()
        self.compose("up", "-d", "--wait", "--wait-timeout", "150", "ui", "worker", timeout=180)
        self.wait_ready("port", "API")
        self.wait_ready("ui_port", "UI proxy")
        print(f"Managed stack ready at {self.ui_url}", flush=True)

    def admin_create(self, login):
        self.assert_owned()
        self.env["SCC_DOCKER_PLATFORM"] = self.platform
        result = subprocess.run(
            [
                *self.docker,
                *self.compose_args,
                "exec",
                "api",
                "python",
                "/opt/deploy/entrypoint.py",
                "admin-create",
                "--login",
                login,
            ],
            cwd=ROOT,
            env=self.env,
            check=False,
        )
        return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "up", "status", "admin-create", "down"))
    parser.add_argument("--project", default="scc-managed-local")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--ui-port", type=int, default=8082)
    parser.add_argument("--docker")
    parser.add_argument("--context")
    parser.add_argument("--login", default="admin")
    args = parser.parse_args()
    directory = project_directory(args.project)
    if args.command == "prepare":
        prepare(directory, args.port, args.ui_port)
        print(f"Edit {directory / 'private/connections.json'} before registration.")
        return 0
    stack = ManagedStack(directory, docker=args.docker, context=args.context)
    if args.command == "up":
        stack.up()
    elif args.command == "down":
        stack.down()
    elif args.command == "admin-create":
        return stack.admin_create(args.login)
    else:
        stack.assert_owned()
        sys.stdout.buffer.write(stack.compose("ps", "-a").stdout)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (StackError, OSError, KeyError, TypeError, ValueError):
        print(
            "Managed stack operation failed; check the runtime and Docker diagnostics.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
