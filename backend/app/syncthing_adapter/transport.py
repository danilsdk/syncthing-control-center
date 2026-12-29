"""Small synchronous HTTP boundary: no redirects, proxy environment or retries."""

import http.client
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, RLock, Timer
from typing import Protocol
from urllib.parse import urlsplit

from app.contracts.interfaces import AdapterError, NodeConnection

MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class WriteAborted(Exception):
    """A caller's guard rejected the operation before any write was sent."""


@dataclass(frozen=True)
class Response:
    body: bytes = field(repr=False)
    content_type: str
    device_id: str | None = None


class Transport(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        timeout: float = 5,
        can_write: Callable[[], bool] | None = None,
    ) -> Response: ...
    def close(self) -> None: ...


class HttpTransport:
    def __init__(self, connection: NodeConnection, *, tls_context: ssl.SSLContext | None = None):
        self._origin = urlsplit(connection.base_url.get_secret_value())
        self._key = connection.api_key.get_secret_value()
        if not self._key.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in self._key):
            raise ValueError("Invalid Syncthing API key configuration")
        self._tls = tls_context or ssl.create_default_context()
        if not self._tls.check_hostname or self._tls.verify_mode != ssl.CERT_REQUIRED:
            raise ValueError("Syncthing HTTPS requires certificate and hostname verification")
        self._closed = False
        self._lock = RLock()
        self._active: dict[http.client.HTTPConnection, Callable[[], None]] = {}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for abort in tuple(self._active.values()):
                abort()

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        timeout: float = 5,
        can_write: Callable[[], bool] | None = None,
    ) -> Response:
        create = method == "POST" and path in {"/rest/config/devices", "/rest/config/folders"}
        if create and can_write is None:
            raise ValueError("Provisioning requires a live write guard")
        write = method == "PATCH" or create
        operation = "write" if write else "read"
        if (method != "GET" and not write) or not path.startswith("/rest/"):
            raise ValueError("Unsupported Syncthing transport operation")
        if can_write is not None and not write:
            raise ValueError("A write guard requires a write operation")
        if not 0 < timeout <= 20:
            raise ValueError("Invalid Syncthing HTTP timeout")
        if self._origin.scheme == "https":
            connection = http.client.HTTPSConnection(
                self._origin.hostname, self._origin.port, timeout=timeout, context=self._tls
            )
        else:
            connection = http.client.HTTPConnection(
                self._origin.hostname, self._origin.port, timeout=timeout
            )
        connection.auto_open = 0  # An owner closing the socket must not trigger a new connection.
        wire_socket = None

        def abort():
            # HTTPConnection may detach a Connection: close socket into HTTPResponse.
            # Interrupt I/O only: HTTPResponse.fp belongs to the request thread.
            if wire_socket is not None:
                try:
                    wire_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        with self._lock:
            if self._closed:
                raise AdapterError(
                    "unreachable",
                    operation=operation,
                    write_outcome="not_applied" if write else None,
                )
            self._active[connection] = abort
        deadline = time.monotonic() + timeout
        expired = Event()

        def expire():
            # Record why I/O is interrupted before waking the request thread.
            # A coarse monotonic clock can still read just before the deadline.
            expired.set()
            abort()

        def deadline_expired():
            return expired.is_set() or time.monotonic() >= deadline

        timer = Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        try:
            connection.connect()
            # A close during connect cannot abort a socket that does not exist yet.
            # Publish it and linearize the start of sending with the owner's close.
            # The watchdog can still abort a blocked send; response waits hold no lock.
            with self._lock:
                wire_socket = connection.sock
                if self._closed:
                    raise AdapterError(
                        "unreachable",
                        operation=operation,
                        write_outcome="not_applied" if write else None,
                    )
                if deadline_expired():
                    raise TimeoutError
                if wire_socket is None:
                    raise OSError
                wire_socket.settimeout(max(0.001, deadline - time.monotonic()))
                if can_write is not None and not can_write():
                    raise WriteAborted()
                connection.request(
                    method,
                    path,
                    body=body,
                    headers={
                        **(
                            {}
                            if method == "GET" and path == "/rest/noauth/health"
                            else {"X-API-Key": self._key}
                        ),
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                        **({"Content-Type": "application/json"} if write else {}),
                    },
                )
            with connection.getresponse() as response:
                if deadline_expired():
                    raise TimeoutError
                if response.status in {401, 403, 404}:
                    raise AdapterError(
                        "not_found" if response.status == 404 else "auth_error",
                        operation=operation,
                        write_outcome="not_applied" if write else None,
                    )
                if response.status not in ({200, 204} if write else {200}):
                    raise AdapterError("invalid_response", operation=operation)
                if write:
                    # An acknowledgement is not evidence of the resulting configuration.
                    return Response(b"", "", response.getheader("X-Syncthing-ID"))
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise AdapterError("invalid_response")
                chunks, size = [], 0
                while not response.isclosed():
                    remaining = deadline - time.monotonic()
                    if expired.is_set() or remaining <= 0:
                        raise TimeoutError
                    wire_socket.settimeout(remaining)
                    chunk = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - size))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise AdapterError("invalid_response")
                    chunks.append(chunk)
                if deadline_expired():
                    raise TimeoutError
                if response.length not in {None, 0}:
                    raise AdapterError("invalid_response")
                return Response(
                    b"".join(chunks),
                    response.getheader("Content-Type", ""),
                    response.getheader("X-Syncthing-ID"),
                )
        except TimeoutError:
            raise AdapterError("timeout", operation=operation) from None
        except (http.client.IncompleteRead, http.client.BadStatusLine) as error:
            code = (
                "unreachable"
                if isinstance(error, http.client.RemoteDisconnected)
                else "invalid_response"
            )
            if deadline_expired():
                code = "timeout"
            raise AdapterError(code, operation=operation) from None
        except (OSError, http.client.HTTPException, UnicodeError, ValueError):
            code = "timeout" if deadline_expired() else "unreachable"
            raise AdapterError(code, operation=operation) from None
        finally:
            timer.cancel()
            try:
                abort()
            finally:
                try:
                    connection.close()
                finally:
                    with self._lock:
                        self._active.pop(connection, None)
