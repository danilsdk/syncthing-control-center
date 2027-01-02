"""Incoming data are never trusted on the basis of request headers alone."""

import asyncio
import errno
import io
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from starlette.datastructures import Headers

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/installer"))
import update  # noqa: E402


class Upload:
    def __init__(self, chunks, *lengths, **extra):
        self.started = False
        self.chunks = chunks
        self.headers = Headers(
            raw=[(b"content-length", str(n).encode()) for n in lengths]
            + [(k.replace("_", "-").encode(), v.encode()) for k, v in extra.items()]
        )

    async def stream(self):
        self.started = True
        for data in self.chunks:
            if isinstance(data, BaseException):
                raise data
            yield data


def receive(home, request, build=None):
    return asyncio.run(update.receive_package(request, home, home / "old", build))


@pytest.mark.parametrize(
    "lengths,headers,build",
    [
        ([], {}, None),
        ([3, 3], {}, None),
        ([0], {}, None),
        (["03"], {}, None),
        (["+3"], {}, None),
        ([update.LIMIT + 1], {}, None),
        ([3], {"transfer_encoding": "chunked"}, None),
        ([3], {"content_encoding": "gzip"}, None),
        ([3], {}, "a" * 63),
        ([3], {}, "X" * 64),
    ],
)
def test_refuse_before_body(tmp_path, lengths, headers, build):
    request = Upload([b"abc"], *lengths, **headers)
    with pytest.raises(ValueError):
        receive(tmp_path, request, build)
    assert not request.started and not list(tmp_path.iterdir())


def test_disk_reserve_before_upload(monkeypatch, tmp_path):
    request = Upload([b"abc"], 3)
    monkeypatch.setattr(
        update.shutil, "disk_usage", lambda _: SimpleNamespace(free=update.RESERVE + 2)
    )
    with pytest.raises(update.NoSpace):
        receive(tmp_path, request)
    assert not request.started and not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "chunks,error",
    [
        ([b"ab", b""], ValueError),
        ([b"ab", b"cd"], ValueError),
        ([b"ab", ConnectionError()], ConnectionError),
        ([b"ab", asyncio.CancelledError()], asyncio.CancelledError),
        ([b"ab", OSError(errno.ENOSPC, "full")], update.NoSpace),
    ],
)
def test_partial_request_is_discarded(monkeypatch, tmp_path, chunks, error):
    monkeypatch.setattr(update, "package", lambda *args: pytest.fail("partial package verified"))
    with pytest.raises(error):
        receive(tmp_path, Upload(chunks, 3))
    assert not list(tmp_path.iterdir())


def test_verification_uses_same_file_and_build(monkeypatch, tmp_path):
    files = []

    def verify(home, root, stream, build):
        files.append(stream)
        assert home == tmp_path and root == home / "old" and build == "0" * 64
        assert stream.fileno() >= 0
        stream.seek(0)
        return stream.read()

    monkeypatch.setattr(update, "package", verify)
    assert receive(tmp_path, Upload([b"a", b"bc", b""], 3), "0" * 64) == b"abc"
    assert files[0].closed and not list(tmp_path.iterdir())


@pytest.mark.parametrize("requests", [1, 3])
def test_cancellation_waits_for_running_verifier(monkeypatch, tmp_path, requests):
    ready, finish = threading.Event(), threading.Event()
    files = []

    def verify(home, root, stream, build):
        files.append(stream)
        ready.set()
        assert finish.wait(5)
        assert not stream.closed

    async def cancel():
        work = asyncio.create_task(update.receive_package(Upload([b"a"], 1), tmp_path, None, None))
        try:
            assert await asyncio.to_thread(ready.wait, 5)
            for _ in range(requests):
                work.cancel()
                # Let the cancellation reach the upload while the verifier
                # still holds the file. Do not cancel the task from wait().
                done, _ = await asyncio.wait({work}, timeout=0.05)
                assert not done and not files[0].closed
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await work

    monkeypatch.setattr(update, "package", verify)
    asyncio.run(cancel())
    assert files[0].closed and not list(tmp_path.iterdir())


def archive():
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("manifest.json", b"{}")
        z.writestr("publisher.sig", bytes(64))
        z.writestr("nested/item", b"test")
    return stream


def test_preflight_validates_directory_before_zipfile(monkeypatch):
    stream = archive()
    update.check_index(stream)
    assert stream.tell() == 0
    with ZipFile(stream) as z:
        assert z.read("nested/item") == b"test"
    monkeypatch.setattr(update, "INDEX_LIMIT", 50)
    with pytest.raises(ValueError):
        update.check_index(stream)


@pytest.mark.parametrize(
    "offset,data", [(-20, b"\x00"), (-14, b"\x02\x00\x02\x00"), (-42, b"PK\x06\x07"), (-2, b"\x01")]
)
def test_inconsistent_or_noncanonical_directory(offset, data):
    stream = archive()
    stream.seek(offset, 2)
    stream.write(data)
    with pytest.raises(ValueError):
        update.check_index(stream)


def test_legacy_and_desktop_contract():
    legacy = {"files": {}}
    old = {"files": {update.CHANNEL: "hash"}}
    metadata = {"kind": "core", "host": 1, "protocol": 1, "profile": 1}
    desktop = dict(old, compatibility=metadata)
    assert update.compatible(legacy, legacy)
    assert update.compatible(legacy, desktop)
    assert update.compatible(old, desktop)
    assert update.compatible(desktop, desktop)
    assert not update.compatible(desktop, old)
    assert not update.compatible(old, legacy)
    assert not update.compatible(legacy, dict(legacy, compatibility=metadata))
    for changed in (
        {"kind": "host"},
        {"host": 2},
        {"protocol": True},
        {"profile": 0},
        {"unknown": 1},
    ):
        invalid = dict(desktop, compatibility=metadata | changed)
        assert not update.compatible(desktop, invalid)
        assert not update.compatible(invalid, desktop)
