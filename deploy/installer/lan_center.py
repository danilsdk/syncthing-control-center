"""The LAN listener handles enrollment, observation and consent. The admin API stays local."""

import threading
from contextlib import contextmanager
from uuid import UUID

from app.agents import protocol as wire
from app.agents.service import AgentService
from app.contracts.errors import AppError
from app.contracts.interfaces import SystemClock
from app.contracts.types import DisplayName
from file_control import CenterControl
from folder_exchange import Sharing
from invitation import Invitation
from lan_transport import Listener, addresses, code
from pause_consent import Requests
from pydantic import TypeAdapter


class Hub:
    def __init__(self, state):
        self.home = state.home
        self.db = state.db
        self.isolated = state.isolated
        self.invite = Invitation()
        self.sharing = Sharing(state)
        self.control = CenterControl(state, self)
        self.pauses = Requests(state, self)
        self.lock = threading.RLock()
        self.listener = None
        self.enabled = self.home / "lan-enabled"
        if self.enabled.exists():
            try:
                self.enable()
            except (OSError, ValueError, ImportError):
                # The local panel remains available when the LAN port cannot be opened.
                pass

    @contextmanager
    def service(self):
        with self.db.session() as db:
            yield AgentService(db, SystemClock())

    def enable(self):
        if not self.listener:
            listener = Listener(self.home, self.isolated, self)
            try:
                self.enabled.touch(mode=0o600)
            except OSError:
                listener.close()
                raise
            self.listener = listener
            self.control.start()

    def close(self):
        self.sharing.close()
        self.control.close()
        if self.listener:
            self.listener.close()
            self.listener = None

    def public_tag(self):
        with self.lock:
            return (
                self.invite.tag
                if self.invite.remaining() and not self.invite.digest
                else "00000000"
            )

    def action(self, action, fields):
        if action == "disable":
            self.enabled.unlink(missing_ok=True)
            with self.lock:
                self.invite.cancel()
            self.close()
            return
        # Local actions are serialized by the panel. Never join a listener under its lock.
        if action == "enable":
            if self.listener:
                raise ValueError
            self.enable()
            return
        if action == "invite":
            if not addresses(self.isolated):
                raise OSError
            self.enable()
        with self.lock:
            if action == "invite":
                if self.invite.remaining():
                    raise ValueError
                self.invite.open()
            elif action == "cancel":
                self.invite.cancel()
            elif action == "approve":
                self.invite.approve(fields["proof"])
            else:
                raise ValueError

    def view(self):
        with self.lock:
            lifetime = self.invite.remaining()
            codes = []
            if lifetime and not self.invite.proof:
                codes = [
                    code(address, self.listener.port, self.invite.tag)
                    for address in addresses(self.isolated)
                ]
            return dict(
                codes=codes,
                expires=lifetime,
                proof=self.invite.proof,
                approved=self.invite.approved,
                unavailable=self.enabled.exists() and not self.listener,
                listening=self.listener is not None,
                known=(self.home / "lan-port").exists(),
            )

    def dispatch(self, message, pin, addresses=None):
        try:
            op = message["op"]
            if op == "ping":
                return {"status": "ok"}
            if op == "propose":
                with self.lock:
                    allowed = self.invite.propose(pin, message["tag"], message["digest"])
                    return {"status": "approved" if allowed else "waiting"}
            credential = message["credential"]
            if not isinstance(credential, str) or not wire.TOKEN_PATTERN.fullmatch(credential):
                raise ValueError
            if op == "metadata":
                result = self.control.dispatch(credential, message["kind"], message["payload"])
                return dict(status="ok", data=result)
            if op in ("share", "session", "direct"):
                with self.service() as service:
                    if op == "session":
                        pauses = self.pauses.sync(service, credential, message.get("pause", {}))
                    session = service.session(credential)
                # Release the session row lock before rechecking owner and registry.
                outbox = getattr(self.control.state, "outbox", None)
                if op == "direct":
                    if not outbox or not addresses:
                        raise ValueError
                    try:
                        data = outbox.peer(self, session.agent_id, message, addresses)
                        return {"status": "ok", "data": data}
                    except Exception:
                        return {"status": "denied"}
                if op == "session":
                    controls = self.control.approved(session.agent_id, message.get("stopped", []))
                    return dict(
                        status="ok",
                        data=session.model_dump(mode="json"),
                        pauses=pauses,
                        sharing=self.sharing.available(session.agent_id),
                        controls=controls,
                        direct=(
                            outbox.pending(session.agent_id, controls, message.get("file_window"))
                            if outbox else None
                        ),
                    )
                try:
                    return self.sharing.poll(session, message)
                except Exception:
                    return {"status": "denied"}
            with self.service() as service:
                if op == "register":
                    with self.lock:
                        if not self.invite.permits(message["tag"], wire.token_digest(credential)):
                            raise ValueError
                        session = wire.AgentSession.model_validate(message["session"])
                        name = TypeAdapter(DisplayName).validate_python(message["name"])
                        service.register_lan_observer(session, credential, name)
                        self.invite.cancel()
                        return {"status": "ok"}
                if op == "pause-start":
                    identity = wire.AgentIdentity.model_validate(message["identity"])
                    lease = service.start(credential, UUID(message["command"]), identity.device_id)
                    return {"status": "ok", "lease": lease.model_dump(mode="json")}
                if op == "pause-receipt":
                    payload = wire.AgentReceipt.model_validate(message["receipt"])
                    service.receipt(credential, UUID(message["command"]), payload)
                    return {"status": "ok"}
                if op == "heartbeat":
                    heartbeat = wire.AgentHeartbeat.model_validate(message["heartbeat"])
                    if heartbeat.observation and any(
                        f.can_transfer_files for f in heartbeat.observation.folders
                    ):
                        raise ValueError
                    result = service.heartbeat(credential, heartbeat)
                else:
                    raise ValueError
                return {"status": "ok", "data": result.model_dump(mode="json")}
        except AppError as error:
            return {"status": "duplicate" if error.status_code == 409 else "denied"}
        except (ValueError, KeyError, TypeError):
            return {"status": "denied"}
