"""Single-executor, resumable configuration of an explicitly reviewed pair."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from threading import Lock
from typing import Literal, Protocol
from uuid import UUID

from app.contracts.interfaces import AdapterError
from app.db import Database
from app.models import ProvisioningAttempt
from app.provisioning.preview import Action, Preview, Selection, Side, preview
from app.syncthing_adapter.inventory import Peer
from app.syncthing_adapter.provisioning import ConfigurationChanged
from app.syncthing_adapter.transport import WriteAborted
from pydantic import TypeAdapter
from sqlalchemy import select

_VIEW = TypeAdapter(Preview)
_EXECUTOR = Lock()
_NORMAL = Peer(paused=False, untrusted=False, introducer=False, automatic=False)
Status = Literal["verified", "pending", "review", "denied", "unavailable", "busy"]
Role = Literal["source", "target"]


class Endpoint(Protocol):
    selection: Selection

    def observe(self, counterpart: Selection, folder_id: str) -> Side: ...
    def allows(self, approved: Side) -> bool: ...
    def send(self, expected: Side, permitted: Callable[[], bool]) -> None: ...


@dataclass(frozen=True)
class Plan:
    operation_id: UUID
    owner_id: UUID
    reviewed: Preview


@dataclass(frozen=True)
class Progress:
    status: Status
    completed: int
    total: int


def observe(source: Endpoint, target: Endpoint, folder_id: str) -> Preview:
    return preview(
        source.observe(target.selection, folder_id),
        target.observe(source.selection, folder_id),
    )


def _digest(view: Preview) -> str:
    return hashlib.sha256(_VIEW.dump_json(view)).hexdigest()


def _steps(view: Preview) -> list[tuple[Role, Action]]:
    actions: list[tuple[Role, Action]] = []
    for role, side in (("source", view.source), ("target", view.target)):
        actions.extend((role, action) for action in side.steps)
    # Both devices must be registered before either folder is offered.
    return sorted(actions, key=lambda item: item[1] != "add_device")


def _verified(before: Preview, after: Preview, role: Role, action: Action) -> bool:
    """Only the effect of this step may differ. Never infer linkage from Folder ID."""
    old = getattr(before, role)
    now = getattr(after, role)
    if after.blocked or not old.steps or old.steps[0] != action:
        return False
    expected = replace(old, steps=old.steps[1:])
    if action == "add_device":
        expected = replace(expected, peer=_NORMAL)
    else:
        members = tuple(sorted({*old.members, old.selection.device_id, old.counterpart.device_id}))
        expected = replace(expected, members=members)
        if action == "create_folder":
            if (
                old.directory.location != now.directory.location
                or now.directory.contents != "configured"
                or not now.directory.identity
                or (old.directory.identity and old.directory.identity != now.directory.identity)
            ):
                return False
            expected = replace(expected, existing=True, directory=now.directory, warnings=())
    return replace(before, **{role: expected}) == after


class Journal:
    """No open SQL transactions during network I/O."""

    def __init__(self, database: Database):
        self.database = database

    def last(self, operation_id: UUID) -> ProvisioningAttempt | None:
        with self.database.session() as db:
            return db.scalar(
                select(ProvisioningAttempt)
                .where(ProvisioningAttempt.operation_id == operation_id)
                .order_by(ProvisioningAttempt.sequence.desc())
                .limit(1)
            )

    def start(self, attempt: ProvisioningAttempt) -> None:
        with self.database.session() as db:
            db.add(attempt)
            db.commit()

    def finish(
        self, attempt: ProvisioningAttempt, status: str, verified: Preview | None = None
    ) -> None:
        with self.database.session() as db:
            row = db.get(ProvisioningAttempt, attempt.id, with_for_update=True)
            if row is None or row.status not in {"started", "unknown"}:
                raise RuntimeError("Provisioning attempt no longer pending")
            row.status = status
            row.checked_at = datetime.now(UTC)
            row.verified_digest = _digest(verified) if verified else None
            db.commit()


def execute(
    plan: Plan,
    source: Endpoint,
    target: Endpoint,
    journal: Journal,
    *,
    authorized: Callable[[Plan], bool],
) -> Progress:
    """Run on explicit confirmation or resume. An uncertain request is never replayed here."""
    reviewed = plan.reviewed
    steps = _steps(reviewed)
    total = len(steps)
    if (
        reviewed.blocked
        or reviewed.source.selection != source.selection
        or reviewed.target.selection != target.selection
    ):
        return Progress("review", 0, total)

    def permitted():
        return (
            authorized(plan) and source.allows(reviewed.source) and target.allows(reviewed.target)
        )

    def read():
        return observe(source, target, reviewed.source.folder_id)

    if not _EXECUTOR.acquire(blocking=False):
        return Progress("busy", 0, total)
    position = 0
    try:
        if not permitted():
            return Progress("denied", 0, total)
        last = journal.last(plan.operation_id)
        digest = _digest(reviewed)
        expected = digest
        sequence = 0
        if last:
            if last.plan_digest != digest or last.owner_id != plan.owner_id:
                return Progress("review", 0, total)
            position = last.position
            sequence = last.sequence
            if last.status == "changed":
                return Progress("review", position, total)
            if last.status == "verified":
                position += 1
                expected = last.verified_digest
            else:
                before = _VIEW.validate_json(last.before_json)
                fresh = read()
                if last.status in {"started", "unknown"}:
                    if _verified(before, fresh, *steps[position]):
                        journal.finish(last, "verified", fresh)
                        position += 1
                    elif fresh != before:
                        journal.finish(last, "changed")
                        return Progress("review", position, total)
                    elif last.status == "started":
                        journal.finish(last, "unknown")
                elif before != fresh:
                    return Progress("review", position, total)
                expected = _digest(fresh)

        while True:
            if not permitted():
                return Progress("denied", position, total)
            current = read()
            if current.blocked or _digest(current) != expected:
                return Progress("review", position, total)
            if position == total:
                if not permitted():
                    return Progress("denied", position, total)
                return Progress("verified" if not _steps(current) else "review", position, total)
            role, action = steps[position]
            endpoint = source if role == "source" else target
            side = getattr(current, role)
            if not side.steps or side.steps[0] != action:
                return Progress("review", position, total)
            sequence += 1
            attempt = ProvisioningAttempt(
                operation_id=plan.operation_id,
                sequence=sequence,
                owner_id=plan.owner_id,
                node_id=side.selection.node_id,
                folder_id=side.folder_id,
                position=position,
                action=action,
                plan_digest=digest,
                before_json=_VIEW.dump_json(current).decode(),
                status="started",
            )
            journal.start(attempt)
            try:
                endpoint.send(side, permitted)
                updated = read()
            except ConfigurationChanged:
                journal.finish(attempt, "changed")
                return Progress("review", position, total)
            except WriteAborted:
                journal.finish(attempt, "rejected")
                return Progress("denied", position, total)
            except AdapterError:
                journal.finish(attempt, "unknown")
                return Progress("pending", position, total)
            if not _verified(current, updated, role, action):
                if current == updated:
                    journal.finish(attempt, "unknown")
                    return Progress("pending", position, total)
                journal.finish(attempt, "changed")
                return Progress("review", position, total)
            journal.finish(attempt, "verified", updated)
            expected = _digest(updated)
            position += 1
    except ConfigurationChanged:
        return Progress("review", position, total)
    except AdapterError:
        return Progress("unavailable", position, total)
    finally:
        _EXECUTOR.release()
