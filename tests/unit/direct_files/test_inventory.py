"""Inventory proofs never depend on file length alone or a successful HTTP call."""

import hashlib
import os
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.agents import inventory_protocol as wire
from app.contracts.interfaces import AdapterError
from app.delivery.local_versions import changes
from pydantic import ValidationError

from agent.files import LocalFiles, Root
from agent.inventory import Scans, collect


def request():
    return wire.InventoryPlan(
        folder_id="common",
        device_id="-".join(["ABCDEFG"] * 8),
        peer_ids=(),
        request_id=uuid4(),
        revision=1,
        folder_uuid=uuid4(),
    )


def reader(path):
    root = Root(path.resolve())

    @contextmanager
    def directory(_plan):
        with root.open() as opened:
            yield opened

    return SimpleNamespace(directory=directory)


def test_same_size_and_mtime_replacement_and_two_missing_scans(tmp_path):
    device, plan = reader(tmp_path), request()
    path = tmp_path / "Документ.txt"
    path.write_bytes(b"first")
    ts = path.stat().st_mtime_ns
    report, before = collect(device, plan, None)
    assert report.pending == (path.name,) and not report.files
    report, before = collect(device, plan, before)
    assert report.status == "complete"
    assert report.files[0].sha256 == hashlib.sha256(b"first").hexdigest()
    assert "first" not in report.model_dump_json()
    path.write_bytes(b"other")
    os.utime(path, ns=(ts, ts))
    report, before = collect(device, plan, before)
    assert report.pending == (path.name,) and not report.files
    report, before = collect(device, plan, before)
    assert report.files[0].sha256 == hashlib.sha256(b"other").hexdigest()
    path.unlink()
    report, before = collect(device, plan, before)
    assert report.status == "settling" and report.pending == (path.name,)
    report, before = collect(device, plan, before)
    assert report.status == "complete" and not report.files and not report.pending


def test_replaced_directory_cannot_report_deletion(tmp_path):
    path = tmp_path / "fixture"
    path.mkdir()
    device = reader(path)
    path.rename(tmp_path / "old")
    path.mkdir()
    report, before = collect(device, request(), {})
    assert report.status == "unavailable" and before is None


def test_unsupported_hidden_zero_length_and_multilink(tmp_path):
    (tmp_path / ".private.txt").write_bytes(b"excluded")
    (tmp_path / "outside.ini").write_bytes(b"excluded")
    (tmp_path / "open.txt").touch()
    regular = tmp_path / "copy.txt"
    regular.write_bytes(b"do not follow")
    os.link(regular, tmp_path / "another.txt")
    device = reader(tmp_path)
    _, cache = collect(device, request(), None)
    report, _ = collect(device, request(), cache)
    assert not report.files
    assert set(report.pending) == {"copy.txt", "another.txt", "open.txt"}


def test_overflow_is_not_an_empty_snapshot(tmp_path):
    for i in range(101):
        (tmp_path / f"{i}.txt").touch()
    report, before = collect(reader(tmp_path), request(), {})
    assert report.status == "limit" and before is None


def test_tracking_needs_explicit_local_folder_selection(tmp_path):
    assert not LocalFiles(roots={"common": tmp_path}).track
    with pytest.raises(ValidationError):
        LocalFiles(roots={"common": tmp_path}, track=("other",))


def test_periodic_pass_cannot_starve_and_event_loss_resets_cursor():
    scans = Scans()
    allowed = set("abcdefg")
    events = SimpleNamespace(events=[SimpleNamespace(id=1, syncthing_folder_id="g")])
    source = SimpleNamespace(read_events=lambda *a, **k: events)
    assert scans.schedule(allowed, source) == ("a", "b", "c", "g")
    assert scans.schedule(allowed, source) == ("d", "e", "f", "g")

    def fail(*args, **kwargs):
        raise AdapterError("session_changed")

    source.read_events = fail
    assert scans.schedule(allowed, source) == ("g",)
    assert scans.cursor == 0
    assert scans.schedule(set(), source) == ()


def test_folder_revision_and_revocation_clear_local_baseline(tmp_path):
    plan = request()
    sent = []
    center = SimpleNamespace(inventory_plans=lambda _: (plan,), report_inventory=sent.append)
    device = reader(tmp_path)
    device.center = center
    device.config = LocalFiles(roots={"common": tmp_path}, track=("common",))
    source = SimpleNamespace(read_events=lambda *a, **k: SimpleNamespace(events=()))
    scans = Scans()
    (tmp_path / "example.txt").write_bytes(b"hello")
    scans.poll(device, {"common"}, source)
    plan = plan.model_copy(update={"revision": 2})
    scans.poll(device, {"common"}, source)
    assert all(r.status == "initial" for r in sent)
    scans.poll(device, set(), source)
    assert not scans.previous and len(sent) == 2


def sample(data, when=10, status="complete"):
    return SimpleNamespace(files=data, observed_at=when, status=status)


NAME = "test.txt"
OLD = [10, "0" * 64]
NEW = [10, "1" * 64]


def diff(snapshots, uploading=()):
    row = SimpleNamespace(size=10, sha256=OLD[1], discovered_at=5)
    return changes({NAME: row}, snapshots, {1, 2}, set(uploading))


@pytest.mark.parametrize(
    "other",
    [
        {},
        {2: sample({}, 4)},
        {2: sample({}, status="unavailable")},
        {2: sample({}, status="initial")},
        {2: sample({}, status="limit")},
        {2: sample({NAME: None}, status="settling")},
    ],
)
def test_stale_partial_or_missing_snapshots_cannot_end_a_version(other):
    assert diff({1: sample({})} | other) == ({}, {})


def test_conflicts_replacement_deletion_and_web_race():
    assert diff({1: sample({NAME: OLD}), 2: sample({NAME: NEW})}) == ({}, {})
    both = {i: sample({NAME: NEW}) for i in (1, 2)}
    removed, added = diff(both)
    assert set(removed) == {NAME} and added == {NAME: tuple(NEW)}
    assert diff(both, [NAME]) == ({}, {})
    assert changes({}, both, {1, 2}, {NAME}) == ({}, {})
    assert changes({}, both, {1, 2}, set()) == ({}, {NAME: tuple(NEW)})
    removed, added = diff({1: sample({}), 2: sample({})})
    assert set(removed) == {NAME} and not added
