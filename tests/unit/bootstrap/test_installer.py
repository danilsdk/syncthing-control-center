"""Packaging contract and isolated setup. No developer profile or PostgreSQL required."""

import errno
import importlib.util
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
INSTALLER = ROOT / "deploy/installer"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_previous_port_must_be_occupied_before_restart():
    check = load("installer_check", ROOT / "tests/integration/installer/check_package.py")
    check.time = SimpleNamespace(monotonic=Mock(return_value=10), sleep=Mock())
    check.sys = SimpleNamespace(platform="darwin")
    listener = Mock()
    address = (check.HOST, 12345)
    listener.bind.side_effect = [OSError(errno.EADDRINUSE, "busy"), None]
    check.occupy_previous_port(listener, address[1])
    assert [item.args for item in listener.bind.call_args_list] == [(address,), (address,)]
    listener.listen.assert_called_once_with()
    listener.setsockopt.assert_called_once_with(
        check.socket.SOL_SOCKET, check.socket.SO_REUSEADDR, 1
    )


@pytest.mark.parametrize("reason", [errno.EACCES, errno.EADDRINUSE])
def test_previous_port_does_not_hide_unavailable_listener(reason):
    check = load("installer_check", ROOT / "tests/integration/installer/check_package.py")
    check.time = SimpleNamespace(monotonic=Mock(side_effect=[0, 100]), sleep=Mock())
    listener = Mock()
    listener.bind.side_effect = OSError(reason, "unavailable")
    with pytest.raises(OSError) as exc:
        check.occupy_previous_port(listener, 12345)
    assert exc.value.errno == reason
    listener.listen.assert_not_called()
    check.time.sleep.assert_not_called()


def test_namespace_modules_required_in_every_wheel(tmp_path):
    builder = load("installer_build", ROOT / "scripts/build_installer.py")
    project = tomllib.loads((ROOT / "backend/pyproject.toml").read_text(encoding="utf-8"))
    find = project["tool"]["setuptools"]["packages"]["find"]
    assert find["namespaces"] and "app.*" in find["include"]
    for missing in builder.REQUIRED:
        wheel = tmp_path / "incomplete.whl"
        with ZipFile(wheel, "w") as archive:
            for path in builder.REQUIRED - {missing}:
                archive.writestr(path, b"")
        with pytest.raises(ValueError, match=missing):
            builder.verify_wheel(wheel)


@pytest.fixture
def stack(monkeypatch):
    runtime = load("runtime", ROOT / "deploy/compose/image/runtime.py")
    monkeypatch.setitem(sys.modules, "runtime", runtime)
    module = load("local_stack", INSTALLER / "local_stack.py")
    monkeypatch.setitem(sys.modules, "local_stack", module)
    return module


def test_autostart_only_changes_own_entry(tmp_path, monkeypatch, stack):
    entry = tmp_path / "startup" / "entry"
    monkeypatch.setattr(stack, "autostart", lambda: (entry, b"scc"))
    stack.set_autostart(True)
    stack.set_autostart(True)
    assert entry.read_bytes() == b"scc"
    stack.set_autostart(False)
    assert not entry.exists()
    entry.write_bytes(b"other")
    for flag in (True, False):
        with pytest.raises(FileExistsError):
            stack.set_autostart(flag)
    assert entry.read_bytes() == b"other"


def test_existing_profile_without_key_is_preserved(tmp_path, stack):
    db = tmp_path / "database"
    db.mkdir()
    original = db / "PG_VERSION"
    original.write_bytes(b"17")
    with pytest.raises(RuntimeError, match="existing profile"):
        stack.Cluster(tmp_path).init()
    assert original.read_bytes() == b"17"
    assert not (tmp_path / "database.key").exists()


def test_setup_is_local_protected_and_single_use(stack, monkeypatch):
    panel = load("panel", INSTALLER / "panel.py")
    origin = "http://127.0.0.1:8501"
    state = SimpleNamespace(
        token="test-local-token",
        origin=origin,
        stage="owner",
        role="center",
        isolated=True,
        db=object(),
        lifespan=None,
        observe=lambda: None,
        failure=None,
    )
    create = Mock()
    monkeypatch.setattr(panel, "create_administrator", create)
    app = panel.create_panel(state, Mock())
    headers = {"origin": origin, "x-scc-setup": state.token}
    with TestClient(app, base_url=origin, client=("127.0.0.1", 1234)) as client:
        assert client.get("/setup/state").status_code == 403
        assert client.get("/setup/state", headers=headers).json()["stage"] == "owner"
        for key in ("host", "origin", "x-scc-setup"):
            assert (
                client.post("/setup/owner", headers={**headers, key: "invalid"}).status_code == 403
            )
        assert not create.called
        payload = {"login": "admin", "password": "for-unit-tests-only"}
        response = client.post("/setup/owner", json=payload, headers=headers)
        assert response.json() == {"stage": "ready"}
        assert client.post("/setup/owner", json=payload, headers=headers).status_code == 409
        create.assert_called_once_with(state.db, "admin", payload["password"])
        assert client.post("/setup/enable", headers=headers).status_code == 409
    with TestClient(app, base_url=origin, client=("192.0.2.2", 1234)) as remote:
        assert remote.get("/setup/state", headers=headers).status_code == 403
