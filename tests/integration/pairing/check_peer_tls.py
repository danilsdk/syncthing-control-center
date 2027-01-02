"""Verify the transport independently with two real temporary TLS identities."""

import argparse
import hashlib
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace


def check(kit, work):
    sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
    from desktop import peer_https as https
    from lan_transport import fingerprint, identity

    loopback = "127.0.0.1"
    home = work / "authorized"
    other = work / "untrusted"
    home.mkdir()
    other.mkdir()
    context, public = identity(home)
    wrong, alien = identity(other)
    pin = fingerprint(public)
    data = b"fixture\n" * 1234
    spec = dict(
        direction="send",
        filename="demo.txt",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )

    def attempt(
        *, server=context, cert=public, change=False, token=False, cancel=False, direction="send"
    ):
        offer = dict(spec, direction=direction)
        listener = SimpleNamespace(context=server, public=cert)
        server = https.Once(listener, (loopback, loopback), time.monotonic() + 6)
        requests = []
        failure = threading.Event()

        def stage(payload):
            requests.append(payload)
            return data if payload is None else b""

        channel = server.start(offer, stage, failure.set)
        if token:
            channel["ticket"] = "invalid"
        if cancel:
            server.cancelled.set()
        try:
            response = https.exchange(
                loopback, pin, channel, offer, b"" if direction == "send" else data
            )
            assert server.context is context and not (cancel or change or token or cert != public)
            assert response == (data if direction == "send" else None)
            assert requests == ([None] if direction == "send" else [data])
        except (ValueError, OSError, https.h11.ProtocolError):
            assert not requests
            assert change or token or cancel or cert != public
        finally:
            server.cancelled.set()
        if cancel or change or token or cert != public:
            assert failure.wait(7) and not requests

    attempt()
    attempt(direction="fetch")
    attempt(server=wrong, cert=alien)
    attempt(server=wrong, change=True)
    attempt(token=True)
    attempt(direction="fetch", token=True)
    attempt(cancel=True)
    print("Real HTTPS GET/PUT, changed pin, replaced TLS server, wrong tickets and cancel OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    if not __debug__:
        parser.error("Assertions required")
    with tempfile.TemporaryDirectory(prefix="scc-peer-tls-") as folder:
        check(parser.parse_args().kit.resolve(strict=True), Path(folder))
