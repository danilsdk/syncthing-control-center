import importlib.util
import json
from pathlib import Path
from uuid import UUID

import pytest

ENTRYPOINT = Path(__file__).resolve().parents[3] / "deploy/compose/image/entrypoint.py"
spec = importlib.util.spec_from_file_location("compose_entrypoint", ENTRYPOINT)
entrypoint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entrypoint)
DEVICE = "-".join(["AAAAAAA"] * 8)


def prepare(root, project, connections):
    credentials = {
        "owner": json.dumps({"schema": 1, "project": project, "owner": str(UUID(int=1))}),
        "database_password": "sample-database-password",
        "session_secret": "local-test-session-secret-with-length",
        "connections": json.dumps(connections),
    }
    for name, value in credentials.items():
        (root / name).write_text(value, encoding="utf-8")


def test_managed_profile_requires_pins_and_preserves_explicit_permissions(tmp_path, monkeypatch):
    project = "scc-managed-test"
    monkeypatch.setenv("SCC_PROJECT", project)
    monkeypatch.setenv("SCC_STACK_PROFILE", "managed")
    laptop = dict(display_name="Laptop", base_url="https://laptop.invalid", api_key="sample")
    server = dict(laptop, display_name="Server", expected_device_id=DEVICE, allow_commands=True)
    prepare(tmp_path, project, {"laptop": laptop, "server": server})
    with pytest.raises(ValueError, match="pinned Device ID"):
        entrypoint.settings(tmp_path)
    laptop["expected_device_id"] = DEVICE
    prepare(tmp_path, project, {"laptop": laptop, "server": server})
    configured = entrypoint.settings(tmp_path).connections
    assert not configured["laptop"].allow_commands
    assert configured["server"].allow_commands
    assert configured["laptop"].expected_device_id == DEVICE


def test_demo_profile_keeps_pinned_endpoints_and_command_access(tmp_path, monkeypatch):
    project = "scc-a4-dev"
    monkeypatch.setenv("SCC_PROJECT", project)
    monkeypatch.delenv("SCC_STACK_PROFILE", raising=False)
    connections = {
        f"demo-{letter}": {
            "display_name": f"Demo {letter}",
            "base_url": f"http://syncthing-{letter}:8384",
            "api_key": "sample",
        }
        for letter in "ab"
    }
    connections["demo-a"]["base_url"] = "https://other.invalid"
    prepare(tmp_path, project, connections)
    with pytest.raises(ValueError, match="demo endpoint"):
        entrypoint.settings(tmp_path)
    connections["demo-a"]["base_url"] = "http://syncthing-a:8384"
    prepare(tmp_path, project, connections)
    configured = entrypoint.settings(tmp_path).connections
    assert all(connection.allow_commands for connection in configured.values())
