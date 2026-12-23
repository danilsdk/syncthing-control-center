"""An opt-in TLS listener for browser bytes. SCC is contacted only for metadata."""

import ssl
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

from app.agents import files_protocol as wire
from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError
from pydantic import ValidationError

from agent.center import CenterError

PATH = "/scc-file/v1"
NETWORK_TIMEOUT = 5
TRANSFER_TIMEOUT = 60


class BrowserServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, files, authority, panel_origin, tls):
        self.files = files
        self.authority = authority
        self.panel_origin = panel_origin
        self.tls = tls
        self.slots = BoundedSemaphore(4)
        self.upload_lock = Lock()
        super().__init__(address, BrowserHandler)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(NETWORK_TIMEOUT)
        if self.tls:
            request = self.tls.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
        return request, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class BrowserHandler(BaseHTTPRequestHandler):
    server: BrowserServer

    def log_message(self, *_):
        # Paths, headers and request bodies are omitted from device logs.
        pass

    def _allowed(self):
        return (
            self.path == PATH
            and self.headers.get_all("Origin") == [self.server.panel_origin]
            and self.headers.get_all("Host") == [self.server.authority]
        )

    def _respond(self, status, content=b"", *, attachment=False):
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Vary", "Origin")
        if self._allowed():
            self.send_header("Access-Control-Allow-Origin", self.server.panel_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, PUT, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Expose-Headers", "X-SCC-Device")
            self.send_header("X-SCC-Device", self.server.files.profile.device_id)
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
        if attachment:
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment")
        self.end_headers()
        if content:
            self.wfile.write(content)

    def do_OPTIONS(self):
        self._respond(204 if self._allowed() else 403)

    def do_HEAD(self):
        self._respond(200 if self._allowed() else 403)

    def do_GET(self):
        self._transfer("GET")

    def do_PUT(self):
        self._transfer("PUT")

    def _transfer(self, method):
        if not self._allowed():
            self._respond(403)
            return
        authorization = self.headers.get_all("Authorization", [])
        scheme, _, token = (
            authorization[0].partition(" ") if len(authorization) == 1 else ("", "", "")
        )
        if scheme != "Bearer":
            self._respond(401)
            return
        files = self.server.files
        try:
            use = wire.TransferUse(ticket=token, method=method, origin=self.server.panel_origin)
            plan = files.center.authorize_transfer(use)
            if method == "PUT":
                lengths = self.headers.get_all("Content-Length")
                if lengths != [str(plan.size)] or self.headers.get("Transfer-Encoding") is not None:
                    self._respond(422)
                    return
                content = self._body(plan.size)
                with self.server.upload_lock:
                    files.write(plan, content, lambda: files.center.authorize_transfer(use))
                    files.center.finish_transfer(use)
                self._respond(204)
            else:
                content = files.read(plan)
                if content is None or files.center.authorize_transfer(use) != plan:
                    self._respond(409)
                    return
                self._respond(200, content, attachment=True)
        except ValidationError:
            self._respond(401)
        except CenterError as error:
            self._respond(403 if error.status in {401, 403, 404} else 503)
        except AppError as error:
            self._respond(error.status_code)
        except AdapterError:
            self._respond(503)
        except (ConnectionError, TimeoutError):
            return
        except OSError:
            self._respond(503)

    def _body(self, size):
        deadline = monotonic() + TRANSFER_TIMEOUT
        content = bytearray()
        while len(content) < size:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.connection.settimeout(min(NETWORK_TIMEOUT, remaining))
            chunk = self.rfile.read1(min(65536, size - len(content)))
            if not chunk:
                raise ConnectionError
            content.extend(chunk)
        self.connection.settimeout(NETWORK_TIMEOUT)
        return bytes(content)


@contextmanager
def listener(files):
    config = files.config.browser if files else None
    if config is None:
        yield
        return
    url = urlsplit(config.origin)
    tls = None
    if url.scheme == "https":
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(config.certificate, config.private_key)
    with BrowserServer(
        (config.bind, url.port or (443 if tls else 80)),
        files,
        url.netloc,
        wire.origin(files.profile.center),
        tls,
    ) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        files.listening = True
        try:
            yield
        finally:
            files.listening = False
            server.shutdown()
            thread.join()
