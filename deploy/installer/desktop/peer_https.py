"""One outbound HTTPS request to the enrolled center, separate from the panel."""

import base64
import hashlib
import secrets
import socket
import ssl
import threading
from time import monotonic

import h11
from app.demo_files import supported
from lan_transport import SERVICE_NAME, fingerprint

PATH = b"/scc-file/v1"
TIMEOUT = 25


def checked(offer, data):
    if (
        len(data) != offer["size"]
        or hashlib.sha256(data).hexdigest() != offer["sha256"]
        or not supported(offer["filename"].rpartition(".")[2].lower(), data)
    ):
        raise ValueError
    return data


class Wire:
    def __init__(self, sock, role, end):
        self.socket = sock
        self.http = h11.Connection(role, max_incomplete_event_size=4096)
        self.end = end

    def limit(self):
        left = self.end - monotonic()
        if left <= 0:
            raise TimeoutError
        self.socket.settimeout(left)

    def send(self, head, body=b""):
        for event in (head, h11.Data(data=body), h11.EndOfMessage()):
            self.limit()
            self.socket.sendall(self.http.send(event))

    def event(self):
        while (item := self.http.next_event()) is h11.NEED_DATA:
            self.limit()
            self.http.receive_data(self.socket.recv(65536))
        return item

    def body(self, headers, expected):
        if [v for k, v in headers if k == b"content-length"] != [str(expected).encode()]:
            raise ValueError
        if any(k in (b"transfer-encoding", b"content-encoding") for k, _ in headers):
            raise ValueError
        data = bytearray()
        while isinstance(item := self.event(), h11.Data):
            if len(data) + len(item.data) > expected:
                raise ValueError
            data.extend(item.data)
        if not isinstance(item, h11.EndOfMessage) or len(data) != expected or item.headers:
            raise ValueError
        return bytes(data)


def headers(size):
    return [(b"content-length", str(size).encode()), (b"connection", b"close")]


def authority(port):
    return f"{SERVICE_NAME}:{port}".encode()


class Once:
    """Issue a single, short lived channel. Never accept addresses from a message."""

    def __init__(self, listener, addresses, until):
        here, self.peer = addresses
        self.context = listener.context
        self.public = listener.public
        self.ticket = secrets.token_urlsafe(32)
        self.end = min(until, monotonic() + TIMEOUT)
        self.cancelled = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.sock.bind((here, 0))
            self.port = self.sock.getsockname()[1]
            self.sock.listen(1)
            self.sock.settimeout(0.25)
        except Exception:
            self.sock.close()
            raise

    def start(self, offer, stage, failed):
        def run():
            try:
                with self.sock:
                    while not self.cancelled.is_set() and monotonic() < self.end:
                        try:
                            raw, (peer, _) = self.sock.accept()
                        except TimeoutError:
                            continue
                        with raw:
                            if peer != self.peer:
                                continue
                            raw.settimeout(5)
                            with self.context.wrap_socket(raw, server_side=True) as secure:
                                self.handle(Wire(secure, h11.SERVER, self.end), offer, stage)
                                return
                    raise TimeoutError
            except Exception:
                # A failed channel never stops the pairing or observation workers.
                failed()

        threading.Thread(target=run, daemon=True).start()
        return dict(
            port=self.port,
            certificate=base64.b64encode(self.public).decode("ascii"),
            ticket=self.ticket,
        )

    def handle(self, wire, offer, stage):
        request = wire.event()
        push = offer["direction"] == "send"
        if (
            not isinstance(request, h11.Request)
            or request.target != PATH
            or request.method != (b"GET" if push else b"PUT")
            or request.http_version != b"1.1"
            or [v for k, v in request.headers if k == b"host"] != [authority(self.port)]
        ):
            raise ValueError
        (token,) = (v for k, v in request.headers if k == b"authorization")
        if not secrets.compare_digest(token, b"Bearer " + self.ticket.encode()):
            raise ValueError
        data = wire.body(request.headers, 0 if push else offer["size"])
        if self.cancelled.is_set():
            raise ValueError
        result = stage(None if push else checked(offer, data))
        wire.send(h11.Response(status_code=200, headers=headers(len(result))), result)


def exchange(host, pin, channel, offer, data):
    """The host is decoded from the saved invitation. No URL or redirects."""
    cert = base64.b64decode(channel["certificate"], validate=True)
    port = channel["port"]
    if (
        type(port) is not int
        or not 1024 <= port <= 65535
        or not secrets.compare_digest(fingerprint(cert), pin)
    ):
        raise ValueError
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_verify_locations(cadata=cert)
    push = offer["direction"] == "send"
    if push and data:
        raise ValueError
    if not push:
        checked(offer, data)
    with (
        socket.create_connection((host, port), timeout=5) as raw,
        context.wrap_socket(raw, server_hostname=SERVICE_NAME) as secure,
    ):
        if secure.getpeercert(binary_form=True) != cert:
            raise ValueError
        wire = Wire(secure, h11.CLIENT, monotonic() + TIMEOUT)
        fields = headers(len(data)) + [
            (b"host", authority(port)),
            (b"authorization", b"Bearer " + channel["ticket"].encode("ascii")),
        ]
        wire.send(h11.Request(method=b"GET" if push else b"PUT", target=PATH, headers=fields), data)
        response = wire.event()
        if not isinstance(response, h11.Response) or response.status_code != 200:
            raise ValueError
        result = wire.body(response.headers, offer["size"] if push else 0)
        return checked(offer, result) if push else None
