"""Desktop-only one-file exchange. An A32 binding identifies copies, not transfer rights."""

import threading
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from app.agents import direct_files, local_inventory
from app.agents.files_protocol import visible_name
from app.agents.protocol import STALE_SECONDS
from app.registry.resolver import configured_connection
from app.syncthing_adapter import HttpSyncthingAdapter
from fastapi import HTTPException
from folder_choice import _overlap, checked_directory, pick

from agent.files import Root

from . import file_picker, import_storage, imports, peer_https

ACTIVE = {"prepared", "waiting", "channel", "staged", "publishing"}
LIFETIME = 120


def filename(name):
    if not isinstance(name, str) or any(unicodedata.category(c) in {"Cf", "Cc"} for c in name):
        raise ValueError
    return visible_name(name)


def inventory(hub, copy, agent_id):
    """Offer only versions from a current, explicitly enabled remote inventory."""
    with hub.service() as service:
        db = service.db
        mode = direct_files.active_mode(db, UUID(copy))
        folder = direct_files.folder(db, UUID(copy))
        now = datetime.now(UTC)
        agents, samples = local_inventory.samples(db, mode, folder, now)
        (agent,) = (a for a in agents if str(a.id) == agent_id)
        if not direct_files.file_agent(agent, folder.syncthing_folder_id, now):
            raise HTTPException(409, "source_offline")
        sample = samples.get(agent.id)
        versions = []
        if sample:
            for name, info in sorted(sample.files.items()):
                if info:
                    try:
                        filename(name)
                    except ValueError:
                        continue
                    versions.append(dict(filename=name, size=info[0], sha256=info[1]))
        return dict(
            name=agent.display_name,
            files=versions,
            scan=sample.status if sample else "unknown",
            observed_at=agent.last_observed_at.isoformat(),
            scan_at=sample.observed_at.isoformat() if sample else None,
        )


def outside_sync(state, directory):
    """The separate saved copy must not be forwarded to another sharing group."""
    settings = state.source.settings
    adapter = HttpSyncthingAdapter(
        configured_connection(settings, uuid4()), expected_device_id=settings.expected_device_id
    )
    try:
        for folder in adapter.local_inventory().folders:
            path = Path(folder.path).expanduser()
            if not path.is_absolute():
                raise ValueError
            shared = path.resolve()
            if len(shared.parts) <= len(directory.parts) and _overlap(shared, directory):
                raise HTTPException(409, "shared_destination")
    finally:
        adapter.close()


def target(state, directory, source, version):
    import_storage.physical(directory)
    root = Root(checked_directory(state, directory))
    if _overlap(root.path, source.path):
        raise HTTPException(409, "shared_destination")
    outside_sync(state, directory)
    import_storage.destination(root, version["filename"], version["size"])
    return root


class Outbox:
    """One local owner, one window generation, one device and one short deadline."""

    def __init__(self, state, local):
        self.state = state
        self.local = local
        self.lock = threading.RLock()
        self.selecting = threading.Lock()
        self.phase = "idle"
        self.channel = None
        self.buffer = None
        self.offer = None
        self.request = None
        self.owner = None
        self.scope = None
        self.path = None
        self.timer = None
        self.windows = {}

    def stop(self, phase):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.channel:
            self.channel.cancelled.set()
            self.channel = None
        self.phase = phase
        self.buffer = self.path = self.request = None
        self.scope = None

    def invalidate(self):
        with self.lock:
            self.stop("idle")
            self.owner = self.offer = None

    def expire(self, offer):
        with self.lock:
            if offer is self.offer and self.phase in ACTIVE:
                self.stop("unknown" if self.phase == "publishing" else "expired")

    def live(self):
        if self.phase not in ACTIVE or monotonic() >= self.until:
            self.expire(self.offer)
            raise ValueError
        if self.local.identity(self.request) != self.owner:
            raise ValueError

    def status(self, request):
        if self.phase == "idle":
            return None
        owner = self.local.identity(request)
        with self.lock:
            if self.phase == "idle":
                return None
            if self.owner != owner:
                # A stale status poll must not cancel another window's operation.
                if self.owner[2] != self.state.desktop.window:
                    self.invalidate()
                return None
            if self.phase in ACTIVE:
                try:
                    self.live()
                    if self.state.hub is not self.scope[0]:
                        raise ValueError
                except Exception:
                    if self.phase in ACTIVE:
                        self.stop("unknown" if self.phase == "publishing" else "cancelled")
            return dict(
                self.offer,
                phase=self.phase,
                directory=self.directory,
                name=self.name,
                verified=False,
            )

    def select(self, request, action, fields):
        owner = self.local.identity(request)
        key = "copy" if action == "list" and "copy" in fields else "operation"
        if set(fields) != (
            {"operation", "filename", "sha256"} if action == "fetch" else {key}
        ):
            raise ValueError
        state = self.state
        hub = state.hub
        with hub.control.lock:
            ((copy, operation),) = (
                (b["copy"], b["operation"])
                for b in hub.control.bindings.values()
                if b.get("copy") and b[key] == fields[key]
            )
        with imports.scope(state, copy) as (_, expected, info, _):
            if expected[1] != operation:
                raise ValueError
            items = inventory(hub, copy, expected[3])
        self.require_window(expected[3])
        if action == "list":
            if self.local.identity(request) != owner:
                raise ValueError
            return dict(
                items,
                **info,
                operation=operation,
                phase="available",
                read=False,
                write=False,
                verified=False,
            )

        if action == "send":
            path = file_picker.pick(state)
            if path is None:
                return None
            stamp, data = import_storage.selection(state, path)
            version = dict(filename=path.name, size=len(data), sha256=stamp[1])
            directory = info["directory"]
        else:
            (version,) = (
                v
                for v in items["files"]
                if v["filename"] == fields["filename"] and v["sha256"] == fields["sha256"]
            )
            path = pick(state, save_copy=True)
            if path is None:
                return None
            directory = path.name
        with self.lock, imports.scope(state, copy) as (source, current, _, _):
            if current != expected or self.local.identity(request) != owner or self.phase in ACTIVE:
                raise ValueError
            if action == "fetch":
                stamp = target(state, path, source, version).identity
            self.offer = dict(
                version,
                operation=operation,
                copy=copy,
                direction=action,
                id=uuid4().hex,
                device=info["peer_device"],
            )
            self.owner, self.request, self.scope = owner, request, expected
            self.directory, self.name = directory, items["name"]
            self.path, self.stamp = path, stamp
            self.until = monotonic() + LIFETIME
            self.phase = "prepared"
            self.timer = threading.Timer(LIFETIME, self.expire, (self.offer,))
            self.timer.daemon = True
            self.timer.start()
            return self.status(request)

    def act(self, request, action, fields):
        if action == "status" and set(fields) == {"copy"}:
            # Reopening a folder may only read its own pending action or receipt.
            self.local.identity(request)
            item = self.status(request)
            return item if item and item["copy"] == fields["copy"] else None
        if action in ("list", "send", "fetch"):
            if not self.selecting.acquire(False):
                raise HTTPException(409, "transfer_busy")
            try:
                with self.lock:
                    if self.phase in ACTIVE:
                        raise HTTPException(409, "transfer_busy")
                return self.select(request, action, fields)
            finally:
                self.selecting.release()
        with self.lock:
            item = self.status(request)
            if not item or fields != {"id": item["id"]}:
                raise ValueError
            if action == "cancel":
                if self.phase == "publishing":
                    raise HTTPException(409, "transfer_unknown")
                self.stop("idle")
                self.owner = self.offer = None
                return None
            if action != "confirm" or self.phase != "prepared":
                raise ValueError
            self.check()
            self.phase = "waiting"
            return self.status(request)

    def check(self):
        self.live()
        self.require_window(self.scope[3])
        with imports.scope(self.state, self.offer["copy"]) as (source, current, _, _):
            if current != self.scope:
                raise ValueError
            if self.offer["direction"] == "send":
                stamp, data = import_storage.selection(self.state, self.path)
                if stamp != self.stamp:
                    raise ValueError
                return data
            if target(self.state, self.path, source, self.offer).identity != self.stamp:
                raise ValueError
            versions = inventory(self.state.hub, self.offer["copy"], current[3])["files"]
            if not any(all(self.offer[k] == v for k, v in row.items()) for row in versions):
                raise ValueError
            return b""

    def require_window(self, agent):
        stamp = self.windows.get(agent)
        if stamp is None or not stamp <= monotonic() < stamp + STALE_SECONDS:
            raise HTTPException(409, "source_window_required")

    def pending(self, agent_id, controls, capable):
        # Never stall observation waiting on a picker, a file or another session.
        if not self.lock.acquire(False):
            return None
        try:
            now = monotonic()
            self.windows = {
                key: stamp
                for key, stamp in self.windows.items()
                if stamp <= now < stamp + STALE_SECONDS
            }
            if capable is True and controls:
                self.windows[str(agent_id)] = now
            else:
                self.windows.pop(str(agent_id), None)
            if self.phase != "waiting" or str(agent_id) != self.scope[3]:
                return None
            if capable is not True or controls.get(self.offer["operation"]) != self.offer["copy"]:
                self.stop("cancelled")
                return None
            self.live()
            return self.offer
        except Exception:
            if self.phase == "waiting":
                self.stop("cancelled")
            return None
        finally:
            self.lock.release()

    def stage(self, channel, data):
        with self.lock:
            if self.phase != "channel" or self.channel is not channel:
                raise ValueError
            result = self.check()
            self.live()
            self.buffer = data
            self.phase = "staged"
            return result

    def save(self):
        with imports.scope(self.state, self.offer["copy"], writing=True) as (
            source,
            key,
            _,
            verify,
        ):
            if key != self.scope:
                raise ValueError
            root = target(self.state, self.path, source, self.offer)
            if root.identity != self.stamp:
                raise ValueError

            def recheck():
                verify()
                outside_sync(self.state, root.path)
                self.live()

            data = peer_https.checked(self.offer, self.buffer)
            self.phase = "publishing"
            import_storage.publish(root, self.offer["filename"], data, recheck)
            self.stop("saved")

    def peer(self, hub, agent_id, message, addresses):
        with self.lock:
            if (
                self.phase not in ACTIVE
                or self.scope[0] is not hub
                or str(agent_id) != self.scope[3]
                or self.offer != message.get("offer")
                or set(message) != {"op", "credential", "action", "offer"}
            ):
                raise ValueError
            action = message["action"]
            if action in ("decline", "failed") and self.phase != "prepared":
                self.stop("unknown" if self.phase == "publishing" else action)
                return {}
            self.live()
            if action == "open" and self.phase == "waiting":
                self.check()
                channel = peer_https.Once(hub.listener, addresses, self.until)
                self.channel = channel
                self.phase = "channel"

                def failed():
                    with self.lock:
                        if self.channel is channel and self.phase in ("channel", "staged"):
                            self.stop("failed")

                return channel.start(self.offer, lambda data: self.stage(channel, data), failed)
            if action == "commit" and self.phase == "staged":
                self.check()
                if self.offer["direction"] == "fetch":
                    self.save()
                else:
                    self.phase = "publishing"
                return {}
            if (
                action == "written"
                and self.phase == "publishing"
                and self.offer["direction"] == "send"
            ):
                self.check()
                self.stop("written")
                return {}
            raise ValueError
