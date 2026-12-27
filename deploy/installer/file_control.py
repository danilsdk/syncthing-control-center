"""Local, opt-in file control for verified two-device shares. Paths never cross the LAN."""

import json
import secrets
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from app.agents import files_protocol as files
from app.agents import inventory_protocol as inventory
from app.agents import local_control as policy
from app.agents import protocol as wire
from app.contracts.errors import AppError
from app.models import DeviceAgent
from app.syncthing_adapter import HttpSyncthingAdapter
from local_stack import write_private

from agent.center import CenterError
from agent.files import DeviceFiles, LocalFiles, Root
from agent.profile import Profile
from agent.worker import Worker


def choice(offer, directory):
    root = Root(directory)
    return dict(
        operation=str(offer.operation),
        agent=str(offer.agent_id),
        source=offer.source.model_dump(mode="json"),
        target=offer.target.model_dump(mode="json"),
        folder=offer.folder_id,
        path=str(directory),
        identity=list(root.identity),
    )


def public_choices(bindings):
    return [
        dict(operation=b["operation"], label=Path(b["path"]).name, active=bool(b.get("copy")))
        for b in bindings.values()
    ]


class BoundFiles(DeviceFiles):
    """Also pin inode, peer and center UUID across process restarts."""

    @contextmanager
    def directory(self, plan, *, writable=False):
        binding = self.bindings.get(plan.folder_id)
        if (
            writable
            or not binding
            or tuple(plan.peer_ids or ()) != (binding["peer"],)
            or str(getattr(plan, "folder_uuid", binding["copy"])) != binding["copy"]
            or not self.still_allowed(binding)
        ):
            raise AppError(409, "scope_changed", "Local approval changed")
        with super().directory(plan) as directory:
            yield directory
        if not self.still_allowed(binding):
            raise AppError(409, "scope_changed", "Local approval changed")


def attach(worker, grants, other, allowed):
    selected = {}
    paths = {}
    for folder_id, grant in grants.items():
        path = Path(grant["path"])
        try:
            if list(Root(path).identity) != grant["identity"]:
                continue
        except (OSError, AppError, ValueError):
            continue
        selected[folder_id] = dict(grant, peer=grant[other]["device_id"])
        paths[folder_id] = path
    if not paths:
        worker.files = None
    elif not worker.files or worker.files.bindings != selected:
        reader = BoundFiles(
            worker.profile, LocalFiles(roots=paths, track=tuple(paths)), worker.center
        )
        # Compare again in case of replacement between validation and opening the root.
        if any(list(root.identity) != selected[f]["identity"] for f, root in reader.roots.items()):
            worker.files = None
            return
        reader.bindings = selected
        reader.still_allowed = allowed
        worker.files = reader


class FileClient:
    """No browser listener, upload or download method is exposed on this channel."""

    def inventory_plans(self, request):
        return [
            inventory.InventoryPlan.model_validate(item)
            for item in self.files_call("inventory", request.model_dump(mode="json"))
        ]

    def report_inventory(self, report):
        self.files_call("inventory_report", report.model_dump(mode="json"))

    def file_checks(self):
        return [
            files.VerificationPlan.model_validate(item) for item in self.files_call("verify", {})
        ]

    def file_receipt(self, receipt):
        self.files_call("verification", receipt.model_dump(mode="json"))


class DeviceChoices:
    def __init__(self, state):
        self.path = state.home / "device-control.json"
        self.lock = threading.RLock()
        self.data = json.loads(self.path.read_bytes()) if self.path.is_file() else {}
        self.enabled = set()

    def save(self):
        write_private(self.path, json.dumps(self.data).encode())

    def accept(self, binding):
        with self.lock:
            self.data[binding["folder"]] = binding
            self.save()

    def view(self, agent_id):
        with self.lock:
            return public_choices(
                {
                    f: b
                    for f, b in self.data.items()
                    if not b.get("stopped") and b["agent"] == str(agent_id)
                }
            )

    def stop(self, operation):
        with self.lock:
            for binding in self.data.values():
                if binding["operation"] == operation:
                    self.enabled.discard(operation)
                    binding["stopped"] = True
                    self.save()
                    return
            raise ValueError

    def stopped(self, agent_id):
        with self.lock:
            return [
                b["operation"]
                for b in self.data.values()
                if b.get("stopped") and not b.get("acknowledged") and b["agent"] == str(agent_id)
            ]

    def sync(self, worker, remote):
        with self.lock:
            active = {}
            changed = False
            for f, b in self.data.items():
                if (
                    b["agent"] != str(worker.profile.agent_id)
                    or b["target"]["device_id"] != worker.profile.device_id
                ):
                    continue
                if b.get("stopped") and b["operation"] not in remote:
                    b["acknowledged"] = True
                if not b.get("stopped") and b.get("copy") and b["operation"] not in remote:
                    b["stopped"] = True
                    changed = True
                copy = remote.get(b["operation"])
                if b.get("stopped") or not copy or f not in worker.profile.watch:
                    continue
                if b.get("copy") is None:
                    b["copy"] = str(UUID(copy))
                    changed = True
                if copy == b["copy"]:
                    active[f] = b
            if any(b.get("acknowledged") for b in self.data.values()):
                self.data = {f: b for f, b in self.data.items() if not b.get("acknowledged")}
                changed = True
            if changed:
                self.save()
            self.enabled = {b["operation"] for b in active.values()}
            attach(worker, active, "source", lambda b: b["operation"] in self.enabled)


class CenterControl(FileClient):
    """Use a local A18 registration for the center copy, with no network listener."""

    def __init__(self, state, hub):
        self.hub = hub
        self.state = state
        self.path = state.home / "center-control.json"
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.data = json.loads(self.path.read_bytes()) if self.path.is_file() else {}
        self.bindings = self.data.get("grants", {})
        self.worker = None

    @property
    def local_id(self):
        return UUID(self.data["agent"])

    @property
    def settings(self):
        return self.state.api.state.settings

    def save(self):
        write_private(self.path, json.dumps(self.data).encode())

    def start(self):
        with self.lock:
            if self.bindings and not self.thread:
                self.stop_event.clear()
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()
            self.wake.set()

    def close(self):
        self.stop_event.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=30)
            if self.thread.is_alive():
                raise RuntimeError("File observation still running")
            self.thread = None
        if self.worker:
            self.worker.adapter.close()
            self.worker = None

    def accept(self, binding):
        with self.lock:
            if not self.data:
                self.data = dict(
                    agent=str(uuid4()),
                    credential=secrets.token_urlsafe(32),
                    device=binding["source"]["device_id"],
                    grants=self.bindings,
                )
                self.save()
            if self.data["device"] != binding["source"]["device_id"]:
                raise ValueError
            old = self.bindings.get(binding["folder"])
            if old and old["operation"] != binding["operation"]:
                raise ValueError
            if old:
                return
            self.bindings[binding["folder"]] = binding
            try:
                self.save()
            except OSError:
                self.bindings.pop(binding["folder"])
                raise
            self.start()

    def configured(self, folder_id):
        with self.lock:
            return folder_id in self.bindings

    def copies(self):
        with self.lock:
            return [b["copy"] for b in self.bindings.values() if b.get("copy")]

    def agent_ids(self):
        with self.lock:
            return sorted({b["agent"] for b in self.bindings.values()})

    def view(self):
        with self.lock:
            return public_choices(self.bindings)

    def stop(self, operation, agent_id=None):
        with self.lock:
            for f, b in self.bindings.items():
                if b["operation"] == operation and (
                    agent_id is None or b["agent"] == str(agent_id)
                ):
                    with self.hub.service() as service:
                        for identifier in (self.local_id, UUID(b["agent"])):
                            agent = service.db.get(DeviceAgent, identifier, with_for_update=True)
                            if agent:
                                policy.permission(agent, f, False)
                        service.db.commit()
                    del self.bindings[f]
                    self.save()
                    return
            if agent_id is None:
                raise ValueError

    def current(self, db, agent_id):
        if not self.data or self.stop_event.is_set():
            return {}
        return {
            f: b
            for f, b in self.bindings.items()
            if (agent_id == self.local_id or b["agent"] == str(agent_id))
            and policy.current(db, self.settings, self.local_id, b)
        }

    def approved(self, agent_id, stopped):
        with self.lock:
            if (
                not isinstance(stopped, list)
                or len(stopped) > 100
                or not all(isinstance(op, str) for op in stopped)
            ):
                raise ValueError
            for operation in stopped:
                self.stop(operation, agent_id)
            with self.hub.service() as service:
                active = self.current(service.db, agent_id)
                return {
                    b["operation"]: b.get("copy") if f in active else None
                    for f, b in self.bindings.items()
                    if b["agent"] == str(agent_id)
                }

    def dispatch(self, credential, kind, payload):
        with self.lock, self.hub.service() as service:
            agent = service._authenticated(credential)
            grants = self.current(service.db, agent.id)
            copies = {f: b["copy"] for f, b in grants.items()}
            if not copies:
                raise ValueError
            result = policy.metadata(service, self.settings, credential, kind, payload, copies)
            service.db.commit()
            return result

    def files_call(self, kind, payload):
        try:
            return self.dispatch(self.data["credential"], kind, payload)
        except (ValueError, AppError) as error:
            raise CenterError(404) from error

    def session(self):
        with self.hub.service() as service:
            return service.session(self.data["credential"])

    def heartbeat(self, heartbeat):
        with self.hub.service() as service:
            return service.heartbeat(self.data["credential"], heartbeat)

    def prepare(self):
        source = self.state.source.settings
        if not source or source.expected_device_id != self.data["device"]:
            return False
        with self.hub.service() as service:
            if service.db.get(DeviceAgent, self.local_id) is None:
                service.register_lan_observer(
                    wire.AgentSession(
                        agent_id=self.local_id, device_id=self.data["device"], folders=[]
                    ),
                    self.data["credential"],
                    "SCC · контроль на этом компьютере",
                )
        for b in self.bindings.values():
            if b.get("copy"):
                continue
            with self.hub.service() as service:
                copy = policy.activate(service, self.settings, self.local_id, b)
                if copy:
                    service.db.commit()
                    b["copy"] = copy
                    self.save()
        with self.hub.service() as service:
            active = self.current(service.db, self.local_id)
        if not active:
            return False
        profile = Profile(
            agent_id=self.local_id,
            credential=self.data["credential"],
            device_id=self.data["device"],
            center=self.state.origin,
            loopback_http=True,
            syncthing_url=source.base_url.get_secret_value(),
            syncthing_key=source.api_key,
            watch=tuple(active),
        )
        if not self.worker:
            adapter = HttpSyncthingAdapter(
                profile.connection(), expected_device_id=profile.device_id
            )
            self.worker = Worker(profile, self, adapter)
        self.worker.profile = profile
        attach(self.worker, active, "target", self.allowed)
        return True

    def allowed(self, binding):
        with self.lock, self.hub.service() as service:
            return self.bindings.get(binding["folder"], {}).get("operation") == binding[
                "operation"
            ] and policy.current(service.db, self.settings, self.local_id, binding)

    def run(self):
        while not self.stop_event.is_set():
            self.wake.clear()
            try:
                with self.lock:
                    pending_nodes = {
                        UUID(b["source"]["node_id"])
                        for b in self.bindings.values()
                        if not b.get("copy")
                    }
                for node_id in pending_nodes:
                    self.state.api.state.registry.refresh_node(node_id)
                with self.lock:
                    ready = bool(self.bindings) and self.prepare()
                if ready:
                    self.worker.poll()
            except Exception:
                # A database restart or unavailable root must not disable normal synchronization.
                pass
            self.wake.wait(5)
