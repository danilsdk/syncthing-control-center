"""A center requests consent. Only the local panel can approve a concrete directory."""

import json
import threading
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from app.agents import pause_consent as policy
from app.contracts.errors import AppError
from app.models import Folder
from local_stack import write_private

from agent.files import Root

LIFETIME = 300


class Requests:
    """Pending requests expire on restart. Only acknowledged choices survive."""

    def __init__(self, state, hub):
        self.hub = hub
        self.lock = threading.RLock()
        self.path = state.home / "pause-permissions.json"
        self.entries = json.loads(self.path.read_bytes()) if self.path.is_file() else {}

    def save(self):
        granted = {k: v for k, v in self.entries.items() if v["state"] == "granted"}
        write_private(self.path, json.dumps(granted).encode())

    def agents(self):
        with self.lock:
            return {v["agent"] for v in self.entries.values() if v["state"] == "granted"}

    @staticmethod
    def expire(item):
        if item["state"] == "waiting" and monotonic() >= item["deadline"]:
            item["state"] = "expired"

    def action(self, action, fields):
        copy = str(UUID(fields["copy"]))
        with self.lock, self.hub.service() as service:
            agent = service._agent(UUID(fields["agent"]))
            folder = service.db.get(Folder, UUID(copy))
            if not folder or self.hub.control.data.get("agent") == str(agent.id):
                raise ValueError
            key = dict(
                copy=copy,
                agent=str(agent.id),
                device=agent.device_id,
                node=str(agent.node_id),
                folder=folder.syncthing_folder_id,
            )
            if not policy.matches(service.db, agent, key):
                raise ValueError
            item = self.entries.get(copy)
            if item and any(item[k] != v for k, v in key.items()):
                item = None
            if item:
                self.expire(item)
            if action == "pause-request":
                if (
                    not self.hub.listener
                    or not service._fresh(agent, service.clock.now_utc())
                    or not policy.observed(agent, key["folder"])
                ):
                    raise ValueError
                if not item or item["state"] not in ("waiting", "granted"):
                    item = dict(
                        key,
                        operation=str(uuid4()),
                        state="waiting",
                        deadline=monotonic() + LIFETIME,
                    )
                    self.entries[copy] = item
            elif action == "pause-stop":
                if not item or fields.get("operation") != item["operation"]:
                    raise ValueError
                policy.set_allowed(service, agent, key["folder"], False)
                item["state"] = "revoked"
                self.save()
                service.db.commit()
            elif action != "pause-status":
                raise ValueError
            status = item["state"] if item else "idle"
            if status == "granted" and not (
                service._fresh(agent, service.clock.now_utc())
                and policy.observed(agent, key["folder"], writable=True)
            ):
                status = "confirming"
            return dict(
                copy=copy,
                agent=str(agent.id),
                status=status,
                operation=item["operation"] if item else None,
            )

    def sync(self, service, credential, decisions):
        # Enter the permission lock before acquiring the device row, as in action().
        with self.lock:
            agent = service._authenticated(credential)
            if not isinstance(decisions, dict) or len(decisions) > 100:
                raise ValueError
            result = []
            dirty = False
            for item in self.entries.values():
                if item["agent"] != str(agent.id):
                    continue
                self.expire(item)
                if item["state"] not in ("waiting", "granted"):
                    continue
                operation = item["operation"]
                decision = decisions.get(operation)
                valid = policy.matches(service.db, agent, item)
                if not valid or decision == "deny":
                    policy.set_allowed(service, agent, item["folder"], False)
                    item["state"] = (
                        "declined" if valid and item["state"] == "waiting" else "revoked"
                    )
                    dirty = True
                    continue
                if (
                    item["state"] == "waiting"
                    and decision == "allow"
                    and service._fresh(agent, service.clock.now_utc())
                    and policy.observed(agent, item["folder"])
                ):
                    item.pop("deadline")
                    item["state"] = "granted"
                    dirty = True
                if item["state"] == "granted" and decision != "allow":
                    # Never resurrect a device consent lost on reboot or profile replacement.
                    policy.set_allowed(service, agent, item["folder"], False)
                    item["state"] = "revoked"
                    dirty = True
                    continue
                policy.set_allowed(service, agent, item["folder"], item["state"] == "granted")
                result.append(
                    {
                        k: item[k]
                        for k in ("operation", "copy", "folder", "state", "agent", "device", "node")
                    }
                )
            # The DB may outlive either permissions file. Do not retain orphaned
            # LAN grants, or touch permissions of separately enrolled agents.
            if policy.enrolled(agent):
                granted = {i["folder"] for i in result if i["state"] == "granted"}
                for entry in agent.folders:
                    if entry.get("allow_pause") and entry["folder_id"] not in granted:
                        policy.set_allowed(service, agent, entry["folder_id"], False)
            if dirty:
                self.save()
            service.db.commit()
            return result


class LocalChoices:
    def __init__(self, state, device):
        self.device = device
        self.path = state.home / "pause-consent.json"
        self.lock = threading.RLock()
        self.accepted = json.loads(self.path.read_bytes()) if self.path.is_file() else {}
        self.denied = set()
        self.offers = {}
        self.active = {}

    def save(self):
        write_private(self.path, json.dumps(self.accepted).encode())

    def inventory(self, session=None):
        snapshot = self.device.adapter.local_inventory()
        if session is not None and snapshot.session != session:
            raise ValueError
        if snapshot.device_id != self.device.record["device_id"]:
            raise ValueError
        return {f.folder_id: f for f in snapshot.folders if f.basic}

    @staticmethod
    def identify(folder):
        root = Root(Path(folder.path))
        return dict(path=str(root.path), identity=list(root.identity))

    def decisions(self):
        with self.lock:
            if self.accepted:
                inventory = self.inventory()
                for op, grant in list(self.accepted.items()):
                    try:
                        actual = self.identify(inventory[grant["folder"]])
                        if grant["agent"] != self.device.record["agent_id"] or any(
                            grant[k] != v for k, v in actual.items()
                        ):
                            raise ValueError
                    except (AppError, OSError, KeyError, ValueError):
                        self.deny(op)
            # Stop reporting once the center has removed the operation.
            return {op: "allow" for op in self.accepted} | {op: "deny" for op in self.denied}

    def sync(self, session, items, sent):
        with self.lock:
            offered = {}
            active = {}
            if items:
                inventory = self.inventory()
                for row in items:
                    if (
                        row["agent"] != str(session.agent_id)
                        or row["device"] != session.device_id
                        or row["folder"] not in self.device.record["watch"]
                        or row["folder"] not in inventory
                    ):
                        continue
                    op = str(UUID(row["operation"]))
                    try:
                        local = self.identify(inventory[row["folder"]])
                    except (AppError, OSError, ValueError):
                        continue
                    item = dict(row, **local)
                    if op in self.offers and self.offers[op] != item:
                        self.deny(op)
                        continue
                    if (
                        row["state"] == "waiting"
                        and op not in self.denied
                        and op not in self.accepted
                    ):
                        offered[op] = item
                    elif row["state"] == "granted":
                        previous = self.accepted.get(op)
                        if previous and all(
                            previous[k] == v for k, v in item.items() if k != "state"
                        ):
                            active[row["folder"]] = item
            self.offers, self.active = offered, active
            live = {row["operation"] for row in items}
            for op in sent.keys() - live:
                self.denied.discard(op)
                if self.accepted.pop(op, None):
                    self.save()

    def view(self):
        with self.lock:
            return [
                dict(operation=row["operation"], path=row["path"], status=row["state"])
                for row in [
                    *self.offers.values(),
                    *(dict(entry, state="accepted") for entry in self.accepted.values()),
                ]
            ]

    def deny(self, operation):
        self.denied.add(operation)
        self.accepted.pop(operation, None)
        self.offers.pop(operation, None)
        self.active = {f: v for f, v in self.active.items() if v["operation"] != operation}
        self.save()

    def decide(self, action, operation):
        # Do not hold the consent lock while waiting for the worker's adapter.
        inventory = self.inventory() if action == "pause-allow" else {}
        with self.lock:
            if action == "pause-deny" and (operation in self.offers or operation in self.accepted):
                self.deny(operation)
            elif (
                action == "pause-allow"
                and operation in self.offers
                and self.device.status == "online"
            ):
                item = self.offers[operation]
                identity = self.identify(inventory[item["folder"]])
                if any(item[k] != v for k, v in identity.items()):
                    raise ValueError
                self.accepted[operation] = item
                try:
                    self.save()
                except OSError:
                    self.accepted.pop(operation, None)
                    raise
                del self.offers[operation]
            else:
                raise ValueError
            self.device.wake.set()

    def allowed(self, folder_id, session):
        # The worker checks the configured path and epoch after acquiring the lease.
        # The final transport guard already holds the adapter lock, so it only
        # rechecks revocation and the physical directory identity.
        if session is not None:
            try:
                current = self.identify(self.inventory(session)[folder_id])
            except (KeyError, OSError, AppError, ValueError):
                return False
        with self.lock:
            item = self.active.get(folder_id)
            if not item or self.device.stop.is_set():
                return False
            if session is not None:
                return all(item[k] == v for k, v in current.items())
            try:
                return list(Root(Path(item["path"])).identity) == item["identity"]
            except (OSError, AppError, ValueError):
                return False
