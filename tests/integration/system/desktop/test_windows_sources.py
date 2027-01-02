"""Verify that the access-denial test can only touch its own disposable copy."""

import importlib.util
import os
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "sources", Path(__file__).with_name("check_windows_sources.py")
)
sources = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sources)


@pytest.mark.parametrize("name", ["personal", "other/scc-sources-test"])
def test_refuse_other_directory(name, tmp_path, monkeypatch):
    monkeypatch.setattr(sources.tempfile, "gettempdir", lambda: str(tmp_path))
    work = tmp_path / name
    work.mkdir(parents=True)
    with pytest.raises(ValueError, match="disposable"), sources.denied_copy(work):
        pytest.fail("unexpected profile access")
    assert not list(work.iterdir())


def test_restore_original_after_denial_and_error(tmp_path, monkeypatch):
    monkeypatch.setattr(sources.tempfile, "gettempdir", lambda: str(tmp_path))
    work = tmp_path.resolve() / "scc-sources-test"
    config = work / "пользователь 1/Syncthing/config.xml"
    config.parent.mkdir(parents=True)
    config.write_bytes(b"fixture")
    original = config.stat()
    with pytest.raises(RuntimeError, match="interrupted"), sources.denied_copy(work):
        assert config.stat().st_ino != original.st_ino
        # Root can read mode 000. The fixture checks the mode even in that case.
        if os.name == "nt" or os.geteuid() != 0:
            with pytest.raises(PermissionError):
                config.read_bytes()
        raise RuntimeError("interrupted")
    assert config.stat().st_ino == original.st_ino
    assert config.stat().st_mode == original.st_mode
    assert config.read_bytes() == b"fixture"
    assert list(work.iterdir()) == [config.parent.parent]
