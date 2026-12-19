"""The adapter admits only the topology fields of a Syncthing configuration."""

from copy import deepcopy

import pytest

from app.syncthing_adapter import HttpSyncthingAdapter

from .test_client import DEVICE, Clock, Source, connection

A = "-".join(["AAAAAAA"] * 8)
B = "-".join(["BBBBBBB"] * 8)


@pytest.fixture
def source():
    return Source()


@pytest.fixture
def adapter(source):
    return HttpSyncthingAdapter(
        connection(), expected_device_id=DEVICE, clock=Clock(), transport=source
    )


def test_folder_configuration_extracts_only_valid_membership(source, adapter):
    folder = deepcopy(source.folders[0])
    folder.update(
        type="sendonly",
        devices=[
            {"deviceID": B, "encryptionPassword": "synthetic-secret"},
            {"deviceID": A},
            {"deviceID": B},
        ],
    )
    source.folders = [folder]

    (result,) = adapter.list_folders()

    assert result.device_ids == (A, B) and result.mode == "sendonly"
    assert "synthetic-secret" not in result.model_dump_json()
    assert folder["path"] not in result.model_dump_json()


@pytest.mark.parametrize("devices", [None, [{}], [{"deviceID": "bad-id"}], {"deviceID": A}])
def test_unknown_membership_does_not_replace_valid_folder_state(source, adapter, devices):
    folder = deepcopy(source.folders[0])
    folder.update(type="future-mode", devices=devices, paused=True)
    source.folders = [folder]

    (result,) = adapter.list_folders()

    assert result.device_ids is result.mode is None and result.paused


def test_empty_membership_is_distinct_from_unknown_membership(source, adapter):
    source.folders = [source.folders[0] | {"devices": []}]
    assert adapter.list_folders()[0].device_ids == ()
