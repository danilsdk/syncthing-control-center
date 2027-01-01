"""Reproduce the WebView2 cleanup race on real disposable files."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from check_window import remove_profile


def check(work):
    home = work / "profile"
    home.mkdir()
    cache = home / "cache"
    cache.mkdir()
    child = cache / "expired-entry"
    child.touch()
    unlink = os.unlink
    removed = []

    def competing_unlink(path, *args, **kwargs):
        if Path(path).name == child.name and not removed:
            unlink(child)
            removed.append(child)
        return unlink(path, *args, **kwargs)

    with patch.object(os, "unlink", competing_unlink):
        remove_profile(home)
    assert removed == [child] and not home.exists()
    try:
        remove_profile(home)
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("A missing test root must fail")

    home.mkdir()
    (home / "locked").touch()
    with (
        patch.object(os, "unlink", side_effect=PermissionError) as blocked,
        patch("check_window.time.sleep"),
    ):
        try:
            remove_profile(home)
        except PermissionError:
            assert blocked.call_count == 20
        else:
            raise AssertionError("A persistent lock must fail")
    assert (home / "locked").is_file()
    remove_profile(home)
    print("Child disappearance tolerated, absent root and persistent lock reported")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    with tempfile.TemporaryDirectory(prefix="scc-window-cleanup-") as directory:
        check(Path(directory).resolve())
