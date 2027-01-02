"""Version 1. Synchronous challenge handling runs on the panel's event loop."""

import ctypes
import hmac
import json
import os
import re
import secrets
import stat
import time
from contextlib import contextmanager

from fastapi.responses import JSONResponse, Response

VERSION = 1
MARKER = "desktop-v1"
COOKIE = "scc_window"
LIMIT = 32
TTL = 20


def protect_windows(data, *, decrypt=False):
    """Use the current Windows user's DPAPI store, never a machine key."""
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    source = ctypes.create_string_buffer(data)
    plain = Blob(len(data), ctypes.cast(source, ctypes.c_void_p))
    result = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    convert = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    convert.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(Blob),
    ]
    convert.restype = wintypes.BOOL
    if not convert(ctypes.byref(plain), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free(result.data)


def verify(path, *, folder=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Unexpected profile link")
    if folder:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Unexpected profile directory")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Unexpected profile file")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("Profile is not private")
    return info


def profile_id(home, write):
    path = home / "desktop.id"
    try:
        info = verify(path)
    except FileNotFoundError:
        write(path, secrets.token_hex(16).encode("ascii"))
        info = verify(path)
    if info.st_size != 32 or not re.fullmatch(rb"[0-9a-f]{32}", value := path.read_bytes()):
        raise ValueError("Unexpected profile identity")
    return value.decode("ascii")


def proof(record, purpose, client, server):
    message = (
        f"SCC|1|{purpose}|{record['profile']}|{record['generation']}|"
        f"{record['port']}|{client}|{server}"
    )
    return hmac.digest(bytes.fromhex(record["key"]), message.encode("ascii"), "sha256").hex()


def header(request, name, size=32):
    values = request.headers.getlist(name)
    if len(values) == 1 and re.fullmatch(rf"[a-f0-9]{{{size}}}", values[0]):
        return values[0]
    return None


def deny():
    return Response(status_code=403, headers={"Cache-Control": "no-store"})


class Channel:
    def __init__(self, profile, port):
        self.record = {
            "v": VERSION,
            "profile": profile,
            "port": port,
            "generation": secrets.token_hex(16),
            "key": secrets.token_hex(32),
        }
        self.pending = {}
        self.window = None

    def authenticate(self, request, hello):
        # The native bootstrap never follows redirects and sends no web credentials.
        if (
            request.method != "POST"
            or any(
                k in request.headers
                for k in ("origin", "cookie", "transfer-encoding", "sec-fetch-site")
            )
            or request.headers.getlist("content-length") not in ([], ["0"])
            or not (client := header(request, "x-scc-client"))
        ):
            return deny()
        now = time.monotonic()
        if hello:
            self.pending = {s: pair for s, pair in self.pending.items() if pair[1] > now}
            if len(self.pending) >= LIMIT:
                self.pending.pop(next(iter(self.pending)))
            server = secrets.token_hex(16)
            self.pending[server] = (client, now + TTL)
            return JSONResponse(
                {
                    "v": VERSION,
                    "server": server,
                    "proof": proof(self.record, "server", client, server),
                },
                headers={"Cache-Control": "no-store"},
            )
        server = header(request, "x-scc-server")
        pair = self.pending.pop(server, None)
        response = header(request, "x-scc-proof", 64)
        if (
            not pair
            or pair[0] != client
            or pair[1] <= now
            or not response
            or not hmac.compare_digest(response, proof(self.record, "client", client, server))
        ):
            return deny()
        self.pending.clear()
        self.window = proof(self.record, "window", client, server)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    def authorized(self, request):
        values = [
            chunk.strip().partition("=")[2]
            for line in request.headers.getlist("cookie")
            for chunk in line.split(";")
            if chunk.strip().partition("=")[0].strip() == COOKIE
        ]
        return (
            self.window is not None
            and len(values) == 1
            and hmac.compare_digest(values[0].encode("latin-1"), self.window.encode("ascii"))
        )

    def guard(self, request, state):
        path = request.url.path
        if path in {"/_desktop/hello", "/_desktop/connect"}:
            return self.authenticate(request, path.endswith("/hello"))
        origins = request.headers.getlist("origin")
        if origins != [state.origin] and (origins or request.method != "GET"):
            return deny()
        if path == "/health/ready" and request.method == "GET":
            return None
        if not self.authorized(request):
            return deny()
        if path == "/_desktop/context":
            from desktop.wizard import status

            if request.method != "GET":
                return deny()
            return JSONResponse(
                dict(
                    v=VERSION,
                    profile=self.record["profile"],
                    generation=self.record["generation"],
                    stage=status(state)["stage"],
                ),
                headers={"Cache-Control": "no-store"},
            )
        return None


@contextmanager
def publish(state):
    """Caller owns instance.lock, including during descriptor removal."""
    home = state.home
    verify(home, folder=True)
    path = home / "desktop.json"
    try:
        verify(path)
    except FileNotFoundError:
        pass
    channel = Channel(profile_id(home, state.write), int(state.origin.rsplit(":", 1)[1]))
    data = json.dumps(channel.record, separators=(",", ":")).encode("ascii")
    if os.name == "nt":
        data = protect_windows(data)
    state.write(path, data)
    try:
        verify(path)
        state.desktop = channel
        state.token = MARKER
        yield
    finally:
        channel.window = None
        channel.pending.clear()
        try:
            if verify(path).st_size == len(data) and path.read_bytes() == data:
                path.unlink()
        except FileNotFoundError:
            pass
