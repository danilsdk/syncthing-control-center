"""Only the local, user-initiated picker can choose an SCC directory."""

import os
import subprocess
import sys
import unicodedata
from pathlib import Path

from app.registry.resolver import configured_connection
from app.syncthing_adapter.provisioning import LocalEndpoint, ProvisioningAdapter
from local_stack import ROOT


def _windows(prompt="Выберите папку для обмена через SCC"):
    import ctypes as c
    from ctypes import wintypes as w

    class BrowseInfo(c.Structure):
        _fields_ = [
            ("owner", w.HWND),
            ("root", c.c_void_p),
            ("display", w.LPWSTR),
            ("title", w.LPCWSTR),
            ("flags", w.UINT),
            ("callback", c.c_void_p),
            ("data", w.LPARAM),
            ("image", c.c_int),
        ]

    ole = c.windll.ole32
    shell = c.windll.shell32
    if ole.CoInitializeEx(None, 2) not in (0, 1):
        raise OSError("Folder picker unavailable")
    try:
        display = c.create_unicode_buffer(260)
        info = BrowseInfo(
            None, None, c.cast(display, w.LPWSTR), prompt, 0x41
        )
        browse = shell.SHBrowseForFolderW
        browse.restype = c.c_void_p
        item = browse(c.byref(info))
        if not item:
            return None
        try:
            path = c.create_unicode_buffer(32768)
            if not shell.SHGetPathFromIDListEx(c.c_void_p(item), path, len(path), 0):
                raise OSError("Folder picker failed")
            return Path(path.value)
        finally:
            ole.CoTaskMemFree(c.c_void_p(item))
    finally:
        ole.CoUninitialize()


def _overlap(first, second):
    # APFS may be case insensitive even though PosixPath comparisons are not.
    def parts(path):
        return tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)

    left, right = parts(first), parts(second)
    length = min(len(left), len(right))
    return left[:length] == right[:length]


def pick(state, *, save_copy=False):
    if state.isolated:
        # A controlled test profile never opens UI or accepts a path from the browser.
        path = state.home / ("download-demo" if save_copy else "share-demo")
        if path.is_symlink() or path.is_junction() or not path.is_dir():
            raise ValueError
        return path
    if sys.platform == "win32":
        path = _windows("Выберите папку для сохранения копии файла") if save_copy else _windows()
    elif sys.platform == "darwin":
        prompt = (
            "Выберите папку для сохранения копии файла"
            if save_copy else "Выберите папку для обмена через SCC"
        )
        selection = subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                f'POSIX path of (choose folder with prompt "{prompt}")',
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=False,
        )
        if selection.returncode:
            return None
        path = Path(selection.stdout.decode("utf-8").removesuffix("\n"))
    else:
        raise OSError("Unsupported folder picker")
    return checked_directory(state, path) if path is not None else None


def checked_directory(state, path):
    if state.isolated:
        if (
            path.parent != state.home
            or path.is_symlink()
            or path.is_junction()
            or not path.is_dir()
        ):
            raise ValueError
        return path
    if not path.is_absolute() or path.drive.startswith("\\\\") or not path.is_dir():
        raise ValueError
    # Keep keys, database files and the distribution out of both source and target.
    home = Path.home().resolve()
    selected = path.resolve(strict=True)
    protected = [ROOT, state.home, *state.source.paths.values(), home / ".ssh", home / ".gnupg"]
    protected.append(home / ("AppData" if os.name == "nt" else "Library"))
    if home.is_relative_to(selected) or selected == Path(selected.anchor):
        raise ValueError
    for private in protected:
        private = private.resolve()
        if _overlap(selected, private):
            raise ValueError
    return path


def suggested_directory(state):
    # Never derive a filesystem name from the remote label or a browser value.
    parent = state.home if state.isolated else Path.home().resolve(strict=True)
    for n in range(1, 101):
        path = parent / ("SCC Sync" if n == 1 else f"SCC Sync ({n})")
        if not os.path.lexists(path):
            return path
    return None


def registered_directory(state, node_id, folder_id):
    client = adapter(state, node_id)
    try:
        folder = next(
            (f for f in client.local_inventory().folders if f.folder_id == folder_id), None
        )
        if not folder or not folder.basic:
            raise ValueError
        return checked_directory(state, Path(folder.path))
    finally:
        client.close()


def adapter(state, node_id):
    source = state.source
    if not source.settings or source.problem:
        raise ValueError
    connection = configured_connection(source.settings, node_id)
    # A private, short-lived adapter, never installed in the observer or registry.
    return ProvisioningAdapter(
        connection.model_copy(update={"allow_commands": True}),
        expected_device_id=source.settings.expected_device_id,
    )


def endpoint(state, choice, path, permitted):
    return LocalEndpoint(choice, path, adapter(state, choice.node_id), permitted)
