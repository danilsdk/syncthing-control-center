"""Short-lived, two-party folder grants over the existing outbound device channel."""

import socket
import threading
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from app.agents import protocol as wire
from app.agents.local_control import enrolled
from app.agents.service import AgentService
from app.contracts.interfaces import SystemClock
from app.models import DeviceAgent, Folder, ManagedNode, ProvisioningAttempt
from app.provisioning.consent import LIFETIME, SIDE, LocalConsent, Offer, fingerprint
from app.provisioning.execute import Journal, Plan, execute
from app.provisioning.preview import Selection, preview
from app.provisioning.remote import RemoteEndpoint
from app.syncthing_adapter.provisioning import ConfigurationChanged
from app.syncthing_adapter.transport import WriteAborted
from file_control import choice
from folder_choice import endpoint, pick, registered_directory, suggested_directory
from local_syncthing import REF
from sqlalchemy import select


def registration(db, state, agent_id, *, lock=False):
    agent = db.get(DeviceAgent, agent_id, with_for_update=lock)
    if (
        not agent
        or not agent.confirmed_at
        or not AgentService._fresh(agent, SystemClock().now_utc())
    ):
        raise WriteAborted()
    local = db.scalar(select(ManagedNode).filter_by(connection_ref=REF))
    peer = db.get(ManagedNode, agent.node_id)
    policy = wire.AgentPolicy(folders=agent.folders)
    if (
        not local
        or not local.enabled
        or not state.source.settings
        or local.syncthing_device_id != state.source.settings.expected_device_id
        or not peer
        or not peer.enabled
        or peer.connection_ref is not None
        or peer.syncthing_device_id != agent.device_id
        or (any(p.allow_files or p.allow_pause for p in policy.folders) and not enrolled(agent))
    ):
        raise WriteAborted()
    return agent, local.id, policy.folders


def summary(offer):
    return dict(
        operation=str(offer.operation),
        label=offer.label,
        mode=offer.mode,
        others=[
            m for m in offer.members if m not in (offer.source.device_id, offer.target.device_id)
        ],
    )


class Exchange:
    def __init__(self, state, owner, agent_id, path, selected=None, control=False):
        self.requested = control
        self.control = None
        self.local_choice = None
        self.state = state
        self.owner = owner
        self.phase = "waiting"
        self.check_owner = None
        self.deadline = monotonic() + LIFETIME
        self.confirmation = None
        self.completed = 0
        self.plan = None
        with state.db.session() as db:
            agent, local_id, policy = registration(db, state, agent_id)
            self.name = agent.display_name
            source = Selection(
                node_id=local_id,
                device_id=state.source.settings.expected_device_id,
                directory_id=uuid4(),
            )
            target = Selection(
                node_id=agent.node_id, device_id=agent.device_id, directory_id=uuid4()
            )
        self.local = endpoint(
            state, source, path, lambda side: self.live() and side == self.initial
        )
        try:
            folders = self.local.adapter.local_inventory().folders
            folder_id = next(
                (f.folder_id for f in folders if Path(f.path) == path), "scc-" + uuid4().hex[:16]
            )
            if selected and selected != (source.node_id, folder_id):
                raise ConfigurationChanged()
            if len(policy) >= 100 and not any(p.folder_id == folder_id for p in policy):
                raise ValueError
            self.initial = self.local.observe(target, folder_id)
            if (
                (selected is not None and not self.initial.existing)
                or self.initial.conflicts
                or self.initial.mode not in ("sendreceive", "sendonly")
                or self.initial.directory.contents == "missing"
            ):
                raise ValueError
            self.offer = Offer(
                operation=uuid4(),
                agent_id=agent_id,
                source=source,
                target=target,
                origin=socket.gethostname()[:80].strip() or "SCC",
                label=path.name[:80].strip() or "Папка",
                folder_id=folder_id,
                mode=self.initial.mode,
                members=self.initial.members,
            )
            if control:
                if state.hub.control.configured(folder_id):
                    raise ValueError
                if set(self.initial.members) - {source.device_id, target.device_id}:
                    raise ValueError
                self.local_choice = choice(self.offer, path)
            self.remote = RemoteEndpoint(self.offer, self.permitted)
        except Exception:
            self.local.adapter.close()
            raise

    def live(self):
        return not self.remote.stopped and monotonic() < self.deadline

    def validate(self, db, *, lock=False):
        offer = self.offer
        agent, local_id, policy = registration(db, self.state, offer.agent_id, lock=lock)
        if (
            agent.device_id != offer.target.device_id
            or agent.node_id != offer.target.node_id
            or local_id != offer.source.node_id
            or agent.display_name != self.name
            or not self.live()
        ):
            raise WriteAborted()
        return agent, policy

    def permitted(self):
        try:
            if not self.live() or not self.check_owner or not self.check_owner():
                return False
            with self.state.db.session() as db:
                self.validate(db)
            return True
        except Exception:
            return False

    def stop(self, phase):
        self.remote.close()
        self.phase = phase
        self.confirmation = None
        if not self.check_owner:
            self.local.adapter.close()

    def approve(self):
        if self.phase == "waiting" and self.remote.approved:
            reviewed = preview(self.initial, self.remote.approved)
            if reviewed.blocked:
                self.stop("changed")
                return
            self.plan = Plan(self.offer.operation, self.owner, reviewed)
            self.phase = "review"
            self.confirmation = str(uuid4())

    def apply(self):
        try:
            progress = execute(
                self.plan,
                self.local,
                self.remote,
                Journal(self.state.db),
                authorized=lambda plan: plan == self.plan and self.live(),
            )
            self.completed = progress.completed
            if progress.status == "review":
                return "changed"
            if progress.status == "denied":
                return "cancelled"
            if progress.status != "verified":
                return "pending"
            # Only extend observation after readback and durable device acknowledgement.
            self.remote.request("watch")
            if not self.permitted():
                return "cancelled"
            with self.state.db.session() as db:
                agent, policy = self.validate(db, lock=True)
                if not any(p.folder_id == self.offer.folder_id for p in policy):
                    if len(policy) >= 100:
                        return "changed"
                    extra = wire.AgentFolderPolicy(folder_id=self.offer.folder_id)
                    agent.folders = [*agent.folders, extra.model_dump(mode="json")]
                    db.commit()
            if self.control:
                if choice(self.offer, self.local.directory) != self.local_choice:
                    return "changed"
                self.state.hub.control.accept(self.local_choice.copy())
            return "verified"
        except WriteAborted:
            return "cancelled"
        except ConfigurationChanged:
            return "changed"
        except Exception:
            # Even a failed acknowledgement may follow a committed change.
            return "pending"

    def outcomes(self):
        # A retry may add another attempt for the same step. Show only its latest disposition.
        if not self.plan or self.phase == "review":
            return []
        rows = {}
        with self.state.db.session() as db:
            query = (
                select(
                    ProvisioningAttempt.node_id,
                    ProvisioningAttempt.action,
                    ProvisioningAttempt.status,
                )
                .filter_by(operation_id=self.offer.operation, owner_id=self.owner)
                .order_by(ProvisioningAttempt.sequence)
            )
            for node_id, action, status in db.execute(query):
                rows[node_id, action] = dict(node_id=str(node_id), action=action, status=status)
        return list(rows.values())

    def view(self):
        approved = self.remote.approved
        return dict(
            **summary(self.offer),
            phase=self.phase,
            control_requested=self.requested,
            control_agreed=bool(self.control),
            source_node_id=str(self.offer.source.node_id),
            target_node_id=str(self.offer.target.node_id),
            agent_id=str(self.offer.agent_id),
            syncthing_folder_id=self.offer.folder_id,
            outcomes=self.outcomes(),
            peer=self.name,
            peer_id=self.offer.target.device_id[:7],
            path=str(self.local.directory),
            confirmation=self.confirmation,
            source=self.initial.directory.contents,
            target=approved.directory.contents if approved else None,
            completed=self.completed,
            steps=list(self.initial.steps),
            peer_steps=list(approved.steps) if approved else [],
            expires=max(0, int(self.deadline - monotonic())),
        )


class Sharing:
    """One bounded exchange. Never hold the interaction lock across a picker or execute()."""

    def __init__(self, state):
        self.state = state
        self.job = None
        self.lock = threading.Lock()
        self.choosing = False
        self.generation = 0
        self.last_verified = None
        self.last_change = None

    def close(self):
        with self.lock:
            self.generation += 1
            self.last_verified = None
            self.last_change = None
            if self.job:
                self.job.stop("cancelled")
                self.job = None

    def _active(self):
        job = self.job
        if job and not job.remote.stopped and not job.live():
            job.stop("expired")
        return job

    def available(self, agent_id):
        with self.lock:
            job = self._active()
            return bool(job and job.live() and job.offer.agent_id == agent_id)

    def poll(self, session, message):
        with self.lock:
            job = self._active()
            if self.last_change and self.last_change == (
                session.agent_id, session.device_id, message.get("operation")
            ):
                return dict(status="changed", operation=self.last_change[2])
            previous = self.last_verified
            if previous and previous == (
                session.agent_id,
                session.device_id,
                message.get("operation"),
            ):
                return dict(status="verified", operation=previous[2])
            if (
                not job
                or session.agent_id != job.offer.agent_id
                or session.device_id != job.offer.target.device_id
            ):
                return {"status": "idle"}
            op = str(job.offer.operation)
            if message.get("operation") is None:
                if job.live():
                    return dict(
                        status="offer",
                        offer=job.offer.model_dump(mode="json"),
                        control=job.requested,
                        expires=int(job.deadline - monotonic()),
                    )
                return {"status": "idle"}
            if message["operation"] != op:
                return {"status": "idle"}
            if not job.live():
                return dict(status=job.phase, operation=op)
            if message.get("declined") is True:
                job.stop("declined")
                return dict(status="declined", operation=op)
            if "check" in message:
                valid = (
                    job.remote.ticket_active(message["check"], message["kind"]) and job.permitted()
                )
                return dict(status="ok" if valid else "denied", operation=op)
            command = job.remote.poll(message.get("approval"), message.get("reply"))
            if job.remote.approved and job.control is None:
                job.control = job.requested and message.get("control") is True
            job.approve()
            return dict(status="active", operation=op, command=command)

    def idle(self):
        settings = self.state.source.settings
        local_id = None
        if settings and not self.state.source.problem:
            with self.state.db.session() as db:
                local_id = db.scalar(
                    select(ManagedNode.id).filter_by(
                        connection_ref=REF,
                        enabled=True,
                        syncthing_device_id=settings.expected_device_id,
                    )
                )
        return dict(
            phase="idle",
            source_node_id=str(local_id) if local_id else None,
        )

    def action(self, action, fields, owner, authorized):
        control = fields.get("control", False)
        if not isinstance(control, bool):
            raise ValueError
        if action == "start" and set(fields) - {"control"} in ({"agent"}, {"agent", "folder"}):
            with self.lock:
                if self.job or self.choosing:
                    raise ValueError
                generation = self.generation
                self.choosing = True
            try:
                agent_id = UUID(fields["agent"])
                with self.state.db.session() as db:
                    _, local_id, _ = registration(db, self.state, agent_id)
                    selected = None
                    if "folder" in fields:
                        folder = db.get(Folder, UUID(fields["folder"]))
                        if not folder or folder.node_id != local_id or not folder.present:
                            raise ValueError
                        selected = local_id, folder.syncthing_folder_id
                deadline = monotonic() + 180
                path = registered_directory(self.state, *selected) if selected else pick(self.state)
                if path is not None:
                    if monotonic() >= deadline or generation != self.generation or not authorized():
                        raise ValueError
                    job = Exchange(self.state, owner, agent_id, path, selected, control)
                    with self.lock:
                        if generation != self.generation or not authorized():
                            job.stop("cancelled")
                            raise ValueError
                        self.job = job
            finally:
                with self.lock:
                    self.choosing = False
            action = "status"
        with self.lock:
            job = self._active()
            if job and job.owner != owner:
                raise ValueError
            if action == "status":
                return job.view() if job else self.idle()
            if not job or fields.get("operation") != str(job.offer.operation):
                raise ValueError
            if action == "cancel" and set(fields) == {"operation"}:
                if job.live():
                    job.stop("cancelled")
                elif not job.check_owner:
                    if job.phase == "changed":
                        self.last_change = (
                            job.offer.agent_id, job.offer.target.device_id, str(job.offer.operation)
                        )
                    if job.phase == "verified":
                        self.last_verified = (
                            job.offer.agent_id,
                            job.offer.target.device_id,
                            str(job.offer.operation),
                        )
                    self.job = None
                    return self.idle()
                return job.view()
            if (
                action != "apply"
                or set(fields) != {"operation", "confirmation"}
                or job.phase not in ("review", "pending")
                or not job.live()
                or not job.confirmation
                or fields["confirmation"] != job.confirmation
            ):
                raise ValueError
            job.confirmation = None
            job.phase = "applying"
            job.check_owner = authorized
        outcome = job.apply()
        with self.lock:
            job.check_owner = None
            if job.remote.stopped:
                job.local.adapter.close()
            elif outcome == "pending" and job.live():
                job.confirmation = str(uuid4())
                job.phase = outcome
            else:
                job.stop(outcome if job.live() else "expired")
            return job.view()


class Receiver:
    """A pinned center can offer a folder, never choose a location or grant consent."""

    def __init__(self, state, device):
        self.state = state
        self.device = device
        self.consent = None
        self.phase = "idle"
        self.reply = None
        self.lock = threading.RLock()
        self.picking = False
        self.suggestion = None
        self.answered = {}
        self.requested = False
        self.file_choice = None
        self.decline_pending = False

    def close(self, phase="cancelled"):
        with self.lock:
            if self.consent:
                self.consent.cancelled = True
                self.phase = phase
                if self.consent.endpoint:
                    self.consent.endpoint.adapter.close()

    def _active(self):
        if self.consent and not self.consent.live() and not self.consent.cancelled:
            self.close("expired")
        return self.consent

    def view(self):
        grant = self._active()
        if not grant:
            return dict(phase="idle")
        return dict(
            **summary(grant.offer),
            control_requested=self.requested,
            control_agreed=bool(self.file_choice),
            phase=self.phase,
            suggestion=str(self.suggestion)
            if self.suggestion and self.phase == "offered"
            else None,
            peer=grant.offer.origin,
            peer_id=grant.offer.source.device_id[:7],
            expires=max(0, int(grant.deadline - monotonic())),
            choice=str(grant.offer.target.directory_id) if grant.chosen else None,
            path=str(grant.endpoint.directory) if grant.endpoint else None,
            target=grant.chosen.directory.contents if grant.chosen else None,
        )

    def action(self, action, fields, *, request=None):
        with self.lock:
            if action == "status":
                return self.view()
            grant = self._active()
            if (
                not grant
                or fields.get("operation") != str(grant.offer.operation)
                or not grant.live()
            ):
                raise ValueError
            if action == "decline" and set(fields) == {"operation"}:
                self.decline_pending = True
                self.close("declined")
                return self.view()
            if self.device.status != "online" or self.device.stop.is_set():
                raise ValueError
            desktop = getattr(self.state, "desktop", None)
            window = desktop.window if desktop else None
            if desktop and (
                not window
                or not desktop.authorized(request)
                or self.state.device is not self.device
                or not self.device.summary()["fresh"]
            ):
                raise ValueError
            if action == "allow" and set(fields) - {"control"} == {"operation", "choice"}:
                if grant.approved or not grant.chosen:
                    raise ValueError
                selected = fields.get("control", False)
                if not isinstance(selected, bool) or (selected and not self.requested):
                    raise ValueError
                binding = choice(grant.offer, grant.endpoint.directory) if selected else None
                grant.approve(UUID(fields["choice"]))
                self.file_choice = binding
                self.phase = "allowed"
                return self.view()
            if (
                action not in ("choose", "create")
                or set(fields) != {"operation"}
                or grant.chosen
                or self.picking
                or (action == "create" and not self.suggestion)
            ):
                raise ValueError
            self.picking = True
            suggestion = self.suggestion
        try:
            path = suggestion if action == "create" else pick(self.state)
            with self.lock:
                if (
                    self._active() is not grant
                    or not grant.live()
                    or self.device.status != "online"
                    or self.device.stop.is_set()
                    or (desktop and (
                        desktop.window != window
                        or self.state.device is not self.device
                        or not self.device.summary()["fresh"]
                    ))
                ):
                    raise ValueError
                if path is not None:
                    local = endpoint(
                        self.state,
                        grant.offer.target,
                        path,
                        lambda side: grant.live() and grant.approved and side == grant.chosen,
                    )
                    try:
                        if action == "create":
                            before = local.observe(grant.offer.source, grant.offer.folder_id)
                            if (
                                before.conflicts
                                or before.directory.contents != "missing"
                                or not grant.live()
                            ):
                                raise ValueError
                            # Do not reuse a path occupied since it was suggested.
                            path.mkdir(mode=0o700, exist_ok=False)
                        grant.choose(local)
                    except Exception:
                        local.adapter.close()
                        raise
                    self.phase = "selected"
                return self.view()
        finally:
            with self.lock:
                self.picking = False

    def _command(self, grant, command):
        ticket = str(UUID(command["ticket"]))
        kind = command["kind"]
        operation = str(grant.offer.operation)
        if ticket in self.answered:
            return self.answered[ticket]
        if len(self.answered) >= 128:
            raise WriteAborted()

        def permitted():
            if (
                self.device.stop.is_set()
                or self.consent is not grant
                or not grant.live()
                or not grant.endpoint.allows(grant.chosen)
            ):
                return False
            answer = self.device.request("share", operation=operation, check=ticket, kind=kind)
            return (
                answer.get("operation") == operation
                and answer["status"] == "ok"
                and grant.live()
                and not self.device.stop.is_set()
            )

        reply = dict(ticket=ticket, status="unknown")
        self.answered[ticket] = reply
        try:
            if command["choice"] != str(grant.offer.target.directory_id):
                raise WriteAborted()
            now = grant.current()
            if kind == "read":
                reply["view"] = SIDE.dump_python(now, mode="json")
            elif kind == "write":
                if (
                    not now.steps
                    or now.steps[0] not in grant.chosen.steps
                    or fingerprint(now) != command["expected"]
                ):
                    raise ConfigurationChanged()
                grant.endpoint.send(now, permitted)
            elif kind == "watch":
                if now.steps or not permitted():
                    raise WriteAborted()
                self._watch(grant.offer.folder_id)
                if self.file_choice:
                    if self.file_choice != choice(grant.offer, grant.endpoint.directory):
                        raise ConfigurationChanged()
                    self.device.controls.accept(self.file_choice)
            else:
                raise WriteAborted()
            reply["status"] = "ok"
        except WriteAborted:
            reply["status"] = "denied"
        except ConfigurationChanged:
            reply["status"] = "changed"
        except Exception:
            # Unknown outcome. The journal requires a fresh read before another write.
            pass
        return reply

    def _watch(self, folder_id):
        device = self.device
        before = device.record["watch"]
        if folder_id not in before:
            device.record["watch"] = [*before, folder_id]
            try:
                profile = device.profile()
                device.save()
                device.worker.profile = profile
            except Exception:
                device.record["watch"] = before
                raise

    def tick(self):
        with self.lock:
            grant = self._active()
            active = grant and (grant.live() or self.decline_pending)
            op = str(grant.offer.operation) if active else None
            approval = (
                SIDE.dump_python(grant.chosen, mode="json") if active and grant.approved else None
            )
            fields = dict(
                operation=op,
                approval=approval,
                control=bool(self.file_choice) and approval is not None,
                declined=self.decline_pending,
                reply=self.reply if active else None,
            )
        answer = self.device.request("share", **fields)
        with self.lock:
            if self.device.stop.is_set() or grant is not self.consent:
                return False
            self.reply = None
            if op is None and answer["status"] == "offer":
                offer = Offer.model_validate(answer["offer"])
                profile = self.device.worker.profile
                if (
                    offer.agent_id != profile.agent_id
                    or offer.target.device_id != profile.device_id
                    or offer.source.device_id == profile.device_id
                    or offer.mode not in ("sendreceive", "sendonly")
                    or (grant and grant.offer.operation == offer.operation)
                ):
                    return False
                self.requested = answer.get("control") is True
                self.file_choice = None
                self.consent = LocalConsent(offer, int(answer["expires"]))
                self.suggestion = (
                    None
                    if offer.target.device_id in offer.members
                    else suggested_directory(self.state)
                )
                self.answered.clear()
                self.phase = "offered"
                self.decline_pending = False
                return True
            if op is None:
                return False
            if self.decline_pending:
                if fields["declined"]:
                    self.decline_pending = False
                return False
            if answer.get("operation") != op or answer["status"] != "active":
                terminal = answer.get("status")
                if answer.get("operation") != op or terminal not in {"verified", "changed", "expired"}:
                    terminal = "cancelled"
                self.close(terminal)
                return False
            command = answer.get("command")
            if not command:
                return True
        reply = self._command(grant, command)
        with self.lock:
            if self.consent is grant:
                self.reply = reply
        return True
