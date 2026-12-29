"""Read the running launcher's private handoff without logging its contents."""

import errno
import re
import sys
import time


def read_session(path, *, timeout=2.0):
    deadline = time.monotonic() + timeout
    while True:
        try:
            data = path.read_bytes()
            break
        except PermissionError as exc:
            # Win32 sharing violations can look like access denied during replacement.
            code = getattr(exc, "winerror", None)
            # CPython FileIO uses the Windows CRT, which can report EACCES alone.
            crt_denial = code is None and sys.platform == "win32" and exc.errno == errno.EACCES
            if (code not in {5, 32, 33} and not crt_denial) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    match = re.fullmatch(rb"http://127\.0\.0\.1:([0-9]{1,5})/setup/#[A-Za-z0-9_-]{43}", data)
    if not match or not 1 <= int(match[1]) <= 65535:
        raise ValueError("Invalid local session")
    return data.decode("ascii")
