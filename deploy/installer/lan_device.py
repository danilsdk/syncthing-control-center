"""Outbound worker and local consent handler for an enrolled portable device."""

import hashlib
import json
import secrets
import socket
import threading
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated
from uuid import uuid4

from app.agents import protocol as wire
from app.contracts.types import DisplayName
from app.registry.resolver import configured_connection
from app.syncthing_adapter import HttpSyncthingAdapter
from file_control import DeviceChoices, FileClient
from folder_exchange import Receiver
from invitation import comparison
from lan_transport import code, decode, discover, exchange
from local_stack import write_private
from pause_consent import LocalChoices
from pydantic import Field, TypeAdapter

from agent.center import CenterError
from agent.profile import Profile
from agent.worker import Worker


class ObserverProfile(Profile):
    # A new managed Syncthing has no shared folders. Never grant a wildcard.
    watch: Annotated[tuple[wire.FolderId, ...], Field(max_length=100)]


class Rejected(Exception):
    pass


class Device(FileClient):
    def __init__(self, state):
        self.receiver = Receiver(state, self)
        self.controls = DeviceChoices(state)
        self.share_pending = False
        self.file_offer = None
        self.state = state
        self.path = state.home / "lan-device.json"
        self.isolated = state.isolated
        self.source = state.source
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.pauses = LocalChoices(state, self)
        self.thread = None
        self.adapter = None
        self.record = None
        self.proof = None
        self.status = "connecting"
        self.last_contact = None
        self.last_poll = None

    def summary(self):
        record = self.record or {}
        pin = record.get("pin")
        contact = self.last_contact
        return dict(
            center=hashlib.sha256(pin.encode()).hexdigest()[:8] if pin else None,
            contact=contact.isoformat() if contact else None,
            fresh=self.last_poll is not None and monotonic() - self.last_poll < 45
            and self.status == "online" and not self.stop.is_set(),
            folders=list(record.get("watch", [])),
        )

    def begin(self, locator):
        configured = self.source.settings
        if not configured:
            raise ValueError
        if self.path.is_file():
            self.record = json.loads(self.path.read_bytes())
            self.launch()
            return
        endpoint, tag = decode(locator, self.isolated)
        credential = secrets.token_urlsafe(32)
        digest = wire.token_digest(credential)
        pin, answer = exchange(endpoint, {"op": "propose", "tag": tag, "digest": digest})
        if answer["status"] != "waiting":
            raise ValueError
        self.proof = comparison(pin, tag, digest)
        self.record = dict(
            agent_id=str(uuid4()),
            device_id=configured.expected_device_id,
            locator=locator,
            pin=pin,
            credential=credential,
            pending=True,
        )
        self.status = "verify"

    def confirm(self, proof):
        if not self.proof or proof != self.proof or self.path.exists():
            raise ValueError
        settings = self.source.settings
        client = HttpSyncthingAdapter(
            configured_connection(settings, uuid4()), expected_device_id=settings.expected_device_id
        )
        try:
            folders = client.list_folders()
        finally:
            client.close()
        self.record["watch"] = [folder.syncthing_folder_id for folder in folders]
        self.record["name"] = TypeAdapter(DisplayName).validate_python(
            socket.gethostname()[:80].strip() or "SCC"
        )
        self.profile()
        self.source.remember()
        self.save()
        self.launch()

    def save(self):
        write_private(self.path, json.dumps(self.record).encode())

    def profile(self):
        data = self.record
        settings = self.source.settings
        if settings.expected_device_id != data["device_id"]:
            raise ValueError
        endpoint, _ = decode(data["locator"], self.isolated)
        return ObserverProfile(
            center=f"https://{endpoint[0]}:{endpoint[1]}",
            agent_id=data["agent_id"],
            credential=data["credential"],
            device_id=data["device_id"],
            syncthing_url=settings.base_url.get_secret_value(),
            syncthing_key=settings.api_key,
            watch=tuple(data["watch"]),
            allow_pause=tuple(self.pauses.active),
        )

    def launch(self):
        profile = self.profile()
        self.adapter = HttpSyncthingAdapter(
            profile.connection(), expected_device_id=profile.device_id
        )
        self.worker = Worker(profile, self, self.adapter, pause_guard=self.pauses.allowed)
        _, tag = decode(self.record["locator"], self.isolated)
        self.proof = comparison(
            self.record["pin"], tag, wire.token_digest(self.record["credential"])
        )
        self.status = "connecting"
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.receiver.close()
        if self.adapter:
            self.adapter.close()
        if self.thread:
            self.thread.join(timeout=25)
            if self.thread.is_alive():
                raise RuntimeError("Device is still stopping")

    def request(self, op, **fields):
        data = self.record
        endpoint, _ = decode(data["locator"], self.isolated)
        payload = dict(op=op, **fields)
        if op != "propose":
            payload["credential"] = data["credential"]
        _, reply = exchange(endpoint, payload, data["pin"])
        return reply

    def files_call(self, kind, payload):
        answer = self.request("metadata", kind=kind, payload=payload)
        if answer.get("status") != "ok":
            raise CenterError(404)
        return answer["data"]

    def start(self, command_id, identity):
        response = self.request(
            "pause-start", command=str(command_id), identity=identity.model_dump(mode="json")
        )
        if response["status"] != "ok":
            raise CenterError(409)
        return wire.AgentLease.model_validate(response["lease"])

    def receipt(self, command_id, receipt):
        response = self.request(
            "pause-receipt", command=str(command_id), receipt=receipt.model_dump(mode="json")
        )
        if response["status"] != "ok":
            raise CenterError(409)
        self.wake.set()

    def session(self):
        decisions = self.pauses.decisions()

        def resume():
            return self.request(
                "session",
                stopped=self.controls.stopped(self.record["agent_id"]),
                pause=decisions,
                file_window=getattr(self.state, "inbox", None) is not None,
            )

        response = {"status": "denied"}
        if not self.record["pending"] or self.record.get("submitted"):
            response = resume()
        if response["status"] == "denied" and self.record["pending"]:
            # Always check the saved credential first. A lost registration reply is recoverable.
            profile = self.worker.profile
            _, tag = decode(self.record["locator"], self.isolated)
            result = self.request(
                "propose", tag=tag, digest=wire.token_digest(self.record["credential"])
            )
            if result["status"] == "waiting":
                raise Rejected("waiting")
            if result["status"] != "approved":
                raise Rejected("denied")
            payload = wire.AgentSession(
                device_id=profile.device_id,
                agent_id=profile.agent_id,
                folders=tuple(wire.AgentFolderPolicy(folder_id=f) for f in profile.watch),
            )
            self.record["submitted"] = True
            self.save()
            result = self.request(
                "register",
                tag=tag,
                session=payload.model_dump(mode="json"),
                name=self.record["name"],
            )
            if result["status"] != "ok":
                raise Rejected("duplicate" if result["status"] == "duplicate" else "denied")
            response = resume()
        if response["status"] != "ok":
            raise Rejected("denied")
        session = wire.AgentSession.model_validate(response["data"])
        if self.record["pending"]:
            self.record["pending"] = False
            self.save()
        self.pauses.sync(session, response.get("pauses", []), decisions)
        updated = self.profile()
        if bool(self.worker.profile.allow_pause) != bool(updated.allow_pause):
            replacement = HttpSyncthingAdapter(
                updated.connection(), expected_device_id=updated.device_id
            )
            self.adapter.close()
            self.adapter = self.worker.adapter = replacement
        self.worker.profile = updated
        self.controls.sync(self.worker, response.get("controls", {}))
        self.file_offer = response.get("direct")
        self.share_pending = response.get("sharing") is True
        return session

    def heartbeat(self, heartbeat):
        response = self.request("heartbeat", heartbeat=heartbeat.model_dump(mode="json"))
        if response["status"] == "duplicate":
            # The center can revoke a folder between session lookup and heartbeat.
            raise ConnectionError
        if response["status"] != "ok":
            raise Rejected("denied")
        return wire.AgentOffer.model_validate(response["data"])

    def rediscover(self):
        previous = self.record["locator"]
        _, tag = decode(previous, self.isolated)
        for locator in discover(self.isolated, self.record["pin"]):
            # A discovery response is only a hint. Prove the saved certificate over TLS.
            if self.stop.is_set():
                return
            try:
                endpoint, _ = decode(locator, self.isolated)
                _, answer = exchange(endpoint, {"op": "ping"}, self.record["pin"])
            except (OSError, ValueError):
                continue
            if answer != {"status": "ok"}:
                continue
            current = code(*endpoint, tag)
            if self.stop.is_set() or current == previous:
                return
            self.record["locator"] = current
            try:
                self.save()
            except OSError:
                self.record["locator"] = previous
                raise
            return

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            delay = 10
            try:
                self.status = "online" if self.worker.poll() == "ok" else "source_error"
                if self.status == "online":
                    self.last_contact = datetime.now(UTC)
                    self.last_poll = monotonic()
                if self.status == "online" and (
                    self.share_pending
                    or self.receiver.phase in ("offered", "selected", "allowed")
                    or self.receiver.decline_pending
                ):
                    until = monotonic() + delay
                    while not self.stop.is_set() and monotonic() < until:
                        if not self.receiver.tick():
                            break
                        self.stop.wait(0.2 if self.receiver.phase == "allowed" else 0.8)
                    delay = 0
            except Rejected as exc:
                self.status = str(exc)
                if self.status != "waiting":
                    self.receiver.close()
                    return
                delay = 2
            except Exception:
                self.status = "offline"
                if not self.stop.is_set():
                    try:
                        self.rediscover()
                    except (OSError, ValueError):
                        pass
                delay = 4
            self.wake.wait(delay)
