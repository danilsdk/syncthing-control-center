"""A29 local folder preview. No working profiles or network calls."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from app.contracts.interfaces import AdapterError
from app.provisioning.preview import Selection, inspect_local, preview
from app.syncthing_adapter import HttpSyncthingAdapter
from app.syncthing_adapter.transport import Response

from .test_client import Source, connection

A, B, C = ("-".join([letter * 7] * 8) for letter in "ABC")


def device(identity, **extra):
    return {
        "deviceID": identity,
        "paused": False,
        "untrusted": False,
        "introducer": False,
        "autoAcceptFolders": False,
        **extra,
    }


def folder(directory, *members):
    return {
        "id": "reports",
        "label": "Reports",
        "type": "sendreceive",
        "paused": False,
        "path": str(directory),
        "filesystemType": "basic",
        "devices": [{"deviceID": key, "encryptionPassword": ""} for key in members],
    }


class Instance(Source):
    def __init__(self, identity):
        super().__init__()
        self.status["myID"] = identity
        self.devices = [device(identity)]
        self.folders = []
        self.after_read = None
        self.adapter = HttpSyncthingAdapter(
            connection(), expected_device_id=identity, transport=self
        )

    def request(self, method, path, **options):
        assert method == "GET"
        if path == "/rest/config/devices":
            if self.after_read:
                self.after_read(self.status)
            return Response(json.dumps(self.devices).encode(), "application/json", None)
        return super().request(method, path, **options)


class Pair:
    def __init__(self, directory):
        self.one, self.two = Instance(A), Instance(B)
        self.left = Selection(node_id=uuid4(), device_id=A, directory_id=uuid4())
        self.right = Selection(node_id=uuid4(), device_id=B, directory_id=uuid4())
        self.source = directory / "private-source"
        self.source.mkdir()
        self.target = directory / "private-target"

    def plan(self):
        return preview(
            inspect_local(
                self.one.adapter.local_inventory(), self.left, self.right, "reports", self.source
            ),
            inspect_local(
                self.two.adapter.local_inventory(), self.right, self.left, "reports", self.target
            ),
        )


@pytest.fixture
def pair(tmp_path):
    return Pair(tmp_path.resolve())


def test_clean_pair_and_nonempty_destination_require_separate_review(pair):
    (pair.source / "private-file").write_bytes(b"fixture")
    plan = pair.plan()
    assert not plan.blocked and not plan.needs_review(pair.plan())
    assert plan.source.steps == plan.target.steps == ("add_device", "create_folder")
    assert plan.source.warnings == ("nonempty_directory",)
    assert plan.target.directory.contents == "missing" and not pair.target.exists()
    assert "private-" not in repr(plan)
    pair.target.mkdir()
    empty = pair.plan()
    assert plan.needs_review(empty)
    pair.target.rename(pair.target.with_name("old"))
    pair.target.mkdir()
    assert empty.needs_review(pair.plan())
    (pair.target / "file").touch()
    changed = pair.plan()
    assert changed.target.warnings == ("nonempty_directory",)
    assert empty.needs_review(changed)


def test_existing_group_preserves_direction_and_detects_added_members(pair):
    pair.one.folders = [folder(pair.source, A) | {"type": "sendonly"}]
    original = pair.plan()
    assert original.source.steps == ("add_device", "add_member")
    assert original.source.mode == "sendonly"
    pair.one.devices.append(device(C))
    pair.one.folders[0]["devices"].append({"deviceID": C, "encryptionPassword": ""})
    after = pair.plan()
    assert original.needs_review(after)
    assert not after.blocked and after.source.members == (A, C)
    assert "other_members" in after.source.warnings
    pair.one.folders[0]["type"] = "receiveonly"
    assert "direction" in pair.plan().conflicts


def test_equal_ids_do_not_merge_unrelated_groups_and_shared_pair_has_no_steps(pair):
    pair.target.mkdir()
    pair.one.folders = [folder(pair.source, A)]
    pair.two.folders = [folder(pair.target, B)]
    assert "unconfirmed_group" in pair.plan().conflicts
    pair.one.devices.append(device(B))
    pair.two.devices.append(device(A))
    pair.one.folders = [folder(pair.source, A, B)]
    assert pair.plan().blocked
    pair.two.folders = [folder(pair.target, B, A)]
    known = pair.plan()
    assert not known.blocked and not known.source.steps and not known.target.steps


@pytest.mark.parametrize("flag", ["paused", "untrusted", "autoAcceptFolders", "introducer"])
def test_peer_policy_blocks_plan(pair, flag):
    pair.one.devices.append(device(B, **{flag: True}))
    assert "peer_policy" in pair.plan().source.conflicts


@pytest.mark.parametrize("relation", ["same", "child", "parent", "relative"])
def test_existing_path_and_nested_directories_are_not_available(pair, relation):
    assigned = {
        "same": pair.target,
        "child": pair.target / "sub",
        "parent": pair.target.parent,
        "relative": Path("relative"),
    }[relation]
    pair.two.folders = [folder(assigned, B) | {"id": "another"}]
    reason = "unresolved_path" if relation == "relative" else "path_in_use"
    assert reason in pair.plan().target.conflicts


def test_encrypted_folder_and_wrong_path_never_expose_private_fields(pair):
    raw = folder(pair.source, A)
    raw["devices"][0]["encryptionPassword"] = "synthetic-secret"
    pair.one.folders = [raw]
    state = pair.one.adapter.local_inventory()
    assert "synthetic-secret" not in repr(state) and "private-source" not in repr(state)
    assert "encrypted" in pair.plan().source.conflicts
    raw["path"] = str(pair.source.parent)
    assert "folder_id_in_use" in pair.plan().source.conflicts


def test_missing_folder_member_and_invalid_path_are_blocked(pair):
    pair.target.touch()
    pair.one.folders = [folder(pair.source, A, C)]
    plan = pair.plan()
    assert "directory_unavailable" in plan.target.conflicts
    assert "unknown_membership" in plan.source.conflicts
    pair.target = pair.source / ".." / "escape"
    assert pair.plan().blocked and "directory_unavailable" in pair.plan().target.conflicts


def test_different_approvals_or_wrong_node_cannot_be_combined(pair):
    one = pair.plan()
    pair.right = pair.right.model_copy(update={"directory_id": uuid4()})
    two = pair.plan()
    assert one.needs_review(two)
    with pytest.raises(ValueError):
        preview(one.source, two.target)
    with pytest.raises(ValueError):
        preview(one.source, replace(one.target, folder_id="unrelated"))
    pair.right = pair.left
    with pytest.raises(ValueError):
        pair.plan()


@pytest.mark.parametrize("failure", ["devices", "folder", "flag", "restarted", "identity"])
def test_unknown_evidence_is_never_an_empty_configuration(pair, failure):
    if failure == "devices":
        pair.two.devices *= 2
    if failure == "folder":
        pair.two.folders = [folder(pair.source, B) | {"type": "new-unknown"}]
    if failure == "flag":
        pair.two.devices[0]["paused"] = 0
    if failure == "restarted":
        pair.two.after_read = lambda status: status.update(startTime="2026-10-25T02:00:00Z")
    if failure == "identity":
        pair.two.after_read = lambda status: status.update(myID=C)
    with pytest.raises(AdapterError) as error:
        pair.plan()
    assert error.value.code == {
        "restarted": "session_changed",
        "identity": "identity_mismatch",
    }.get(failure, "invalid_response")


def test_new_source_cannot_claim_an_existing_destination_group(pair):
    pair.target.mkdir()
    pair.two.folders = [folder(pair.target, B)]
    assert "target_folder_in_use" in pair.plan().conflicts


def test_directory_aliases_are_not_accepted(pair):
    try:
        pair.target.symlink_to(pair.source, target_is_directory=True)
    except OSError:
        pytest.skip("This account cannot create a test directory link")
    assert "directory_unavailable" in pair.plan().target.conflicts
    pair.two.folders = [folder(pair.target, B) | {"id": "other"}]
    pair.target = pair.source
    assert "unresolved_path" in pair.plan().target.conflicts


def test_restart_or_lost_reply_does_not_confirm_a_previous_plan(pair):
    plan = pair.plan()
    pair.one.status["startTime"] = "2026-10-25T02:00:00Z"
    assert plan.needs_review(pair.plan())
    pair.two.closed = True
    with pytest.raises(AdapterError, match="unreachable"):
        pair.plan()
