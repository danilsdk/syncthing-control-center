"""Read the running launcher's private handoff without logging its contents."""

import errno
import re
import sys
import time


def retryable_denial(error):
    # FileIO can report a Win32 sharing violation as CRT EACCES alone.
    code = getattr(error, "winerror", None)
    if code is not None:
        return code in {5, 32, 33}
    return sys.platform == "win32" and error.errno == errno.EACCES


def read_session(path, *, timeout=2.0):
    deadline = time.monotonic() + timeout
    while True:
        try:
            data = path.read_bytes()
            break
        except PermissionError as exc:
            if not retryable_denial(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    match = re.fullmatch(rb"http://127\.0\.0\.1:([0-9]{1,5})/setup/#[A-Za-z0-9_-]{43}", data)
    if not match or not 1 <= int(match[1]) <= 65535:
        raise ValueError("Invalid local session")
    return data.decode("ascii")
