"""A Windows path outside the system code page must never address a different profile."""

import importlib.util
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[4] / "deploy/installer/desktop/windows_paths.py"
SPEC = importlib.util.spec_from_file_location("windows_paths", SOURCE)
paths = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(paths)


def test_native_profile_is_preserved(monkeypatch):
    name = Path("центр 1")
    monkeypatch.setattr(paths, "short_path", lambda _: pytest.fail("unexpected alias"))
    assert paths.postgres_home(name, "cp1251") == name
    assert paths.postgres_home(name, "utf-8") == name
    assert not paths.representable(name, "cp1252")


def test_requires_existing_alias_of_same_profile(monkeypatch):
    name, alias = Path("центр 1"), Path("CENTER~1")
    monkeypatch.setattr(paths, "short_path", lambda _: alias)
    monkeypatch.setattr(Path, "samefile", lambda a, b: a == name and b == alias)
    assert paths.postgres_home(name, "cp1252") == alias
    monkeypatch.setattr(Path, "samefile", lambda a, b: False)
    with pytest.raises(paths.UnsupportedProfilePath):
        paths.postgres_home(name, "cp1252")


@pytest.mark.parametrize("alias", [None, Path("центр 1")])
def test_no_lossy_fallback(monkeypatch, alias):
    monkeypatch.setattr(paths, "short_path", lambda _: alias)
    with pytest.raises(paths.UnsupportedProfilePath):
        paths.postgres_home(Path("центр 1"), "cp1252")
