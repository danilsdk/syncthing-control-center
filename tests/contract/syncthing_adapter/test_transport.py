"""Real local HTTP sockets, without a live Syncthing or personal credentials."""

import http.client
import json
import socket
import ssl
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread, get_ident
from types import SimpleNamespace
from uuid import UUID

import pytest
from app.contracts.interfaces import AdapterError, NodeConnection
from app.syncthing_adapter import HttpSyncthingAdapter, WriteAborted
from app.syncthing_adapter import transport as transport_module
from app.syncthing_adapter.transport import HttpTransport

KEY = "transport-unit-secret"
DEVICE = "DEMO-EXPECTED-DEVICE"
SYSTEM = json.dumps({"myID": DEVICE, "startTime": "2026-10-25T00:00:00Z", "uptime": 1}).encode()


@contextmanager
def server(action):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            calls.append((self.command, self.path, self.headers.get("X-API-Key"), None))
            action(self)

        def do_PATCH(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append((self.command, self.path, self.headers.get("X-API-Key"), body))
            action(self)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as instance:
        thread = Thread(target=lambda: instance.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield instance.server_port, calls
        finally:
            instance.shutdown()
            thread.join(timeout=3)


def respond(handler, status=200, body=None, content_type="application/json", **headers):
    if body is None:
        body = (
            json.dumps(
                [
                    {
                        "id": 1,
                        "globalID": 1,
                        "type": "Starting",
                        "time": "2026-10-25T00:00:00.123456789Z",
                        "data": {},
                    }
                ]
            ).encode()
            if handler.path.startswith("/rest/events")
            else SYSTEM
        )
    handler.send_response(status)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Content-Type", content_type)
    handler.send_header("X-Syncthing-ID", DEVICE)
    for key, value in headers.items():
        handler.send_header(key, value)
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass


def test_local_service_identity_before_version_and_no_credentials_on_health():
    def version(handler):
        respond(handler, body=b'{"version":"v2.1.7"}')

    with server(version) as (port, calls):
        for device in ("other", None):
            client = HttpSyncthingAdapter(connection(port), expected_device_id=device)
            try:
                with pytest.raises(AdapterError, match="identity_mismatch"):
                    client.check_local_version("v2.1.7")
            finally:
                client.close()
        assert calls == [("GET", "/rest/noauth/health", None, None)] * 2
        client = HttpSyncthingAdapter(connection(port), expected_device_id=DEVICE)
        try:
            assert client.check_local_version("v2.1.7")
            assert not client.check_local_version("v2.1.8")
        finally:
            client.close()
        assert (
            calls[2:]
            == [
                ("GET", "/rest/noauth/health", None, None),
                ("GET", "/rest/system/version", KEY, None),
            ]
            * 2
        )


def connection(port):
    return NodeConnection(node_id=UUID(int=1), base_url=f"http://127.0.0.1:{port}", api_key=KEY)


@pytest.mark.parametrize(
    "status,code,outcome",
    [
        (401, "auth_error", "not_applied"),
        (403, "auth_error", "not_applied"),
        (404, "not_found", "not_applied"),
        (500, "invalid_response", "unknown"),
        (302, "invalid_response", "unknown"),
    ],
)
@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_status_errors_ignore_raw_bodies_and_preserve_write_uncertainty(
    status, code, outcome, method
):
    with server(
        lambda h: respond(h, status, b"upstream secret and private path", "text/plain")
    ) as (port, calls):
        transport = HttpTransport(connection(port))
        with pytest.raises(AdapterError) as caught:
            transport.request(
                method,
                "/rest/config/folders/demo",
                body=b'{"paused":true}' if method == "PATCH" else None,
            )
        assert caught.value.code == code
        assert caught.value.write_outcome == (outcome if method == "PATCH" else None)
        assert "secret" not in repr(caught.value) and "127.0.0.1" not in str(caught.value)
        assert len(calls) == 1
        transport.close()


def test_redirect_never_forwards_credentials_to_another_server():
    with server(lambda h: respond(h)) as (sink_port, sink_calls):
        with server(
            lambda h: respond(
                h, 307, b"", Location=f"http://127.0.0.1:{sink_port}/rest/system/status"
            )
        ) as (port, calls):
            transport = HttpTransport(connection(port))
            with pytest.raises(AdapterError, match="invalid_response"):
                transport.request("GET", "/rest/system/status")
            transport.close()
        assert len(calls) == 1 and sink_calls == []


def test_proxy_environment_is_not_used(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    with server(lambda h: respond(h)) as (port, calls):
        client = HttpSyncthingAdapter(connection(port), expected_device_id=DEVICE)
        assert client.read_system().device_id == DEVICE
        assert calls[0][2] == KEY
        client.close()


def test_connection_close_response_can_complete_without_reusing_a_closed_socket():
    with server(lambda h: respond(h, Connection="close")) as (port, _calls):
        client = HttpSyncthingAdapter(connection(port), expected_device_id=DEVICE)
        assert client.read_system().device_id == DEVICE
        client.close()


@pytest.mark.parametrize("permitted_after_connect", [True, False])
def test_pause_guard_runs_after_preflight_and_connect(monkeypatch, permitted_after_connect):
    authorized = False
    connected_for_write = False
    guard_calls = []
    establish = http.client.HTTPConnection.connect

    def authorize():
        nonlocal authorized
        authorized = True

    def connect(client):
        nonlocal connected_for_write
        establish(client)
        if authorized:
            connected_for_write = True

    def can_write():
        guard_calls.append((authorized, connected_for_write))
        return permitted_after_connect

    def action(handler):
        if handler.command == "PATCH":
            respond(handler, status=204, body=b"")
        else:
            respond(handler)

    monkeypatch.setattr(http.client.HTTPConnection, "connect", connect)
    with server(action) as (port, calls):
        adapter = HttpSyncthingAdapter(
            connection(port), expected_device_id=DEVICE, authorize_write=authorize
        )
        try:
            if permitted_after_connect:
                adapter.set_paused_guarded("demo", True, can_write=can_write)
            else:
                with pytest.raises(WriteAborted):
                    adapter.set_paused_guarded("demo", True, can_write=can_write)
        finally:
            adapter.close()
    assert guard_calls == [(True, True)]
    assert any(method == "GET" for method, *_fields in calls)
    writes = [(path, body) for method, path, _, body in calls if method == "PATCH"]
    assert writes == (
        [("/rest/config/folders/demo", b'{"paused":true}')] if permitted_after_connect else []
    )


@pytest.mark.parametrize("content", [b"not JSON", b'{"myID":"one","myID":"two"}'])
def test_real_socket_invalid_json_is_a_safe_adapter_error(content):
    with server(lambda h: respond(h, body=content)) as (port, _calls):
        client = HttpSyncthingAdapter(connection(port))
        with pytest.raises(AdapterError, match="invalid_response"):
            client.read_system()
        client.close()


def test_response_size_is_bounded_before_json_parsing(monkeypatch):
    monkeypatch.setattr("app.syncthing_adapter.transport.MAX_RESPONSE_BYTES", 8)
    with server(lambda h: respond(h, body=b"123456789")) as (port, _calls):
        transport = HttpTransport(connection(port))
        with pytest.raises(AdapterError, match="invalid_response"):
            transport.request("GET", "/rest/system/status")
        transport.close()


def test_truncated_content_length_cannot_be_accepted():
    def truncated(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "200")
        handler.send_header("Content-Type", "application/json")
        handler.end_headers()
        handler.wfile.write(b"{}")
        handler.close_connection = True

    with server(truncated) as (port, _calls):
        transport = HttpTransport(connection(port))
        with pytest.raises(AdapterError, match="invalid_response"):
            transport.request("GET", "/rest/system/status")
        transport.close()


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_deadline_covers_slow_headers_and_a_slow_body(phase):
    def slow(handler):
        if phase == "headers":
            time.sleep(0.4)
            respond(handler)
        else:
            handler.send_response(200)
            handler.send_header("Content-Length", "200")
            handler.send_header("Content-Type", "application/json")
            handler.end_headers()
            for _ in range(20):
                try:
                    handler.wfile.write(b" ")
                    handler.wfile.flush()
                except OSError:
                    break
                time.sleep(0.04)

    with server(slow) as (port, _calls):
        transport = HttpTransport(connection(port))
        started = time.monotonic()
        with pytest.raises(AdapterError, match="timeout"):
            transport.request("GET", "/rest/events?since=0&timeout=0", timeout=0.12)
        assert time.monotonic() - started < 1.5
        transport.close()


@pytest.mark.parametrize("interrupt", ["deadline", "owner"])
def test_interrupt_at_body_eof_keeps_http_state_owned_by_request_thread(monkeypatch, interrupt):
    at_eof, release = Event(), Event()
    now, callbacks, outcomes, http_closers = [0.0], [], [], []
    original_close = http.client.HTTPResponse._close_conn

    class Watchdog:
        def __init__(self, interval, callback):
            assert interval == 5
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            pass

    def gated_close(response):
        http_closers.append(get_ident())
        if get_ident() == thread.ident and not at_eof.is_set():
            # read1 has observed EOF but has not changed response.fp yet.
            at_eof.set()
            assert release.wait(3)
        return original_close(response)

    def truncated(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "200")
        handler.end_headers()
        handler.close_connection = True

    monkeypatch.setattr(transport_module, "Timer", Watchdog)
    monkeypatch.setattr(transport_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(http.client.HTTPResponse, "_close_conn", gated_close)

    with server(truncated) as (port, calls):
        transport = HttpTransport(connection(port))

        def request():
            try:
                transport.request("GET", "/rest/system/status", timeout=5)
                outcomes.append("unexpected_success")
            except Exception as error:
                outcomes.append(error)

        thread = Thread(target=request, daemon=True)
        thread.start()
        try:
            assert at_eof.wait(2)
            if interrupt == "deadline":
                now[0] = 5.01
                assert len(callbacks) == 1
                callbacks[0]()
            else:
                transport.close()
            release.set()
            thread.join(3)
            assert not thread.is_alive()
            assert len(outcomes) == 1 and isinstance(outcomes[0], AdapterError)
            expected = "timeout" if interrupt == "deadline" else "invalid_response"
            assert outcomes[0].code == expected
            assert set(http_closers) == {thread.ident}
            assert len(calls) == 1 and transport._active == {}
        finally:
            release.set()
            thread.join(3)
            transport.close()


def test_disconnected_patch_has_unknown_outcome_and_is_never_retried():
    def disconnect_after_accepting(handler):
        if handler.command == "GET":
            respond(handler)
        else:
            handler.close_connection = True
            handler.connection.shutdown(socket.SHUT_RDWR)

    with server(disconnect_after_accepting) as (port, calls):
        client = HttpSyncthingAdapter(connection(port), expected_device_id=DEVICE)
        with pytest.raises(AdapterError) as caught:
            client.set_paused("demo", True)
        assert caught.value.code == "unreachable" and caught.value.write_outcome == "unknown"
        assert [call[0] for call in calls] == ["GET", "GET", "GET", "PATCH"]
        assert json.loads(calls[-1][3]) == {"paused": True}
        client.close()


def test_identity_mismatch_after_patch_has_unknown_outcome():
    def action(handler):
        if handler.command == "GET":
            respond(handler)
        else:
            handler.send_response(200)
            handler.send_header("Content-Length", "0")
            handler.send_header("X-Syncthing-ID", "OTHER-DEVICE")
            handler.end_headers()

    with server(action) as (port, calls):
        client = HttpSyncthingAdapter(connection(port), expected_device_id=DEVICE)
        with pytest.raises(AdapterError) as caught:
            client.set_paused("demo", True)
        assert caught.value.code == "identity_mismatch"
        assert caught.value.write_outcome == "unknown"
        assert [call[0] for call in calls] == ["GET", "GET", "GET", "PATCH"]
        client.close()


def test_unreachable_endpoint_and_closed_transport_are_safe():
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        # A bound non-listening port cannot accept this connection.
        transport = HttpTransport(connection(port))
        with pytest.raises(AdapterError, match="unreachable|timeout"):
            transport.request("GET", "/rest/system/status", timeout=0.2)
        transport.close()
        with pytest.raises(AdapterError) as caught:
            transport.request("PATCH", "/rest/config/folders/demo", body=b'{"paused":false}')
        assert caught.value.write_outcome == "not_applied"


def test_api_key_cannot_inject_headers_and_insecure_tls_is_rejected():
    bad = NodeConnection(
        node_id=UUID(int=1), base_url="http://127.0.0.1", api_key="key\r\nInjected: value"
    )
    with pytest.raises(ValueError, match="configuration") as caught:
        HttpTransport(bad)
    assert "Injected" not in str(caught.value)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE
    with pytest.raises(ValueError, match="certificate and hostname"):
        HttpTransport(connection(18384), tls_context=tls)


def test_owner_close_immediately_before_send_cannot_implicitly_reconnect(monkeypatch):
    with server(lambda h: respond(h)) as (port, calls):
        transport = HttpTransport(connection(port))
        original = http.client.HTTPConnection.request
        attempts = []
        connect = http.client.HTTPConnection.connect

        def count_connect(client):
            attempts.append(True)
            return connect(client)

        def close_before_send(client, *args, **kwargs):
            transport.close()
            return original(client, *args, **kwargs)

        monkeypatch.setattr(http.client.HTTPConnection, "connect", count_connect)
        monkeypatch.setattr(http.client.HTTPConnection, "request", close_before_send)
        with pytest.raises(AdapterError) as caught:
            transport.request("PATCH", "/rest/config/folders/demo", body=b'{"paused":true}')
        assert caught.value.write_outcome == "unknown"
        assert len(attempts) == 1 and calls == []


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_owner_close_during_connect_prevents_a_later_request(monkeypatch, method):
    entered, release = Event(), Event()
    original_connect = http.client.HTTPConnection.connect
    outcomes = []

    def gated_connect(client):
        entered.set()
        assert release.wait(3)
        return original_connect(client)

    monkeypatch.setattr(http.client.HTTPConnection, "connect", gated_connect)
    with server(lambda h: respond(h)) as (port, calls):
        transport = HttpTransport(connection(port))

        def request():
            try:
                transport.request(
                    method,
                    "/rest/config/folders/demo",
                    body=b'{"paused":true}' if method == "PATCH" else None,
                    timeout=2,
                )
                outcomes.append("unexpected_success")
            except AdapterError as error:
                outcomes.append((error.code, error.write_outcome))

        thread = Thread(target=request, daemon=True)
        thread.start()
        try:
            assert entered.wait(2)
            transport.close()
            release.set()
            thread.join(3)
            assert not thread.is_alive()
            assert calls == []
            assert outcomes == [("unreachable", "not_applied" if method == "PATCH" else None)]
            assert transport._active == {}
        finally:
            release.set()
            transport.close()
            thread.join(3)


def test_owner_close_cleans_up_a_pending_response_by_its_deadline():
    reading, release = Event(), Event()
    outcomes = []

    def incomplete_response(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "200")
        handler.end_headers()
        handler.wfile.flush()
        reading.set()
        release.wait(3)
        handler.close_connection = True

    with server(incomplete_response) as (port, calls):
        transport = HttpTransport(connection(port))

        def request():
            try:
                transport.request("GET", "/rest/system/status", timeout=0.3)
                outcomes.append("unexpected_success")
            except AdapterError as error:
                outcomes.append(error.code)

        thread = Thread(target=request, daemon=True)
        thread.start()
        try:
            assert reading.wait(2)
            started = time.monotonic()
            transport.close()
            thread.join(1)
            assert not thread.is_alive()
            # Winsock may complete a blocked read at its socket deadline after shutdown.
            assert outcomes[0] in {"invalid_response", "unreachable", "timeout"}
            assert len(outcomes) == 1 and time.monotonic() - started < 1.5
            assert len(calls) == 1
            assert transport._active == {}
        finally:
            release.set()
            transport.close()
            thread.join(3)


@pytest.fixture
def controlled_deadline(monkeypatch):
    """Let the watchdog fire while a coarse monotonic clock is still one tick behind."""
    now, callbacks, cancelled = [0.0], [], []

    class Watchdog:
        def __init__(self, interval, callback):
            assert interval == 5
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            cancelled.append(True)

    monkeypatch.setattr(transport_module, "Timer", Watchdog)
    monkeypatch.setattr(transport_module, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def expire():
        now[0] = 4.99
        assert len(callbacks) == 1
        callbacks[0]()

    return SimpleNamespace(expire=expire, cancelled=cancelled)


@contextmanager
def pending_request(transport, method):
    outcomes = []

    def request():
        try:
            outcomes.append(
                transport.request(
                    method,
                    "/rest/config/folders/demo",
                    body=b'{"paused":true}' if method == "PATCH" else None,
                    timeout=5,
                )
            )
        except Exception as error:
            outcomes.append(error)

    thread = Thread(target=request, daemon=True)
    thread.start()
    try:
        yield thread, outcomes
    finally:
        transport.close()
        thread.join(3)
        assert not thread.is_alive()


@pytest.mark.parametrize(
    "method,phase", [("GET", "headers"), ("PATCH", "headers"), ("GET", "body")]
)
@pytest.mark.parametrize("interrupt", ["watchdog", "owner"])
def test_interrupt_reason_is_preserved_before_clock_reaches_deadline(
    monkeypatch, controlled_deadline, method, phase, interrupt
):
    entered, server_entered, release_io, release_server = Event(), Event(), Event(), Event()
    target = http.client.HTTPConnection if phase == "headers" else http.client.HTTPResponse
    name = "getresponse" if phase == "headers" else "read1"
    original = getattr(target, name)

    def gated_io(client, *args, **kwargs):
        entered.set()
        assert release_io.wait(3)
        return original(client, *args, **kwargs)

    def held_response(handler):
        server_entered.set()
        try:
            if phase == "body":
                handler.send_response(200)
                handler.send_header("Content-Length", "200")
                handler.end_headers()
            release_server.wait(3)
            handler.close_connection = True
        except OSError:
            pass

    monkeypatch.setattr(target, name, gated_io)
    with server(held_response) as (port, calls):
        transport = HttpTransport(connection(port))
        try:
            with pending_request(transport, method) as (thread, outcomes):
                try:
                    assert entered.wait(2)
                    assert server_entered.wait(2)
                    if interrupt == "watchdog":
                        controlled_deadline.expire()
                    else:
                        transport.close()
                    # Winsock shutdown need not wake a pending read immediately.
                    # Close the peer explicitly; only the interruption reason differs.
                    release_server.set()
                    release_io.set()
                    thread.join(2)
                    assert not thread.is_alive()
                    assert len(outcomes) == 1 and isinstance(outcomes[0], AdapterError)
                    if interrupt == "watchdog":
                        assert outcomes[0].code == "timeout"
                    else:
                        assert outcomes[0].code in {"unreachable", "invalid_response"}
                    assert outcomes[0].write_outcome == ("unknown" if method == "PATCH" else None)
                    assert len(calls) == 1 and transport._active == {}
                    assert controlled_deadline.cancelled == [True]
                finally:
                    release_io.set()
        finally:
            release_server.set()


@pytest.mark.parametrize("method", ["GET", "PATCH"])
@pytest.mark.parametrize("expired", [True, False])
def test_watchdog_expiry_cannot_return_a_completed_body_or_patch_ack(
    monkeypatch, controlled_deadline, method, expired
):
    entered, release = Event(), Event()
    target = http.client.HTTPResponse if method == "GET" else http.client.HTTPConnection
    name = "read1" if method == "GET" else "getresponse"
    original = getattr(target, name)

    def completed_io(client, *args, **kwargs):
        result = original(client, *args, **kwargs)
        entered.set()
        assert release.wait(3)
        return result

    monkeypatch.setattr(target, name, completed_io)
    with server(lambda h: respond(h, 200, b"{}")) as (port, calls):
        transport = HttpTransport(connection(port))
        with pending_request(transport, method) as (thread, outcomes):
            try:
                assert entered.wait(2)
                if expired:
                    controlled_deadline.expire()
                release.set()
                thread.join(2)
                assert not thread.is_alive() and len(outcomes) == 1
                if expired:
                    assert isinstance(outcomes[0], AdapterError)
                    assert outcomes[0].code == "timeout"
                    assert outcomes[0].write_outcome == ("unknown" if method == "PATCH" else None)
                else:
                    assert isinstance(outcomes[0], transport_module.Response)
                    assert outcomes[0].body == (b"{}" if method == "GET" else b"")
                assert len(calls) == 1 and transport._active == {}
                assert controlled_deadline.cancelled == [True]
            finally:
                release.set()


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_watchdog_during_connect_prevents_sending_before_next_clock_tick(
    monkeypatch, controlled_deadline, method
):
    original_connect = http.client.HTTPConnection.connect

    def expire_during_connect(client):
        original_connect(client)
        # The request thread has not published wire_socket to the watchdog yet.
        controlled_deadline.expire()

    monkeypatch.setattr(http.client.HTTPConnection, "connect", expire_during_connect)
    with server(lambda h: respond(h, 200, b"{}")) as (port, calls):
        transport = HttpTransport(connection(port))
        try:
            with pytest.raises(AdapterError) as caught:
                transport.request(
                    method,
                    "/rest/config/folders/demo",
                    body=b'{"paused":true}' if method == "PATCH" else None,
                    timeout=5,
                )
            assert caught.value.code == "timeout"
            assert caught.value.write_outcome == ("unknown" if method == "PATCH" else None)
            assert calls == [] and transport._active == {}
            assert controlled_deadline.cancelled == [True]
        finally:
            transport.close()
