"""Handover safety at restart, including partial local state."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/installer"))
import transfer  # noqa: E402


@pytest.fixture
def state(tmp_path):
    return SimpleNamespace(
        home=tmp_path, role=None, role_file=tmp_path / "role", write=Path.write_bytes
    )


def test_code_survives_reopen_and_detects_typo(state):
    code = transfer.receive_code(state)
    assert transfer.receive_code(state) == code
    printed = " ".join(code[i : i + 4] for i in range(0, len(code), 4))
    assert transfer.decode_key(printed.lower()) == (state.home / "recipient.key").read_bytes()
    for bad in ["", code + "A", "0" + code[1:], code[:-1] + ("B" if code[-1] == "A" else "A")]:
        with pytest.raises(ValueError):
            transfer.decode_key(bad)


@pytest.mark.parametrize(
    "filename",
    [
        "database",
        "database.key",
        "role",
        "outgoing.sccmove",
        "incoming.sccmove",
        "received",
        "lan-device.json",
        "local-source.json",
        "center-backups",
        "agent",
        "update.json",
    ],
)
def test_cannot_receive_in_used_profile(state, filename):
    (state.home / filename).touch()
    with pytest.raises(ValueError):
        transfer.receive_code(state)
    assert not (state.home / "recipient.key").exists()


def test_sender_crash_before_role_change(state):
    state.role = "center"
    state.role_file.write_bytes(b"center")
    (state.home / "outgoing.sccmove").write_bytes(b"sealed")
    assert transfer.resume(state)
    assert state.stage == state.role == "retired"
    assert state.role_file.read_bytes() == b"retired"
    assert transfer.resume(state)
    (state.home / "outgoing.sccmove").unlink()
    assert transfer.resume(state)
    assert state.stage == "failed" and state.operation == "send_failed"


def test_uncertain_shutdown_never_allows_download_or_execution(state):
    (state.home / "database").mkdir()
    (state.home / "database/postmaster.pid").touch()
    (state.home / "outgoing.sccmove").touch()
    assert transfer.resume(state)
    assert state.stage == "failed" and state.operation == "send_failed"


def test_invalid_recipient_key_not_regenerated(state):
    path = state.home / "recipient.key"
    path.write_bytes(b"partial")
    with pytest.raises(ValueError):
        transfer.receive_code(state)
    assert path.read_bytes() == b"partial"


def test_user_content_and_temporary_grants_not_copied():
    tables = transfer.tables()
    assert {
        "app_users",
        "sync_rules",
        "access_audit",
        "folders",
        "folder_grants",
        "direct_folders",
    } <= tables.keys()
    assert not {"direct_transfers", "device_inventories", "file_uploads"} & tables.keys()
