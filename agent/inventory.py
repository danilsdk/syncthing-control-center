"""Inventory explicitly selected local roots. Never queue data for later transmission."""

import os
from collections import deque
from pathlib import Path

from app.agents import inventory_protocol as wire
from app.agents.files_protocol import FileVersion, visible_name
from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError
from app.delivery.inventory import InventoryLimit, snapshot
from app.demo_files import MAX_FILES, QUOTA
from app.file_gateway.storage import _readable, _version

from agent.center import CenterError


def _scan(directory):
    windows = not hasattr(directory, "fd")
    root = directory.root if windows else None
    names = root.path if windows else directory.fd
    found = {}
    total = 0
    with os.scandir(names) as entries:
        for index, entry in enumerate(entries):
            if index >= 4096:
                raise InventoryLimit()
            try:
                name = visible_name(entry.name)
            except ValueError:
                continue
            if len(found) >= MAX_FILES:
                raise InventoryLimit()
            found[name] = None
            try:
                # Windows DirEntry.stat reports zero inode and volume ID.
                info = Path(entry.path).lstat() if windows else entry.stat(follow_symlinks=False)
                if not _readable(info):
                    continue
                total += info.st_size
                if total > QUOTA:
                    raise InventoryLimit()
                if windows:
                    metadata, data = directory.snapshot(name)
                    if len(data) != info.st_size or _version(Path(entry.path).lstat()) != _version(
                        info
                    ):
                        continue
                    digest = metadata["sha256"]
                else:
                    stable = snapshot(directory, name, info)
                    if stable is None:
                        continue
                    digest = stable.sha256
            except (OSError, AppError):
                continue
            found[name] = (_version(info), digest)
    return found


def collect(device, plan, previous):
    """Two independent reads, including a digest even when size and mtime match."""
    fields = dict(folder_uuid=plan.folder_uuid, request_id=plan.request_id)
    try:
        with device.directory(plan) as directory:
            current = _scan(directory)
    except InventoryLimit:
        return wire.InventoryReport(**fields, status="limit"), None
    except (AdapterError, AppError, OSError, ValueError):
        return wire.InventoryReport(**fields, status="unavailable"), None

    known = previous or {}
    pending = set(known) - set(current)
    stable = []
    for name, item in current.items():
        if item is None or known.get(name) != item:
            pending.add(name)
        else:
            fingerprint, digest = item
            stable.append(FileVersion(filename=name, size=fingerprint[2], sha256=digest))
    report = wire.InventoryReport(
        **fields,
        status="initial" if previous is None else "settling" if pending else "complete",
        files=tuple(stable),
        pending=tuple(sorted(pending)),
    )
    return report, current


class Scans:
    """One bounded entry per approved root. Hints never displace the periodic pass."""

    def __init__(self):
        self.cursor = 0
        self.queue = deque()
        self.previous = {}

    def schedule(self, allowed, adapter):
        if not allowed:
            self.queue.clear()
            self.previous.clear()
            self.cursor = 0
            return ()
        if not self.queue:
            self.queue.extend(sorted(allowed))
        hints = set()
        try:
            batch = adapter.read_events(self.cursor, timeout_seconds=0)
            for event in batch.events:
                self.cursor = event.id
                if event.syncthing_folder_id in allowed:
                    hints.add(event.syncthing_folder_id)
        except AdapterError:
            self.cursor = 0
        # Always leave room for a cold folder, even under a stream of events.
        due = []
        while self.queue and len(due) < 3:
            name = self.queue.popleft()
            if name in allowed:
                due.append(name)
        return tuple(due + sorted(hints - set(due))[:1])

    def poll(self, device, allowed, adapter):
        allowed = set(device.config.track) & allowed
        self.previous = {k: v for k, v in self.previous.items() if k in allowed}
        due = self.schedule(allowed, adapter)
        if not due:
            return
        plans = device.center.inventory_plans(wire.InventoryRequest(folders=due))
        for folder in due:
            if not any(p.folder_id == folder for p in plans):
                self.previous.pop(folder, None)
        for plan in plans:
            if plan.folder_id not in due or plan.peer_ids is None:
                continue
            key = (plan.folder_uuid, plan.revision, plan.peer_ids)
            before = self.previous.pop(plan.folder_id, None)
            report, current = collect(
                device, plan, before[1] if before and before[0] == key else None
            )
            try:
                device.center.report_inventory(report)
            except CenterError as exc:
                if exc.status not in (404, 409):
                    raise
            else:
                if current is not None:
                    self.previous[plan.folder_id] = (key, current)
