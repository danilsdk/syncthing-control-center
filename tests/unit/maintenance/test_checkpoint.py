"""Cold snapshots never require a user profile or a running database."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

MODULE = Path(__file__).resolve().parents[3] / "deploy/installer/maintenance.py"
spec = importlib.util.spec_from_file_location("local_maintenance", MODULE)
maintenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maintenance)


def open_center(home, build=1, writer=Path.write_bytes):
    versions = {"syncthing-control-center": "0.1.0.dev0", "postgres": "postgres (PostgreSQL) 17.11"}
    manifest = home / "manifest.json"
    manifest.write_text(json.dumps(dict(versions=versions, files={"wheel": build})))
    return maintenance.Maintenance(home, manifest, writer)


def initialize(home):
    (home / "database/empty").mkdir(parents=True)
    (home / "database/PG_VERSION").write_bytes(b"17\n")
    (home / "database.key").write_bytes(b"key")
    (home / "role").write_bytes(b"center")
    (home / "local-source.json").write_bytes(b"pinned")


def test_no_copy_until_build_changes_then_retry_preserves_original(tmp_path):
    service = open_center(tmp_path)
    service.before_start()
    initialize(tmp_path)
    service.ready()
    same = open_center(tmp_path)
    same.before_start()
    assert same.status()["copies"] == {}
    for name in ("share-demo", "local-sync", "Syncthing", ".config"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "ignored").write_bytes(b"ignored")
    for name in ("session", "postgres.log", "unrelated"):
        (tmp_path / name).write_bytes(b"ignored")
    updated = open_center(tmp_path, 2)
    assert updated.build != service.build
    updated.before_start()
    (archive,) = updated.directory.glob("*.zip")
    with ZipFile(archive) as backup:
        record = json.loads(backup.read("checkpoint.json"))
        assert record["previous"] == service.build and record["target"] == updated.build
        assert set(backup.namelist()) == {
            "database/",
            "database/PG_VERSION",
            "database/empty/",
            "database.key",
            "role",
            "local-source.json",
            "checkpoint.json",
        }
        for path, digest in record["files"].items():
            assert hashlib.sha256(backup.read(path)).hexdigest() == digest
    (tmp_path / "database/new").write_bytes(b"after migration")
    retry = open_center(tmp_path, 2)
    retry.before_start()
    assert list(retry.directory.glob("*.zip")) == [archive]
    assert retry.state["build"] == service.build
    with ZipFile(archive) as backup:
        assert "database/new" not in backup.namelist()
    archive.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="damaged"):
        open_center(tmp_path, 2).before_start()


def test_legacy_and_manual_rotation_are_independent(tmp_path):
    initialize(tmp_path)
    service = open_center(tmp_path)
    service.before_start()
    service.ready()
    old = service.state["copies"]["update"]
    for _ in range(3):
        service.request()
        service.request()
        service = open_center(tmp_path)
        assert service.status()["queued"]
        service.before_start()
        assert not service.status()["queued"]
        assert service.state["copies"]["update"] == old
        assert len(list(service.directory.glob("*.zip"))) == 2
    manual = service.state["copies"]["manual"]
    old_path = service.archive(old)
    old_path.write_bytes(b"unrecognized")
    newer = open_center(tmp_path, 3)
    newer.before_start()
    newer.ready()
    assert newer.state["copies"]["manual"] == manual
    assert old_path.read_bytes() == b"unrecognized"
    newer.archive(manual).unlink()
    assert newer.status()["copies"]["manual"] is None


@pytest.mark.parametrize("reason", ["running", "wrong_major", "hardlink", "missing_key"])
def test_block_unsafe_copy(tmp_path, reason):
    initialize(tmp_path)
    service = open_center(tmp_path)
    data = tmp_path / "database"
    if reason == "running":
        (data / "postmaster.pid").touch()
    elif reason == "wrong_major":
        (data / "PG_VERSION").write_bytes(b"16")
    elif reason == "hardlink":
        os.link(tmp_path / "role", data / "link")
    else:
        (tmp_path / "database.key").unlink()
    with pytest.raises((ValueError, OSError)):
        service.before_start()
    assert not list(service.directory.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="symlink creation may require privileges")
@pytest.mark.parametrize("name", ["database/link", "center-backups", "local-source.json"])
def test_never_follow_links(tmp_path, name):
    home = tmp_path / "home"
    initialize(home)
    link = home / name
    link.unlink(missing_ok=True)
    link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        open_center(home).before_start()
    assert not (tmp_path / "state.json").exists()


def test_failed_publication_preserves_last_good_and_request(tmp_path):
    initialize(tmp_path)
    service = open_center(tmp_path)
    service.before_start()
    service.ready()
    service.request()
    files = set(service.directory.iterdir())

    def disk_full(*args):
        raise OSError("no space")

    with pytest.raises(OSError, match="no space"):
        open_center(tmp_path, 2, disk_full).before_start()
    retry = open_center(tmp_path, 2)
    assert retry.state == service.state and retry.status()["queued"]
    assert files == set(service.directory.iterdir())
    retry.before_start()
    assert not retry.status()["queued"]
    assert set(retry.status()["copies"]) == {"update"}


def test_copy_stops_if_database_starts_during_write(tmp_path, monkeypatch):
    initialize(tmp_path)
    service = open_center(tmp_path)
    real = maintenance.os.fsync

    def start_database(fd):
        real(fd)
        (tmp_path / "database/postmaster.pid").touch()

    monkeypatch.setattr(maintenance.os, "fsync", start_database)
    with pytest.raises(ValueError, match="Stop PostgreSQL"):
        service.before_start()
    assert not list(service.directory.iterdir())
