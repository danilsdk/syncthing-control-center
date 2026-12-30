"""No real session or Syncthing. Exercise the write boundary on a private disk."""

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.contracts.errors import AppError
from fastapi import HTTPException
from starlette.datastructures import Headers

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "deploy/installer"), str(ROOT)]
try:
    from desktop import import_storage as storage
    from desktop import imports
finally:
    del sys.path[:2]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    source = tmp_path / "import-demo" / "договор.txt"
    source.parent.mkdir()
    source.write_bytes(b"first!")
    folder = tmp_path / "target"
    folder.mkdir()
    state = SimpleNamespace(
        isolated=True,
        home=tmp_path,
        stage="ready",
        role="center",
        api=object(),
        hub=object(),
        desktop=SimpleNamespace(window="one", authorized=lambda _: True),
        revision=1,
        owner=SimpleNamespace(id=uuid4()),
    )
    request = SimpleNamespace(
        headers=Headers({"x-scc-setup": "desktop-v1"}), cookies={"scc_session": "first"}
    )
    copy = str(uuid4())

    @contextmanager
    def scope(state, selected, *, writing=False):
        assert selected == copy
        yield storage.Root(folder), state.revision, dict(copy=copy), lambda: None

    monkeypatch.setattr(imports, "scope", scope)
    monkeypatch.setattr(imports, "progress", lambda *_: None)
    instance = imports.Imports(state, lambda _: state.owner)

    def act(action, **kwargs):
        return instance.act(request, action, dict(copy=copy, **kwargs))

    return SimpleNamespace(
        state=state,
        request=request,
        act=act,
        source=source,
        target=folder / source.name,
        instance=instance,
    )


def test_confirmation_is_exact_and_one_use(lab):
    ticket = lab.act("pick")
    assert ticket["state"] == "selected" and ticket["size"] == 6 and not lab.target.exists()
    for wrong in (False, 1, "true", None):
        with pytest.raises(HTTPException) as error:
            lab.act("publish", id=ticket["id"], confirm_write=wrong)
        assert error.value.status_code == 403
    assert not lab.target.exists()
    result = lab.act("publish", id=ticket["id"], confirm_write=True)
    assert result["state"] == "published" and result["verified"] is False
    assert lab.act("status")["last"] == result
    assert lab.target.read_bytes() == b"first!"
    with pytest.raises(HTTPException):
        lab.act("publish", id=ticket["id"], confirm_write=True)
    with pytest.raises(HTTPException) as conflict:
        lab.act("pick")
    assert conflict.value.detail == "file_exists"


@pytest.mark.parametrize(
    "change",
    [
        "window",
        "role",
        "account",
        "session",
        "expired",
        "revision",
        "cancel",
        "other_pick",
        "replaced",
        "modified",
        "operation",
        "directory",
    ],
)
def test_change_invalidates_selection(lab, monkeypatch, change):
    ticket = lab.act("pick")
    if change == "window":
        lab.state.desktop.window = "two"
    if change == "role":
        lab.state.role = "device"
    if change == "account":
        lab.state.owner.id = uuid4()
    if change == "session":
        lab.request.cookies["scc_session"] = "different"
    if change == "expired":
        monkeypatch.setattr(imports, "monotonic", lambda: float("inf"))
    if change == "revision":
        lab.state.revision += 1
    if change == "cancel":
        assert lab.act("cancel", id=ticket["id"])["state"] == "cancelled"
    if change == "other_pick":
        lab.act("pick")
    if change == "modified":
        lab.source.write_bytes(b"second")
    if change == "replaced":
        lab.source.rename(lab.source.with_suffix(".old"))
        lab.source.write_bytes(b"first!")
    if change == "operation":
        lab.state.operation = "updating"
    if change == "directory":
        lab.source.unlink()
        lab.source.mkdir()
    with pytest.raises((HTTPException, ValueError)):
        lab.act("publish", id=ticket["id"], confirm_write=True)
    assert not lab.target.exists()


def test_untrusted_input_is_rejected(lab):
    with pytest.raises(HTTPException):
        lab.act("pick", path="foreign.txt")
    lab.source.write_bytes(b"\0")
    with pytest.raises(HTTPException):
        lab.act("pick")
    lab.source.write_bytes(b"first!")
    os.link(lab.source, lab.state.home / "other")
    with pytest.raises(HTTPException):
        lab.act("pick")
    with pytest.raises(ValueError):
        storage.destination(storage.Root(lab.target.parent), "../other.txt", 1)


def test_link_never_selects_a_file(lab):
    other = lab.source.rename(lab.state.home / "other.txt")
    try:
        lab.source.symlink_to(other)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError):
        lab.act("pick")


@pytest.mark.parametrize("failure", ["cancel", "io", "conflict", "full", "changed_temp"])
def test_failure_never_publishes_partial_data(lab, monkeypatch, failure):
    root = storage.Root(lab.target.parent)

    def fail(*_):
        raise OSError("interrupted")

    def check():
        if failure == "cancel":
            raise ValueError
        if failure == "conflict":
            lab.target.write_bytes(b"other")
        if failure == "changed_temp":
            (temp,) = root.path.glob(".syncthing.*.tmp")
            temp.write_bytes(b"other!")

    if failure == "io":
        monkeypatch.setattr(storage.os, "fsync", fail)
    if failure == "full":
        monkeypatch.setattr(storage.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    # open_target translates an I/O failure to storage_unavailable on POSIX.
    errors = {
        "cancel": ValueError,
        "io": OSError if os.name == "nt" else AppError,
        "conflict": HTTPException,
        "full": HTTPException,
        "changed_temp": (OSError, ValueError) if os.name == "nt" else ValueError,
    }
    with pytest.raises(errors[failure]) as caught:
        storage.publish(root, lab.target.name, b"first!", check)
    if failure == "io" and os.name != "nt":
        assert caught.value.code == "storage_unavailable"
    if failure == "conflict":
        assert lab.target.read_bytes() == b"other"
    else:
        assert not lab.target.exists()
    assert not list(root.path.glob(".syncthing.*.tmp"))


@pytest.mark.parametrize("field", ["peer", "mode", "path", "device"])
def test_actual_syncthing_scope_must_match(lab, monkeypatch, field):
    values = dict(device="self", path=str(lab.target.parent), mode="sendreceive", peer="peer")
    binding = dict(
        folder="demo",
        path=values["path"],
        source=dict(device_id="self", node_id=str(uuid4())),
        target=dict(device_id="peer"),
    )
    lab.state.source = SimpleNamespace(
        problem=False, settings=SimpleNamespace(expected_device_id="self")
    )
    adapter = SimpleNamespace(
        file_scope=lambda _: (
            values["device"],
            values["path"],
            values["mode"],
            {values["peer"]},
            1,
        ),
        close=lambda: None,
    )
    monkeypatch.setattr(imports, "configured_connection", lambda *_: None)
    monkeypatch.setattr(imports, "AgentFileAdapter", lambda *_, **kw: adapter)
    imports.observed(lab.state, binding)
    values[field] = "unexpected"
    with pytest.raises(ValueError):
        imports.observed(lab.state, binding)


@pytest.mark.parametrize("when", ["dialog", "publication", "logout", "source"])
def test_expire_inside_operation(lab, monkeypatch, when):
    if when == "dialog":

        def pick(_):
            lab.instance.invalidate()
            return lab.source

        monkeypatch.setattr(imports.file_picker, "pick", pick)
        with pytest.raises((HTTPException, ValueError)):
            lab.act("pick")
        assert lab.instance.pending is None
        return
    ticket = lab.act("pick")
    if when == "logout":
        lab.instance.invalidate()
    if when in {"publication", "source"}:
        original = storage.os.fsync

        def flush(fd):
            original(fd)
            if when == "source":
                lab.source.write_bytes(b"second")
            else:
                lab.instance.invalidate()

        monkeypatch.setattr(storage.os, "fsync", flush)
    with pytest.raises(HTTPException) as error:
        lab.act("publish", id=ticket["id"], confirm_write=True)
    assert error.value.detail == ("selection_changed" if when == "source" else "selection_expired")
    assert not lab.target.exists()
    assert not list(lab.target.parent.glob(".syncthing.*.tmp"))


@pytest.mark.parametrize(
    "source,peer,expected",
    [
        ("match", "match", True),
        ("match", "stale", False),
        ("stale", "match", False),
        ("match", "mismatch", False),
        ("missing", "match", False),
        ("match", "missing", False),
    ],
)
def test_two_fresh_matches_required(source, peer, expected):
    from desktop.import_progress import summarize

    receipt = dict(ignore_rules=False, local_device="local", peer_device="remote")

    def check(device, status):
        result = SimpleNamespace(
            current=status != "stale", result="match" if status == "stale" else status
        )
        return SimpleNamespace(
            device_id=device, content_check=None if status == "missing" else result
        )

    version = SimpleNamespace(
        id=uuid4(),
        recipients=[check("local", source), check("remote", peer), check("outsider", "match")],
    )
    result = summarize(receipt, version)
    assert result["independent"] is expected
    assert result["version"] == str(version.id)
    assert summarize(receipt)["observation"] == "pending"
    receipt["ignore_rules"] = True
    assert summarize(receipt)["observation"] == "unavailable"
