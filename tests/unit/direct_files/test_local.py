"""Filesystem races and path validation for a device-owned verification."""

import hashlib
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.agents import files_protocol as wire
from app.contracts.errors import AppError

from agent import files

DEVICE = "-".join(["ABCDEFG"] * 8)


def plan():
    return wire.VerificationPlan(
        version_id=uuid4(),
        check_id=uuid4(),
        folder_id="shared",
        device_id=DEVICE,
        peer_ids=None,
        filename="local demo.txt",
        size=4,
        sha256=hashlib.sha256(b"test").hexdigest(),
    )


def worker(root, monkeypatch):
    @contextmanager
    def directory(*_args, **_kwargs):
        with files.Root(root).open() as directory:
            yield directory

    device = files.DeviceFiles.__new__(files.DeviceFiles)
    monkeypatch.setattr(device, "directory", directory)
    return device


def test_verifies_bytes_then_detects_a_same_size_replacement(tmp_path, monkeypatch):
    request = plan()
    path = tmp_path / request.filename
    path.write_bytes(b"test")
    device = worker(tmp_path, monkeypatch)
    assert device.verify(request).result == "match"
    path.write_bytes(b"nope")
    assert device.verify(request).result == "mismatch"
    path.unlink()
    assert device.verify(request).result == "unavailable"


def test_replacement_during_read_is_unavailable(tmp_path, monkeypatch):
    request = plan()
    path = tmp_path / request.filename
    path.write_bytes(b"test")
    substitute = tmp_path / "substitute.txt"
    substitute.write_bytes(b"test")
    device = worker(tmp_path, monkeypatch)
    if files.os.name == "nt":
        read_metadata = files.os.fstat

        def replace_before_final_check(fd):
            result = read_metadata(fd)
            if substitute.exists() and result.st_size == len(b"test"):
                # Windows can refuse renames of open files. The check then also
                # fails closed, without producing a match after the I/O error.
                substitute.replace(path)
            return result

        monkeypatch.setattr(files.os, "fstat", replace_before_final_check)
    else:
        from app.file_gateway.storage import FileDirectory

        stat_at = FileDirectory.stat
        checks = 0

        def replace_before_final_check(self, name):
            nonlocal checks
            checks += 1
            if checks == 2:
                substitute.replace(path)
            return stat_at(self, name)

        monkeypatch.setattr(FileDirectory, "stat", replace_before_final_check)
    assert device.verify(request).result == "unavailable"


def test_windows_snapshot_compares_timestamps_only_on_the_locked_handle(tmp_path, monkeypatch):
    request = plan()
    path = tmp_path / request.filename
    path.write_bytes(b"nope")
    read_metadata = files.os.fstat

    def handle_metadata(fd):
        info = read_metadata(fd)
        return SimpleNamespace(
            st_dev=info.st_dev,
            st_ino=info.st_ino,
            st_size=info.st_size,
            st_mode=info.st_mode,
            st_nlink=info.st_nlink,
            st_ctime_ns=info.st_ctime_ns,
            st_mtime_ns=info.st_mtime_ns + 100,
        )

    monkeypatch.setattr(files.os, "fstat", handle_metadata)
    if files.os.name != "nt":
        monkeypatch.setattr(files, "_windows_read", lambda target: target.open("rb"))
    metadata, contents = files.WindowsDirectory(files.Root(tmp_path)).snapshot(request.filename)
    assert contents == b"nope"
    assert metadata["sha256"] == hashlib.sha256(contents).hexdigest()


def test_root_replacement_fails_closed(tmp_path):
    path = tmp_path / "approved"
    path.mkdir()
    root = files.Root(path)
    path.rename(tmp_path / "old")
    path.mkdir()
    with pytest.raises(AppError):
        root.check()


@pytest.mark.parametrize(
    "filename", ["../outside.txt", "a.txt:other.txt", "CON.txt", ".hidden.txt"]
)
def test_visible_names_are_safe_on_both_platforms(filename):
    with pytest.raises(ValueError):
        wire.visible_name(filename)


def test_failed_reauthorization_does_not_publish(tmp_path, monkeypatch):
    request = plan()
    upload = wire.TransferPlan(
        **request.model_dump(exclude={"check_id", "filename"}),
        filename="test-0123456789abcdef.txt",
    )
    device = worker(tmp_path, monkeypatch)

    def rejected():
        from agent.center import CenterError

        raise CenterError(404)

    from agent.center import CenterError

    with pytest.raises(CenterError):
        device.write(upload, b"test", rejected)
    assert list(tmp_path.iterdir()) == []


def test_pending_read_change_never_reports_match(tmp_path, monkeypatch):
    path = tmp_path / "test-0123456789abcdef.txt"
    path.write_bytes(b"test")
    device = worker(tmp_path, monkeypatch)
    assert device.read(SimpleNamespace(filename=path.name, size=4, sha256="0" * 64)) is None


def test_storage_does_not_detach_an_unrelated_folder_with_the_same_external_id(monkeypatch):
    from app.agents import direct_files

    folder_id = uuid4()
    other_folder_id = uuid4()
    target = SimpleNamespace(syncthing_folder_id="shared")
    settings = SimpleNamespace(file_targets={other_folder_id: target})
    monkeypatch.setattr(direct_files, "folder", lambda *_: target)
    db = SimpleNamespace(get=lambda *_: None)
    view = direct_files.storage(db, folder_id, settings)
    assert not view.must_detach_server_copy
    assert direct_files.storage(db, other_folder_id, settings).must_detach_server_copy
