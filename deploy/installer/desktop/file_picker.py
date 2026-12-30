"""Local selection only. The page never supplies a path or the file contents."""

import os
import subprocess
import sys
from pathlib import Path


def _windows():
    import ctypes as c
    from ctypes import wintypes as w

    class OpenFileName(c.Structure):
        _fields_ = [
            ("size", w.DWORD),
            ("owner", w.HWND),
            ("instance", w.HINSTANCE),
            ("filter", w.LPCWSTR),
            ("custom", w.LPWSTR),
            ("custom_size", w.DWORD),
            ("index", w.DWORD),
            ("file", w.LPWSTR),
            ("capacity", w.DWORD),
            ("title_file", w.LPWSTR),
            ("title_size", w.DWORD),
            ("start", w.LPCWSTR),
            ("prompt", w.LPCWSTR),
            ("flags", w.DWORD),
            ("offset", w.WORD),
            ("extension", w.WORD),
            ("default", w.LPCWSTR),
            ("data", w.LPARAM),
            ("hook", c.c_void_p),
            ("template", w.LPCWSTR),
            ("reserved", c.c_void_p),
            ("reserved2", w.DWORD),
            ("extra", w.DWORD),
        ]

    ole = c.windll.ole32
    if ole.CoInitializeEx(None, 2) not in (0, 1):
        raise OSError("File picker unavailable")
    try:
        path = c.create_unicode_buffer(32768)
        dialog = OpenFileName(
            size=c.sizeof(OpenFileName),
            file=c.cast(path, w.LPWSTR),
            capacity=len(path),
            prompt="Выберите один файл для добавления в папку SCC",
            filter="Файлы SCC\0*.txt;*.pdf;*.jpg;*.jpeg;*.png;*.webp;*.heic;*.heif\0\0",
            # Explorer, no shortcuts, no recent list, existing file and directory,
            # hide the read-only checkbox, don't change the process directory.
            flags=0x80000 | 0x100000 | 0x2000000 | 0x1000 | 0x800 | 0x4 | 0x8,
        )
        dialogs = c.windll.comdlg32
        if dialogs.GetOpenFileNameW(c.byref(dialog)):
            return Path(path.value)
        if dialogs.CommDlgExtendedError():
            raise OSError("File picker failed")
        return None
    finally:
        ole.CoUninitialize()


def pick(state):
    if state.isolated:
        # A controlled fixture, never a path chosen by the caller.
        directory = state.home / "import-demo"
        if not directory.exists():
            return None
        if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
            raise ValueError
        files = list(directory.iterdir())
        if len(files) > 1:
            raise ValueError
        return files[0] if files else None
    if os.name == "nt":
        return _windows()
    if sys.platform == "darwin":
        result = subprocess.run(
            [
                "/usr/bin/osascript",
                "-l",
                "JavaScript",
                "-e",
                """ObjC.import('AppKit')
                const panel = $.NSOpenPanel.openPanel
                panel.canChooseDirectories = false
                panel.allowsMultipleSelection = false
                panel.resolvesAliases = false
                panel.message = 'Выберите один файл для добавления в папку SCC'
                panel.runModal === $.NSModalResponseOK ? ObjC.unwrap(panel.URL.path) : ''""",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=True,
        )
        value = result.stdout.decode().removesuffix("\n")
        return Path(value) if value else None
    raise OSError("Unsupported file picker")
