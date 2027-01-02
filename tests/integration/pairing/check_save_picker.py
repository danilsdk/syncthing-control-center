"""Exercise the packaged Windows folder chooser on a private, non-interactive desktop."""

import argparse
import ctypes as c
import os
import secrets
import sys
import tempfile
import threading
import time
from ctypes import wintypes as w
from pathlib import Path
from types import SimpleNamespace


def choose(picker, expected):
    user = c.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = [w.LPCWSTR, w.LPVOID, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID]
    user.CreateDesktopW.restype = w.HANDLE
    user.SetThreadDesktop.argtypes = [w.HANDLE]
    user.CloseDesktop.argtypes = [w.HANDLE]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
    user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user.SendMessageTimeoutW.argtypes = [
        w.HWND,
        w.UINT,
        w.WPARAM,
        w.LPARAM,
        w.UINT,
        w.UINT,
        c.POINTER(c.c_size_t),
    ]
    enum = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumThreadWindows.argtypes = [w.DWORD, enum, w.LPARAM]
    user.EnumChildWindows.argtypes = [w.HWND, enum, w.LPARAM]
    prompt = "Выберите папку для сохранения копии файла"
    desktop = user.CreateDesktopW("scc-" + secrets.token_hex(16), None, None, 0, 0x00FF, None)
    if not desktop:
        raise c.WinError(c.get_last_error())
    selected, windows = [], []

    def show():
        if not user.SetThreadDesktop(desktop):
            raise c.WinError(c.get_last_error())
        selected.append(picker._windows(prompt))

    worker = threading.Thread(target=show, daemon=True)

    @enum
    def label(child, parent):
        caption = c.create_unicode_buffer(128)
        user.GetWindowTextW(child, caption, len(caption))
        if caption.value == prompt:
            windows.append(parent)
            return False
        return True

    @enum
    def identify(hwnd, _):
        pid = w.DWORD()
        tid = user.GetWindowThreadProcessId(hwnd, c.byref(pid))
        if pid.value == os.getpid() and tid == worker.native_id:
            user.EnumChildWindows(hwnd, label, hwnd)
        return not windows

    try:
        worker.start()
        deadline = time.monotonic() + 15
        while worker.is_alive() and not windows and time.monotonic() < deadline:
            user.EnumThreadWindows(worker.native_id, identify, 0)
            worker.join(0.1)
        (dialog,) = windows
        if expected is not None:
            # BFFM_SETSELECTIONW goes only to the dialog on our own thread.
            path = c.create_unicode_buffer(str(expected))
            result = c.c_size_t()
            assert user.SendMessageTimeoutW(
                dialog, 0x0400 + 103, 1, c.addressof(path), 2, 5000, c.byref(result)
            )
        assert user.PostMessageW(dialog, 0x0111, 1 if expected else 2, 0)
        worker.join(15)
        assert not worker.is_alive() and selected == [expected]
        return selected[0]
    finally:
        if worker.is_alive() and windows:
            user.PostMessageW(windows[0], 0x0111, 2, 0)
            worker.join(2)
        user.CloseDesktop(desktop)


def check(kit, home):
    sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
    import folder_choice
    from desktop import import_storage

    from agent.files import Root

    target = home / "Копия с пробелами"
    target.mkdir()
    assert choose(folder_choice, None) is None
    assert not list(target.iterdir())
    selection = choose(folder_choice, target)
    state = SimpleNamespace(isolated=True, home=home)
    root = Root(folder_choice.checked_directory(state, selection))
    import_storage.publish(root, "Пример.txt", b"demo", root.check)
    assert (target / "Пример.txt").read_bytes() == b"demo"
    print("Windows folder dialog, cancellation, Unicode destination and test publication OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    if os.name != "nt" or not __debug__:
        parser.error("Windows with assertions required")
    with tempfile.TemporaryDirectory(prefix="scc-peer-picker-") as work:
        check(parser.parse_args().kit.resolve(strict=True), Path(work).resolve())
