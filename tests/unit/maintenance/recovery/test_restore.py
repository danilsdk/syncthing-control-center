"""Untrusted ZIP metadata and interrupted filesystem transitions."""

import json
import stat
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/installer"))
import maintenance  # noqa: E402
import recovery  # noqa: E402


@pytest.fixture
def copy(tmp_path):
    home = tmp_path
    manifest = home / "manifest.json"
    manifest.write_text(json.dumps({"versions": {"postgres": "PostgreSQL 17.11"}}))
    service = maintenance.Maintenance(home, manifest, Path.write_bytes)
    for name in ("global", "pg_wal", "base"):
        (home / "database" / name).mkdir(parents=True)
    (home / "database/global/pg_control").write_bytes(b"fixture")
    (home / "database/PG_VERSION").write_bytes(b"17\n")
    (home / "database.key").write_bytes(b"password")
    (home / "role").write_bytes(b"center")
    service.before_start()
    return service


def extract(service, path):
    path.mkdir()
    recovery.inspect(service, "update", service.state["copies"]["update"]["sha256"], path)


def test_archive_is_not_modified(copy, tmp_path):
    item = copy.state["copies"]["update"]
    extract(copy, tmp_path / "out")
    assert (tmp_path / "out/database/global/pg_control").read_bytes() == b"fixture"
    assert maintenance.digest(copy.archive(item)) == item["sha256"]
    copy.archive(item).write_bytes(b"bad")
    assert not recovery.choices(copy)["copies"][0]["compatible"]


@pytest.mark.parametrize(
    "name",
    [
        "database/../escaped",
        "database/file:stream",
        "database/link",
        "database/PG_version",
        "database/file.",
        "database/COM1",
        "database/postmaster.pid",
        "database/false",
        "/absolute",
        "database\\bad",
        "local-sync/config.xml",
    ],
)
def test_resigned_invalid_entry(copy, name, tmp_path):
    item = copy.state["copies"]["update"]
    path = copy.archive(item)
    with ZipFile(path, "a") as z:
        entry = ZipInfo(name)
        if name == "database/link":
            entry.external_attr = stat.S_IFLNK << 16
        z.writestr(entry, b"bad")
    item["sha256"] = maintenance.digest(path)
    path.rename(copy.archive(item))
    with pytest.raises(ValueError):
        extract(copy, tmp_path / "out")
    assert not list((tmp_path / "out").iterdir())


@pytest.mark.parametrize("phase", ["saving", "installing", "testing", "rejecting", "restoring"])
def test_replay_one_move(tmp_path, phase):
    for name in ("database", "database.key"):
        if name == "database":
            (tmp_path / name).mkdir()
        else:
            (tmp_path / name).write_bytes(b"old")
    tx = recovery.Switch(tmp_path, Path.write_bytes)
    tx.create()
    (tx.new / "database").mkdir()
    (tx.new / "database.key").write_bytes(b"new")
    tx.record("saving")
    (tmp_path / "database").rename(tx.old / "database")
    if phase != "saving":
        tx.move(tmp_path, tx.old)
        tx.record("installing")
        (tx.new / "database").rename(tmp_path / "database")
    if phase in ("testing", "rejecting", "restoring"):
        tx.apply()
    if phase in ("rejecting", "restoring"):
        tx.record("rejecting")
        (tmp_path / "database").rename(tx.rejected / "database")
    if phase == "restoring":
        tx.move(tmp_path, tx.rejected)
        tx.record("restoring")
        (tx.old / "database").rename(tmp_path / "database")
    resumed = recovery.Switch(tmp_path, Path.write_bytes)
    resumed.load()
    if phase not in {"rejecting", "restoring"}:
        resumed.apply()
        assert (tmp_path / "database.key").read_bytes() == b"new"
    resumed.rollback()
    assert (tmp_path / "database.key").read_bytes() == b"old"
    assert (tmp_path / "database").is_dir() and not tx.path.exists()
