"""A public locator never grants access. Both people must compare the same fingerprint."""

import re
import secrets
import time
from hashlib import sha256


def comparison(pin, tag, digest):
    if not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in (pin, digest)):
        raise ValueError
    value = sha256(f"SCC-LAN/1/{pin}/{tag}/{digest}".encode()).hexdigest().upper()
    return " ".join(value[n : n + 4] for n in range(0, 16, 4))


class Invitation:
    def __init__(self, now=time.time, ticks=time.monotonic):
        self.now, self.ticks = now, ticks
        self.cancel()

    def cancel(self):
        self.tag = self.proof = self.digest = None
        self.approved = False

    def open(self):
        self.cancel()
        self.start = self.now(), self.ticks()
        self.tag = secrets.token_hex(4)
        while self.tag == "00000000":
            self.tag = secrets.token_hex(4)

    def remaining(self):
        if not self.tag:
            return 0
        elapsed = max(self.now() - self.start[0], self.ticks() - self.start[1])
        if elapsed >= 300:
            self.cancel()
            return 0
        return 300 - int(elapsed)

    def propose(self, pin, tag, digest):
        if not self.remaining() or tag != self.tag or self.digest not in (None, digest):
            raise ValueError
        self.proof = comparison(pin, tag, digest)
        self.digest = digest
        return self.approved

    def approve(self, proof):
        if not self.remaining() or not self.proof or proof != self.proof:
            raise ValueError
        self.approved = True

    def permits(self, tag, digest):
        return bool(
            self.remaining() and self.approved and tag == self.tag and digest == self.digest
        )
