"""Read-only handoff retries must not mask corrupt data or the first failure."""

import errno
import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[3]
URL = b"http://127.0.0.1:23456/setup/#" + b"x" * 43


def load(relative):
    spec = importlib.util.spec_from_file_location("session_test", ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def access_error(code):
    error = PermissionError("test denial")
    error.winerror = code
    return error


@pytest.mark.parametrize("code", [5, 32, 33])
def test_transient_windows_denial(code):
    reader = load("deploy/installer/session_file.py")
    path = Mock()
    path.read_bytes.side_effect = [access_error(code), URL]
    with patch.object(reader.time, "sleep") as pause:
        assert reader.read_session(path) == URL.decode()
        pause.assert_called_once()


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_crt_reports_errno_instead_of_winerror(platform):
    reader = load("deploy/installer/session_file.py")
    path = Mock()
    path.read_bytes.side_effect = [PermissionError(errno.EACCES, "denied"), URL]
    with patch.object(reader.sys, "platform", platform), patch.object(reader.time, "sleep"):
        if platform == "win32":
            assert reader.read_session(path) == URL.decode()
        else:
            with pytest.raises(PermissionError):
                reader.read_session(path)


def test_denial_is_bounded_and_unrelated_error_is_immediate():
    reader = load("deploy/installer/session_file.py")
    path = Mock()
    error = access_error(5)
    path.read_bytes.side_effect = error
    with pytest.raises(PermissionError) as raised:
        reader.read_session(path, timeout=0)
    assert raised.value is error
    path.read_bytes.side_effect = access_error(42)
    with pytest.raises(PermissionError):
        reader.read_session(path)
    assert path.read_bytes.call_count == 2


@pytest.mark.parametrize(
    "bad",
    [
        URL + b"\n",
        URL.replace(b"127.0.0.1", b"example.invalid"),
        URL.replace(b"23456", b"65536"),
        URL[:-1],
        URL + b"\xff",
    ],
)
def test_invalid_handoff_does_not_disclose_contents(bad, tmp_path):
    reader = load("deploy/installer/session_file.py")
    path = tmp_path / "session"
    path.write_bytes(bad)
    with pytest.raises(ValueError, match="^Invalid local session$"):
        reader.read_session(path)


def test_failed_shutdown_preserves_first_error(tmp_path):
    check = load("tests/integration/installer/check_package.py")
    failure = access_error(5)
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired("launcher", 2), 0]
    with (
        patch.object(check.subprocess, "Popen") as start,
        patch.object(check, "read_session", side_effect=failure),
    ):
        start.return_value.__enter__.return_value = process
        with pytest.raises(PermissionError) as raised, check.run(tmp_path, tmp_path / "test"):
            pytest.fail("A failed read cannot produce a live session")
    assert raised.value is failure
    assert failure.__notes__ == ["Secondary shutdown error: TimeoutExpired"]
    process.terminate.assert_called_once()


def test_stop_rechecks_ownership_after_windows_crt_denial(tmp_path):
    removal = load("deploy/installer/removal.py")
    path = tmp_path / "session"
    path.write_bytes(URL)
    denial = PermissionError(errno.EACCES, "locked")
    with (
        patch.object(removal.sys, "platform", "win32"),
        patch.object(Path, "read_bytes", side_effect=[denial, URL]),
        patch.object(removal.time, "sleep") as pause,
    ):
        removal.close_session(path, URL.decode())
    pause.assert_called_once()
    assert not path.exists()


def test_stop_never_deletes_replacement_after_denial(tmp_path):
    removal = load("deploy/installer/removal.py")
    path = tmp_path / "session"
    path.write_bytes(URL)
    denial = PermissionError(errno.EACCES, "locked")
    read = Path.read_bytes

    def when_unlocked(_):
        path.write_bytes(b"replacement")

    def only_first_read_locked():
        if read(path) == URL:
            raise denial
        return read(path)

    with (
        patch.object(removal.sys, "platform", "win32"),
        patch.object(Path, "read_bytes", side_effect=only_first_read_locked),
        patch.object(removal.time, "sleep", side_effect=when_unlocked),
        pytest.raises(ValueError, match="^Session changed$"),
    ):
        removal.close_session(path, URL.decode())
    assert path.read_bytes() == b"replacement"


@pytest.mark.parametrize(
    ("platform", "code", "end"),
    [("win32", None, 4), ("win32", 42, 0), ("darwin", None, 0)],
)
def test_stop_keeps_the_file_and_error_on_final_denial(tmp_path, platform, code, end):
    removal = load("deploy/installer/removal.py")
    path = tmp_path / "session"
    path.write_bytes(URL)
    denial = PermissionError(errno.EACCES, "locked")
    if code is not None:
        denial.winerror = code
    with (
        patch.object(removal.sys, "platform", platform),
        patch.object(Path, "read_bytes", side_effect=denial),
        patch.object(removal.time, "monotonic", side_effect=[0, end]),
        patch.object(removal.time, "sleep") as pause,
        pytest.raises(PermissionError) as raised,
    ):
        removal.close_session(path, URL.decode())
    pause.assert_not_called()
    assert raised.value is denial and path.read_bytes() == URL


def test_stop_tolerates_vanished_session(tmp_path):
    removal = load("deploy/installer/removal.py")
    path = tmp_path / "session"
    removal.close_session(path, URL.decode())
    assert not path.exists()
