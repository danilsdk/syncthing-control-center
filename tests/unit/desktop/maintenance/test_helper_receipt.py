"""Receipt channels must not be interchangeable."""

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/installer"))
import removal  # noqa: E402

ID = "a" * 32
REPLY = {"v": 1, "id": ID}


def test_windows_inventory_overlaps_reads_and_keeps_each_digest(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    files = [root / name for name in ("first", "second")]
    for path in files:
        path.write_text(path.name)
    original = removal.digest
    expected = {path.name: original(path) for path in files}
    both = threading.Barrier(2, timeout=5)

    def read(path):
        both.wait()
        return original(path)

    monkeypatch.setattr(removal, "WIN", True)
    monkeypatch.setattr(removal, "digest", read)
    assert removal.hashes(root) == expected


@pytest.mark.parametrize("windows", [False, True])
def test_inventory_refuses_changed_file_in_later_batch(tmp_path, monkeypatch, windows):
    root = tmp_path.resolve()
    monkeypatch.setattr(removal, "WIN", windows)
    for index in range(75):
        (root / str(index)).write_text(str(index))
    expected = {p.name: removal.digest(p) for p in root.iterdir()}
    assert removal.hashes(root) == expected
    original = removal.digest
    last = list(root.iterdir())[-1]

    def fail_one(path):
        if path == last:
            raise PermissionError("locked")
        return original(path)

    monkeypatch.setattr(removal, "digest", fail_one)
    with pytest.raises(PermissionError, match="locked"):
        removal.hashes(root)
    assert last.read_text() == last.name


def test_native_receipt_has_no_network_address():
    removal.validate_reply(REPLY, ID, True)
    removal.validate_reply(REPLY | {"port": 45000}, ID, False)
    with pytest.raises(ValueError):
        removal.validate_reply(REPLY, ID, False)
    with pytest.raises(ValueError):
        removal.validate_reply(REPLY | {"port": 45000}, ID, True)


@pytest.mark.parametrize(
    "change", [{"v": True}, {"v": 2}, {"id": "b" * 32}, {"url": "http://127.0.0.1:45000"}]
)
def test_foreign_helpers_are_refused(change):
    with pytest.raises(ValueError):
        removal.validate_reply(REPLY | change, ID, True)


@pytest.mark.parametrize("port", [True, "47000", -1, 0, 1023, 65536])
def test_invalid_port(port):
    with pytest.raises(ValueError):
        removal.validate_reply(REPLY | {"port": port}, ID, False)


def test_reject_modified_job_before_any_change(tmp_path):
    home = tmp_path.resolve()
    (home / "instance.lock").write_bytes(b"0")
    item = home / "startup"
    item.write_bytes(b"keep")
    job = dict(id=ID, home=str(home), item=str(item), payload="ff")
    pending = dict(id=ID, plan=removal.fingerprint(job), desktop=True)
    removal.atomic(home / removal.PENDING, pending)
    with pytest.raises(ValueError, match="Stale confirmation"):
        removal.execute(job | {"payload": "00"})
    (home / "desktop.json").write_bytes(b"present")
    with pytest.raises(ValueError, match="Desktop still active"):
        removal.execute(job)
    assert item.read_bytes() == b"keep"
    assert not (home / removal.RECEIPT).exists()


def test_private_receipt_requires_profile_generation_and_complete_transaction(tmp_path):
    home = tmp_path.resolve()
    profile, generation = "b" * 32, "c" * 32
    (home / "desktop.id").write_text(profile, encoding="ascii")
    unknown = dict(v=1, id=ID, action="removal", status="unknown")
    assert removal.desktop_result(home, ID, profile, generation) == unknown
    record = dict(v=1, id=ID, profile=profile, generation=generation, status="retained")
    path = home / removal.RECEIPT
    removal.atomic(path, record)
    assert removal.desktop_result(home, ID, profile, generation) == unknown | {"status": "retained"}
    assert removal.desktop_result(home, ID, profile, "d" * 32) == unknown
    assert removal.desktop_result(home, ID, "e" * 32, generation) == unknown
    assert removal.desktop_result(home, "f" * 32, profile, generation)["status"] == "unknown"
    pending = home / removal.PENDING
    pending.touch()
    assert removal.desktop_result(home, ID, profile, generation) == unknown
    pending.unlink()
    path.write_bytes(b'{"v":1,' + path.read_bytes()[1:])
    assert removal.desktop_result(home, ID, profile, generation) == unknown
    removal.atomic(path, record | {"port": 4000})
    assert removal.desktop_result(home, ID, profile, generation) == unknown
