"""One local, explicitly approved addition to a verified center copy."""

import asyncio
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from app.agents import direct_files, local_control
from app.file_gateway.mode import lock_mode
from app.file_gateway.source import AgentFileAdapter
from app.registry.resolver import configured_connection
from app.registry.security import COOKIE_NAME
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from agent.files import Root

from . import file_picker, import_storage
from .import_progress import progress
from .preferences import unique
from .wizard import OPERATIONS

LIFETIME = 120


def observed(state, binding):
    source = state.source
    expected = binding["source"]["device_id"]
    if source.problem or not source.settings or source.settings.expected_device_id != expected:
        raise ValueError
    adapter = AgentFileAdapter(
        configured_connection(source.settings, UUID(binding["source"]["node_id"])),
        expected_device_id=expected,
    )
    try:
        result = adapter.file_scope(binding["folder"])
    finally:
        adapter.close()
    device, path, mode, peers, _ = result
    if (
        device != expected
        or Path(path) != Path(binding["path"])
        or mode not in {"sendonly", "sendreceive"}
        or peers != {binding["target"]["device_id"]}
    ):
        raise ValueError
    return result


@contextmanager
def scope(state, copy, *, writing=False):
    """Keep revocation and storage changes serialized through the final link."""
    from folder_choice import checked_directory

    hub = state.hub
    control = hub.control
    with control.lock, hub.service() as service:
        (binding,) = (b for b in control.bindings.values() if b.get("copy") == copy)
        if control.stop_event.is_set() or not hub.listener or state.hub is not hub:
            raise ValueError
        db = service.db
        if writing:
            if not local_control.resolve(db, control.local_id, binding, lock=True):
                raise ValueError
            lock_mode(db, UUID(copy))
        if not local_control.current(db, control.settings, control.local_id, binding):
            raise ValueError
        revision = direct_files.storage(db, UUID(copy), control.settings).revision
        path = Path(binding["path"])
        import_storage.physical(path)
        root = Root(checked_directory(state, path))
        if list(root.identity) != binding["identity"]:
            raise ValueError
        actual = observed(state, binding)
        ignore = os.path.lexists(path / ".stignore")
        key = (
            hub,
            binding["operation"],
            control.local_id,
            binding["agent"],
            revision,
            root.identity,
            actual,
            ignore,
        )

        def recheck():
            if (
                state.hub is not hub
                or not hub.listener
                or control.stop_event.is_set()
                or actual != observed(state, binding)
                or ignore != os.path.lexists(path / ".stignore")
            ):
                raise ValueError

        yield (
            root,
            key,
            {
                "copy": copy,
                "directory": path.name,
                "ignore_rules": ignore,
                "local_device": binding["source"]["device_id"],
                "peer_device": binding["target"]["device_id"],
            },
            recheck,
        )


def validate(action, fields):
    keys = {
        "status": {"copy"},
        "pick": {"copy"},
        "cancel": {"copy", "id"},
        "publish": {"copy", "id", "confirm_write"},
    }
    if not isinstance(fields, dict) or set(fields) != keys.get(action):
        raise HTTPException(422, "invalid_import")
    copy = fields["copy"]
    if not isinstance(copy, str) or str(UUID(copy)) != copy:
        raise HTTPException(422, "invalid_import")
    if action == "publish" and fields["confirm_write"] is not True:
        raise HTTPException(403, "write_consent_required")
    return copy


class Imports:
    def __init__(self, state, authorize):
        self.state = state
        self.authorize = authorize
        self.lock = threading.Lock()
        self.pending = None
        self.receipts = {}
        self.login = object()

    def invalidate(self):
        # A request already running in a worker still carries its old Cookie header.
        # Rotate even if a platform picker is waiting. Do not block the event loop.
        self.login = object()

    def identity(self, request):
        login = self.login
        state = self.state
        channel = state.desktop
        window = channel.window
        if (
            state.role != "center"
            or state.stage != "ready"
            or not state.hub
            or getattr(state, "operation", None) in OPERATIONS
            or not window
            or not channel.authorized(request)
            or request.headers.getlist("x-scc-setup") != ["desktop-v1"]
        ):
            raise HTTPException(403, "import_denied")
        api = state.api
        owner = self.authorize(request).id
        if state.api is not api or window != channel.window or state.desktop is not channel:
            raise ValueError
        session = hashlib.sha256(request.cookies[COOKIE_NAME].encode()).digest()
        return owner, session, window, api, login

    def act(self, request, action, fields):
        copy = validate(action, fields)
        if not self.lock.acquire(blocking=False):
            raise HTTPException(409, "import_busy")
        try:
            identity = self.identity(request)
            if self.pending and self.pending["until"] <= monotonic():
                self.pending = None
            if action in ("pick", "status"):
                with scope(self.state, copy) as (root, expected, info, _):
                    if action == "status":
                        receipt = self.receipts.get((identity[0], copy))
                        if not receipt or receipt[0] != expected:
                            return dict(info, state="available", last=None, progress=None)
                        _, last, started = receipt
                        current = progress(self.state, root, last, started)
                        if self.identity(request) != identity:
                            raise ValueError
                        return dict(info, state="available", last=last, progress=current)
                self.pending = None
                path = file_picker.pick(self.state)
                if path is None:
                    return {"state": "cancelled"}
                if self.identity(request) != identity:
                    raise ValueError
                stamp, data = import_storage.selection(self.state, path)
                with scope(self.state, copy) as (root, current, _, _):
                    if current != expected:
                        raise ValueError
                    import_storage.destination(root, path.name, len(data))
                summary = dict(
                    info, id=uuid4().hex, filename=path.name, size=len(data), sha256=stamp[1]
                )
                if self.identity(request) != identity:
                    raise HTTPException(409, "selection_expired")
                self.pending = dict(
                    scope=expected,
                    path=path,
                    stamp=stamp,
                    identity=identity,
                    until=monotonic() + LIFETIME,
                    summary=summary,
                )
                return dict(summary, state="selected", expires_in=LIFETIME)

            ticket = self.pending
            if (
                not ticket
                or ticket["identity"] != identity
                or ticket["summary"]["copy"] != copy
                or ticket["summary"]["id"] != fields["id"]
            ):
                raise HTTPException(409, "selection_expired")
            self.pending = None
            if action == "cancel":
                return {"state": "cancelled"}
            stamp, data = import_storage.selection(self.state, ticket["path"])
            if ticket["stamp"] != stamp:
                raise HTTPException(409, "selection_changed")
            with scope(self.state, copy, writing=True) as (root, current, _, verify):
                if current != ticket["scope"]:
                    raise ValueError

                def recheck():
                    verify()
                    fresh, _ = import_storage.selection(self.state, ticket["path"])
                    if fresh != ticket["stamp"]:
                        raise HTTPException(409, "selection_changed")
                    if self.identity(request) != identity or monotonic() >= ticket["until"]:
                        raise HTTPException(409, "selection_expired")

                started = datetime.now(UTC)
                import_storage.publish(root, ticket["path"].name, data, recheck)
                result = dict(
                    ticket["summary"], state="published", observation="pending", verified=False
                )
                self.receipts[identity[0], copy] = (current, result, started)
                return result
        finally:
            self.lock.release()


def mount(panel, state, authorize, link_lock):
    imports = Imports(state, authorize)

    @panel.post("/_desktop/import/{action}")
    async def perform(action: str, request: Request):
        if (
            request.url.query
            or len(request.headers.getlist("content-type")) != 1
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
        ):
            raise HTTPException(415)
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 1024:
                raise HTTPException(413)
            raw.extend(part)
        try:
            fields = json.loads(raw, object_pairs_hook=unique)
            if action == "publish":
                async with link_lock:
                    result = await asyncio.to_thread(imports.act, request, action, fields)
            else:
                result = await asyncio.to_thread(imports.act, request, action, fields)
        except HTTPException:
            raise
        except Exception:
            # Never include the source path, credentials or adapter errors in a reply.
            raise HTTPException(409, "import_unavailable") from None
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return imports
