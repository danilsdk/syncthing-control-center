"""Drive only the native SCC folder dialog on this test thread. No folder is shared."""

import ctypes
import os
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path


def select(target):
    from folder_choice import _windows

    user = ctypes.WinDLL("user32", use_last_error=True)
    thread = ctypes.windll.kernel32.GetCurrentThreadId()
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumThreadWindows.argtypes = [wintypes.DWORD, callback, wintypes.LPARAM]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPCWSTR,
    ]
    user.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    closed = threading.Event()
    started = time.monotonic()
    selected = None

    @callback
    def inspect(hwnd, unused):
        nonlocal selected
        kind = ctypes.create_unicode_buffer(50)
        user.GetClassNameW(hwnd, kind, len(kind))
        if kind.value != "#32770":
            return True
        now = time.monotonic()
        if target is None or now - started > 12:
            user.PostMessageW(hwnd, 0x111, 2, 0)
        elif selected is None:
            # BFFM_SETSELECTIONW. The only possible input is our own demo directory.
            user.SendMessageW(hwnd, 0x400 + 103, 1, str(target))
            selected = time.monotonic()
        elif now - selected > 0.6:
            user.PostMessageW(hwnd, 0x111, 1, 0)
        return False

    def driver():
        while not closed.wait(0.25):
            user.EnumThreadWindows(thread, inspect, 0)

    helper = threading.Thread(target=driver, daemon=True)
    helper.start()
    try:
        # Only compare the result. Never read or modify the returned path.
        assert _windows() == target
    finally:
        closed.set()
        helper.join(2)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows x64 required")
    kit = Path(sys.argv[1]).resolve(strict=True)
    sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
    with tempfile.TemporaryDirectory(prefix="scc-native-picker-") as work:
        demo = Path(work) / "Данные SCC 例"
        demo.mkdir()
        select(None)
        select(demo)
        assert not list(demo.iterdir())
        print("Windows folder dialog: cancellation and exact Unicode path OK")
