"""Exercise the actual common dialog on a private non-interactive Windows desktop."""

import ctypes
import os
import secrets
import sys
import tempfile
import threading
import time
from ctypes import wintypes as w
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "deploy/installer"))
from desktop import file_picker  # noqa: E402


def exercise(expected):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPVOID, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID]
    user.CreateDesktopW.restype = w.HANDLE
    user.SetThreadDesktop.argtypes = [w.HANDLE]
    user.CloseDesktop.argtypes = [w.HANDLE]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user.SendMessageTimeoutW.argtypes = [
        w.HWND,
        w.UINT,
        w.WPARAM,
        w.LPARAM,
        w.UINT,
        w.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    enum = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumThreadWindows.argtypes = [w.DWORD, enum, w.LPARAM]
    user.EnumChildWindows.argtypes = [w.HWND, enum, w.LPARAM]
    user.GetDlgCtrlID.argtypes = [w.HWND]
    user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    # Never switch the user's active desktop or send input to unrelated windows.
    desktop = user.CreateDesktopW("scc-" + secrets.token_hex(16), None, None, 0, 0x00FF, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    results = []

    def select():
        if not user.SetThreadDesktop(desktop):
            raise ctypes.WinError(ctypes.get_last_error())
        results.append(file_picker.pick(SimpleNamespace(isolated=False)))

    worker = threading.Thread(target=select, daemon=True)
    windows = []

    @enum
    def find(hwnd, _):
        pid = w.DWORD()
        tid = user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != os.getpid() or tid != worker.native_id:
            return True
        title = ctypes.create_unicode_buffer(128)
        user.GetWindowTextW(hwnd, title, len(title))
        if title.value == "Выберите один файл для добавления в папку SCC":
            windows.append(hwnd)
        return True

    try:
        worker.start()
        deadline = time.monotonic() + 15
        while worker.is_alive() and not windows and time.monotonic() < deadline:
            user.EnumThreadWindows(worker.native_id, find, 0)
            worker.join(0.05)
        (dialog,) = windows
        if expected is not None:
            edits = []

            @enum
            def identify(hwnd, _):
                buf = ctypes.create_unicode_buffer(128)
                user.GetClassNameW(hwnd, buf, len(buf))
                if buf.value == "Edit" and user.GetDlgCtrlID(hwnd) in (0x047C, 0x0480):
                    edits.append(hwnd)
                return True

            user.EnumChildWindows(dialog, identify, 0)
            (edit,) = edits
            text = ctypes.create_unicode_buffer(str(expected))
            # Set the filename edit control without touching the keyboard or clipboard.
            result = ctypes.c_size_t()
            sent = user.SendMessageTimeoutW(
                edit, 0x000C, 0, ctypes.addressof(text), 2, 3000, ctypes.byref(result)
            )
            if not sent or not result.value:
                raise RuntimeError("The test filename field is unavailable")
        user.PostMessageW(dialog, 0x0111, 1 if expected else 2, 0)
        worker.join(15)
        assert not worker.is_alive() and results == [expected]
    finally:
        if worker.is_alive() and windows:
            user.PostMessageW(windows[0], 0x0111, 2, 0)
            worker.join(2)
        user.CloseDesktop(desktop)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows required")
    before = Path.cwd()
    with tempfile.TemporaryDirectory() as work:
        demo = Path(work).resolve() / "пример 1.txt"
        demo.write_bytes(b"demo")
        exercise(None)
        print("Windows cancellation OK", flush=True)
        exercise(demo)
        assert before == Path.cwd() and demo.read_bytes() == b"demo"
        print("Windows file selection, spaces, Unicode and unchanged working directory OK")
