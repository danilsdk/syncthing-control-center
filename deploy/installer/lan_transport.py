"""SCC LAN discovery and one bounded request per authenticated TLS connection."""

import base64
import ipaddress
import json
import secrets
import select
import socket
import socketserver
import ssl
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from local_stack import write_private

DISCOVERY_PORT = 45728
HELLO = b"SCC-LAN/1"
SERVICE_NAME = "center.scc.invalid"
NETWORKS = tuple(
    ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def local(address, isolated):
    ip = ipaddress.IPv4Address(address)
    if isolated:
        return address == "127.0.0.1"
    return any(ip in network for network in NETWORKS)


def addresses(isolated):
    if isolated:
        return ["127.0.0.1"]
    candidates = []
    # Route selection only. No datagram is sent and no internet host is needed.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.connect(("255.255.255.255", DISCOVERY_PORT))
            candidates.append(sock.getsockname()[0])
    except OSError:
        pass
    try:
        entries = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        candidates.extend(row[4][0] for row in entries)
    except OSError:
        pass
    return list(dict.fromkeys(host for host in candidates if local(host, False)))


def code(address, port, tag):
    raw = socket.inet_aton(address) + port.to_bytes(2) + bytes.fromhex(tag)
    text = base64.b32encode(raw).decode("ascii")
    return "-".join(text[i : i + 4] for i in range(0, len(text), 4))


def decode(value, isolated):
    text = value.upper().replace("-", "").strip()
    if len(text) != 16 or not text.isascii():
        raise ValueError
    data = base64.b32decode(text)
    host, port = socket.inet_ntoa(data[:4]), int.from_bytes(data[4:6])
    if not local(host, isolated) or port < 1024:
        raise ValueError
    return (host, port), data[6:].hex()


def identity(home):
    # The certificate has a stable service name independent of DHCP. No OS trust changes.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    path = home / "lan-identity.pem"
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(UTC)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, SERVICE_NAME)])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1825))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(SERVICE_NAME)]), False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .sign(key, hashes.SHA256())
        )
        fmt = serialization.Encoding.PEM
        write_private(
            path,
            cert.public_bytes(fmt)
            + key.private_bytes(
                fmt, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(path)
    public = x509.load_pem_x509_certificate(path.read_bytes()).public_bytes(
        serialization.Encoding.DER
    )
    return context, public


def fingerprint(cert):
    return sha256(cert).hexdigest()


def read_exact(sock, size):
    end = time.monotonic() + 6
    data = bytearray()
    while len(data) < size:
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError
        data.extend(chunk)
    return bytes(data)


def receive(sock, maximum=524288):
    size = int.from_bytes(read_exact(sock, 4))
    if not 0 < size <= maximum:
        raise ValueError
    return read_exact(sock, size)


def send(sock, data):
    sock.sendall(len(data).to_bytes(4) + data)


def exchange(endpoint, payload, pinned=None):
    with socket.create_connection(endpoint, timeout=4) as raw:
        # Only a public leaf certificate precedes TLS. No credentials in discovery.
        cert = receive(raw, 4096)
        if pinned is not None and not secrets.compare_digest(pinned, fingerprint(cert)):
            raise ValueError("Wrong center")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_verify_locations(cadata=cert)
        with context.wrap_socket(raw, server_hostname=SERVICE_NAME) as channel:
            if channel.getpeercert(binary_form=True) != cert:
                raise ValueError("Wrong certificate")
            send(channel, json.dumps(payload).encode())
            return fingerprint(cert), json.loads(receive(channel))


def _queries(stack, isolated, pinned):
    destination = "127.0.0.1" if isolated else "255.255.255.255"
    query = HELLO + (bytes.fromhex(pinned) if pinned else b"")
    sockets = []
    # A VPN can take the default route while the LAN still has a usable address.
    for source in addresses(isolated)[:8] or [None]:
        try:
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if source:
                sock.bind((source, 0))
            sock.setblocking(False)
            sock.sendto(query, (destination, DISCOVERY_PORT))
            sockets.append(sock)
        except OSError:
            # One interface may have gone away since enumeration.
            continue
    return sockets


def discover(isolated, pinned=None):
    results = []
    with ExitStack() as stack:
        sockets = _queries(stack, isolated, pinned)
        end = time.monotonic() + 1
        while sockets:
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            ready, _, _ = select.select(sockets, [], [], remaining)
            if not ready:
                break
            for sock in ready:
                try:
                    reply, (host, port) = sock.recvfrom(128)
                except BlockingIOError:
                    continue
                except OSError:
                    sockets.remove(sock)
                    continue
                if (
                    len(reply) != len(HELLO) + 38
                    or not reply.startswith(HELLO)
                    or port != DISCOVERY_PORT
                    or not local(host, isolated)
                ):
                    continue
                tcp = int.from_bytes(reply[-38:-36])
                tag, pin = reply[-36:-32].hex(), reply[-32:].hex()
                if tcp < 1024 or (pinned and pinned != pin) or (not pinned and tag == "00000000"):
                    continue
                item = code(host, tcp, tag)
                if item not in results:
                    results.append(item)
                    if len(results) == 8:
                        return results
    return results


class Listener(socketserver.ThreadingTCPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, home, isolated, handler):
        self.isolated = isolated
        self.handler = handler
        self.context, self.public = identity(home)
        self.pin = fingerprint(self.public)
        self.slots = threading.BoundedSemaphore(8)
        address = "127.0.0.1" if isolated else "0.0.0.0"
        saved = home / "lan-port"
        port = int(saved.read_text("ascii")) if saved.exists() else 0
        try:
            super().__init__((address, port), Connection)
        except OSError:
            if not port:
                raise
            super().__init__((address, 0), Connection)
        self.port = self.server_address[1]
        try:
            if self.port != port:
                write_private(saved, str(self.port).encode())
        except Exception:
            self.server_close()
            raise
        self.udp = None
        try:
            self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.udp.bind((address, DISCOVERY_PORT))
            self.udp.setblocking(False)
        except OSError:
            if self.udp:
                self.udp.close()
            self.udp = None
        self.thread = threading.Thread(target=self.serve_forever, args=(0.08,), daemon=True)
        self.thread.start()

    def verify_request(self, request, client_address):
        return local(client_address[0], self.isolated) and self.slots.acquire(False)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        # Do not let request bytes, peer addresses or TLS errors reach a console.
        pass

    def service_actions(self):
        if not self.udp:
            return
        try:
            message, peer = self.udp.recvfrom(128)
            if not local(peer[0], self.isolated) or not message.startswith(HELLO):
                return
            tag = self.handler.public_tag()
            if message == HELLO + bytes.fromhex(self.pin) or (
                message == HELLO and tag != "00000000"
            ):
                packet = HELLO + self.port.to_bytes(2) + bytes.fromhex(tag + self.pin)
                self.udp.sendto(packet, peer)
        except OSError:
            pass

    def close(self):
        self.shutdown()
        self.server_close()
        if self.udp:
            self.udp.close()
        self.thread.join()


class Connection(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        send(self.request, self.server.public)
        with self.server.context.wrap_socket(self.request, server_side=True) as channel:
            request = json.loads(receive(channel))
            if isinstance(request, dict) and request.get("op") == "direct":
                addresses = (channel.getsockname()[0], channel.getpeername()[0])
                answer = self.server.handler.dispatch(request, self.server.pin, addresses)
            else:
                answer = self.server.handler.dispatch(request, self.server.pin)
            send(channel, json.dumps(answer).encode())
