"""Local trust boundary and interruption metadata, without test publisher keys in product."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/installer"))
import update  # noqa: E402


@pytest.mark.parametrize(
    "name",
    [
        "../SCC",
        "a/../b",
        "/tmp/file",
        "D:/folder",
        "folder//key",
        "kit\\runner",
        "bad:stream",
        "aux.dat",
        "kit/LPT1",
        "kit/name.",
    ],
)
def test_member_cannot_escape_or_alias(name):
    assert not update.safe(name)


def test_platform_names():
    for name in ("python/pythonw.exe", "python/bin/python3.12", "SCC.command", "tls/a_1-2.py"):
        assert update.safe(name)


@pytest.mark.parametrize("field", ["active", "trial"])
def test_cannot_select_path_outside_release(tmp_path, field):
    (tmp_path / "update.json").write_text(json.dumps({field: "../bad"}))
    with pytest.raises(ValueError):
        update.read(tmp_path)


def test_absent_journal_keeps_original_launcher(tmp_path):
    assert update.route(tmp_path, tmp_path / "kit", None) is None
    with pytest.raises(ValueError):
        update.route(tmp_path, tmp_path / "kit", "expired")
