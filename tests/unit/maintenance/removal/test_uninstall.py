"""Destructive paths are exercised only on generated, temporary kits."""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/installer"))
import removal  # noqa: E402


@pytest.fixture
def kit(tmp_path):
    root = tmp_path.resolve() / "SCC"
    files = {}
    for name in (removal.PYTHON, removal.BUTTON, "launcher.py", "maintenance.py", "ui/index.html"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        files[name] = removal.digest(path)
    path = root / "manifest.json"
    path.write_text(json.dumps({"files": files}))
    return root, removal.digest(path)


@pytest.mark.parametrize(
    "problem", ["extra", "missing", "changed", "unknown", "directory", "manifest", "hardlink"]
)
def test_changed_installation_refused(kit, problem):
    root, sha = kit
    files = removal.verify(root, sha)
    assert files["manifest.json"] == sha
    app = root / "launcher.py"
    if problem == "extra":
        (root / "ui/notes.txt").write_text("mine")
    elif problem == "missing":
        (root / removal.BUTTON).unlink()
    elif problem == "changed":
        app.write_bytes(b"foreign")
    elif problem == "unknown":
        (root / "mine").mkdir()
    elif problem == "directory":
        (root / "ui/unknown").mkdir()
    elif problem == "manifest":
        (root / "manifest.json").write_text("{}")
    else:
        os.link(app, root.parent / "other")
    with pytest.raises(ValueError):
        removal.verify(root, sha)
    assert app.exists()


def test_link_never_followed(kit):
    root, sha = kit
    other = root.parent / "private"
    path = root / "launcher.py"
    path.rename(other)
    try:
        path.symlink_to(other)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError):
        removal.verify(root, sha)
    assert other.read_bytes() == b"fixture"


def test_login_item_belongs_to_different_installation(tmp_path):
    path = tmp_path / "login"
    assert not removal.startup(path, b"own")
    path.write_bytes(b"foreign")
    with pytest.raises(ValueError):
        removal.startup(path, b"own")
    assert path.read_bytes() == b"foreign"


def test_handoff_requires_release(tmp_path):
    (tmp_path / "instance.lock").touch()
    with removal.locked(tmp_path), pytest.raises(OSError), removal.locked(tmp_path):
        pytest.fail("Simultaneous use")


@pytest.mark.parametrize("file", ["session", "database/postmaster.pid"])
def test_running_profile_blocks_completion(tmp_path, file):
    path = tmp_path / file
    path.parent.mkdir(exist_ok=True)
    path.touch()
    with pytest.raises(ValueError):
        removal.verify_stopped(tmp_path)


def test_partial_cleanup_validates_remaining_files(kit, monkeypatch):
    root, sha = kit
    files = removal.verify(root, sha)
    home = root.parent / "profile"
    home.mkdir()
    job = dict(home=str(home), role="device", builds={str(root): files})
    previous = dict(id="a" * 32, roots=[str(root)], role="device", manifests={str(root): sha})
    removal.atomic(home / removal.PENDING, previous)
    stage = root.with_name(".scc-removing-" + previous["id"])
    root.rename(stage)
    (stage / "launcher.py").unlink()
    extra = stage / "ui/notes"
    extra.write_bytes(b"mine")
    with pytest.raises(ValueError):
        removal.previous_cleanup(job)
    assert extra.read_bytes() == b"mine"
    extra.unlink()
    monkeypatch.setattr(removal, "idle", lambda root, files: None)
    removal.previous_cleanup(job)
    assert not stage.exists()


def test_different_confirmation_on_startup_change():
    assert removal.fingerprint({"enabled": True}) != removal.fingerprint({"enabled": False})


@pytest.mark.parametrize(
    "name",
    [
        "../private/file",
        "python/../../other",
        "/absolute",
        "C:/user",
        "python\\..\\data",
        "python/name:stream",
        "python/./local",
    ],
)
def test_invalid_ledger_never_reaches_external_directory(name):
    with pytest.raises(ValueError):
        removal.directories({name: "0" * 64})


def test_session_held_by_reader(tmp_path, monkeypatch):
    path = tmp_path / "session"
    path.write_bytes(b"own")
    attempts = []
    unlink = Path.unlink

    def transient(target):
        attempts.append(target)
        if len(attempts) == 1:
            error = PermissionError()
            error.winerror = 32
            raise error
        unlink(target)

    monkeypatch.setattr(Path, "unlink", transient)
    removal.close_session(path, "own")
    assert attempts == [path, path] and not path.exists()


def test_never_unlink_changed_session(tmp_path):
    path = tmp_path / "session"
    path.write_bytes(b"another")
    with pytest.raises(ValueError):
        removal.close_session(path, "own")
    assert path.read_bytes() == b"another"


def test_cleanup_rejects_foreign_cache_file(tmp_path):
    root, ledger = removal.cache_paths(tmp_path.resolve())
    root.mkdir()
    (root / "removal.py").write_bytes(b"changed")
    removal.atomic(ledger, {"removal.py": "0" * 64})
    with pytest.raises(ValueError):
        removal.clean_cache(tmp_path.resolve())
    assert (root / "removal.py").read_bytes() == b"changed"
