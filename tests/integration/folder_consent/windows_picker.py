"""Exercise the packaged Windows picker with a real shell item, without opening a dialog."""

import ctypes
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

kit = Path(sys.argv[1])
sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
from folder_choice import _overlap, _windows  # noqa: E402

shell = ctypes.windll.shell32
shell.ILCreateFromPathW.restype = ctypes.c_void_p
shell.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
with tempfile.TemporaryDirectory() as work:
    folder = Path(work).resolve() / "Выбор папки"
    folder.mkdir()
    with patch.object(shell, "SHBrowseForFolderW") as browse:
        browse.return_value = None
        assert _windows() is None
        browse.side_effect = lambda _: shell.ILCreateFromPathW(str(folder))
        assert _windows() == folder
    assert _overlap(folder, folder.parent)
    assert not _overlap(folder, folder.parent / "other")
print("Windows shell item, Unicode path and cancellation OK")
