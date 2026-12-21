"""Deliver fixed notification fields to one server-configured endpoint."""

import json
import os
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit


def configured_webhook():
    url = os.getenv("SCC_NOTIFICATION_WEBHOOK_URL")
    if not url:
        return None
    return Webhook(url)


class Webhook:
    def __init__(self, url: str) -> None:
        try:
            target = urlsplit(url)
            secure = target.scheme == "https"
            local = target.scheme == "http" and target.hostname in {"127.0.0.1", "::1"}
            if (
                not (secure or local)
                or not target.hostname
                or target.username is not None
                or target.fragment
                or any(ord(char) <= 32 or ord(char) >= 127 for char in url)
            ):
                raise ValueError
            self.host, self.port = target.hostname, target.port
        except ValueError:
            raise ValueError("Invalid notification webhook configuration") from None
        self.connection_type = HTTPSConnection if secure else HTTPConnection
        self.path = target.path or "/"
        if target.query:
            self.path += "?" + target.query

    def __call__(self, delivery) -> bool:
        identifier = str(delivery.id)
        payload = json.dumps(
            {
                "id": identifier,
                "event_id": str(delivery.event_id),
                "folder_id": str(delivery.folder_id),
                "recipient_id": str(delivery.user_id),
                "kind": delivery.kind,
                "created_at": delivery.created_at.isoformat(),
            }
        ).encode("utf-8")
        connection = self.connection_type(self.host, self.port, timeout=3)
        try:
            connection.request(
                "POST",
                self.path,
                body=payload,
                headers={"Content-Type": "application/json", "Idempotency-Key": identifier},
            )
            with connection.getresponse() as response:
                return 200 <= response.status < 300
        except (HTTPException, OSError):
            return False
        finally:
            connection.close()
