"""Single-worker reconciliation of desired folder state.

The service separates intent, send and observation.  It never calls Syncthing
directly: all source operations go through the injected ``AdapterFactory``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from app.config import Settings
from app.contracts.dto import Execution, RuleFields, RuleSnapshot
from app.contracts.interfaces import AdapterError, AdapterFactory, Clock, SyncthingAdapter
from app.contracts.locks import AdvisoryLocks, LockLease
from app.contracts.types import ExecutionStatus, mask_to_days, time_to_hhmm
from app.db import Database
from app.models import AppUser, CommandExecution, Folder, ManagedNode, SyncRule
from app.scheduling.engine import calculate_desired_paused
from app.syncthing_adapter import WriteAborted
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from . import agent_route
from .decisions import Confirmation, classify_confirmation


@dataclass(frozen=True)
class _Target:
    execution_id: UUID | None
    folder_id: UUID
    node_id: UUID
    external_folder_id: str
    desired_paused: bool
    source_session_id: str
    adapter: SyncthingAdapter
    rule_id: UUID | None
    rule_version: int | None
    rule_snapshot: dict | None
    override_expires_at: datetime | None = None


class _OverrideExpired(Exception):
    """The write was stopped before the adapter sent it."""


def _pending_for_folder(folder_id):
    return exists(
        select(CommandExecution.id).where(
            CommandExecution.folder_id == folder_id,
            CommandExecution.status == ExecutionStatus.PENDING,
        )
    )


def _rule_fields(row: SyncRule) -> RuleFields:
    return RuleFields(
        timezone=row.timezone,
        days_of_week=mask_to_days(row.days_mask),
        start_time=time_to_hhmm(row.start_time),
        end_time=time_to_hhmm(row.end_time),
        enabled=row.enabled,
    )


def _snapshot(row: SyncRule) -> RuleSnapshot:
    return RuleSnapshot(
        rule_id=row.id,
        version=row.version,
        folder_id=row.folder_id,
        **_rule_fields(row).model_dump(),
    )


def execution_to_dto(row: CommandExecution) -> Execution:
    snapshot = RuleSnapshot.model_validate(row.rule_snapshot) if row.rule_snapshot else None
    return Execution.model_validate(
        {
            "id": row.id,
            "node_id": row.node_id,
            "folder_id": row.folder_id,
            "source": row.source,
            "rule_id": row.rule_id,
            "rule_version": row.rule_version,
            "rule_snapshot": snapshot,
            "desired_paused": row.desired_paused,
            "status": row.status,
            "observed_paused": row.observed_paused,
            "restart_required": row.restart_required,
            "source_session_id": row.source_session_id,
            "created_at": row.created_at,
            "sent_at": row.sent_at,
            "verified_at": row.verified_at,
            "completed_at": row.completed_at,
            "error_code": row.error_code,
            "manual_mode": row.manual_mode,
            "override_expires_at": row.override_expires_at,
        }
    )


class ReconciliationService:
    """One bounded reconciliation pass.

    ``run_once`` is safe to call from the A0 singleton worker.  It does not run
    from API requests, so a web process cannot accidentally create a second
    executor.
    """

    def __init__(
        self,
        database: Database,
        adapters: AdapterFactory,
        clock: Clock,
        folder_locks: AdvisoryLocks,
        ensure_active: Callable[[], None] | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        self.database = database
        self.adapters = adapters
        self.clock = clock
        self.folder_locks = folder_locks
        self.ensure_active = ensure_active or (lambda: None)
        self.settings = settings

    def run_once(self) -> int:
        processed = 0
        for execution_id, source, folder_id, agent_id in self._pending_ids():
            self.ensure_active()
            if agent_id is not None:
                processed += int(agent_route.settle(self, execution_id, folder_id, agent_id))
            elif source == "manual":
                processed += int(self._process_manual(execution_id))
            else:
                processed += int(self._recover_rule_pending(execution_id))
        for folder_id, rule_id in self._active_rule_ids():
            self.ensure_active()
            processed += int(self._process_rule(folder_id, rule_id))
        return processed

    def _pending_ids(self) -> list[tuple[UUID, str, UUID, UUID | None]]:
        with self.database.session() as session:
            return [
                (
                    row.id,
                    row.source,
                    row.folder_id,
                    agent_route.bound_agent(session, row) if row.sent_at is not None else None,
                )
                for row in session.scalars(
                    select(CommandExecution)
                    .where(CommandExecution.status == ExecutionStatus.PENDING)
                    .order_by(CommandExecution.created_at, CommandExecution.id)
                )
            ]

    def _active_rule_ids(self) -> list[tuple[UUID, UUID]]:
        with self.database.session() as session:
            return list(
                session.execute(
                    select(SyncRule.folder_id, SyncRule.id)
                    .join(Folder, Folder.id == SyncRule.folder_id)
                    .join(ManagedNode, ManagedNode.id == Folder.node_id)
                    .where(
                        SyncRule.enabled.is_(True),
                        Folder.present.is_(True),
                        ManagedNode.enabled.is_(True),
                        ~_pending_for_folder(SyncRule.folder_id),
                    )
                ).all()
            )

    def _recover_rule_pending(self, execution_id: UUID) -> bool:
        """Do not replay an already-sent command after a worker restart."""

        with self.database.session() as session:
            row = session.get(CommandExecution, execution_id)
            if row is None or row.status != ExecutionStatus.PENDING:
                return False
            if row.sent_at is None:
                # A never-sent intent is stale after a new pass; the active rule
                # query will calculate a fresh target from the current clock.
                row.status = ExecutionStatus.CANCELLED
                row.error_code = "stale_intent"
            else:
                row.status = ExecutionStatus.UNKNOWN
                row.error_code = "worker_interrupted"
            row.completed_at = self.clock.now_utc()
            session.commit()
        return True

    def _commands_allowed(self, node: ManagedNode) -> bool:
        if self.settings is None:
            return True
        connection = self.settings.connections.get(node.connection_ref)
        return connection is not None and connection.allow_commands

    @staticmethod
    def _actor_active(session: Session, requested_by: UUID | None) -> bool:
        return session.scalar(select(AppUser.is_active).where(AppUser.id == requested_by)) is True

    def _manual_intent_error(
        self, session: Session, row: CommandExecution, now: datetime
    ) -> str | None:
        if row.override_expires_at is not None and now >= row.override_expires_at:
            return "override_expired"
        if not self._actor_active(session, row.requested_by):
            return "administrator_inactive"
        if row.manual_mode in ("override", "disable_rule"):
            rule = session.get(SyncRule, row.manual_rule_id)
            if (
                rule is None
                or rule.folder_id != row.folder_id
                or rule.version != row.manual_rule_version + 1
                or rule.enabled != (row.manual_mode == "override")
            ):
                return "manual_rule_changed"
        if (
            row.manual_mode != "override"
            and session.scalar(
                select(SyncRule.id).where(
                    SyncRule.folder_id == row.folder_id, SyncRule.enabled.is_(True)
                )
            )
            is not None
        ):
            return "active_rule"
        return None

    @staticmethod
    def _complete_without_confirmation(
        session: Session,
        row: CommandExecution,
        status: ExecutionStatus,
        code: str,
        now: datetime,
    ) -> None:
        row.status = status
        row.error_code = code
        row.completed_at = now
        session.commit()

    def _process_rule(self, folder_id: UUID, rule_id: UUID) -> bool:
        with self.folder_locks.folder(folder_id) as lease:
            with lease.session() as session:
                rule = session.get(SyncRule, rule_id)
                folder = session.get(Folder, folder_id)
                if rule is None or folder is None or not rule.enabled or not folder.present:
                    return False
                # The API can queue an override after _active_rule_ids() returns.
                # Revalidate under the same lease the API uses for the pending row.
                if session.scalar(select(_pending_for_folder(folder_id))):
                    return False
                node = session.get(ManagedNode, folder.node_id)
                if node is None or not node.enabled:
                    return False
                if node.connection_ref is None:
                    return self._offer_rule(session, lease, node, folder, rule)
                if not self._commands_allowed(node):
                    return False
                try:
                    adapter = self.adapters.for_node(node.id)
                except AdapterError:
                    # A resolver failure is an unavailable observation, not a
                    # worker-fatal exception. A3 records the probe failure and
                    # the next pass retries after recalculating the rule.
                    return False
                try:
                    system = adapter.read_system()
                    observed = adapter.read_folder(folder.syncthing_folder_id)
                except (AdapterError, ValueError):
                    return False
                now = self.clock.now_utc()
                override = session.scalar(CommandExecution.active_override(folder_id, now))
                if override is not None and not self._actor_active(session, override.requested_by):
                    override = None
                try:
                    desired = (
                        override.desired_paused
                        if override is not None
                        else calculate_desired_paused(_rule_fields(rule), now)
                    )
                except ValueError:
                    return False
                if desired is None or observed.paused == desired:
                    return False
                snapshot = _snapshot(rule)
                row = CommandExecution(
                    id=uuid4(),
                    node_id=node.id,
                    folder_id=folder.id,
                    source="rule",
                    rule_id=rule.id,
                    rule_version=rule.version,
                    rule_snapshot=snapshot.model_dump(mode="json"),
                    desired_paused=desired,
                    status=ExecutionStatus.PENDING,
                    created_at=self.clock.now_utc(),
                )
                session.add(row)
                session.flush()
                session.refresh(row)
                session.commit()
                row_id = row.id
                target = _Target(
                    row_id,
                    folder.id,
                    node.id,
                    folder.syncthing_folder_id,
                    desired,
                    system.source_session_id,
                    adapter,
                    rule.id,
                    rule.version,
                    snapshot.model_dump(mode="json"),
                    override.override_expires_at if override is not None else None,
                )
                sent, write_error = self._send_pending(session, row, target, lease)
        if sent:
            self._confirm(target, write_error)
        return True

    def _offer_rule(self, session, lease, node, folder, rule):
        agent = agent_route.endpoint(session, node, folder, self.clock)
        if not agent or not agent_route.ready_for_offer(session, agent, folder, self.clock):
            return False
        now = self.clock.now_utc()
        override = session.scalar(CommandExecution.active_override(folder.id, now))
        if override is not None and not self._actor_active(session, override.requested_by):
            override = None
        try:
            desired = (
                override.desired_paused
                if override
                else calculate_desired_paused(_rule_fields(rule), now)
            )
        except ValueError:
            return False
        if desired is None or folder.actual_paused == desired:
            return False
        row = CommandExecution(
            id=uuid4(),
            node_id=node.id,
            folder_id=folder.id,
            source="rule",
            rule_id=rule.id,
            rule_version=rule.version,
            rule_snapshot=_snapshot(rule).model_dump(mode="json"),
            desired_paused=desired,
            status=ExecutionStatus.PENDING,
            created_at=now,
        )
        return agent_route.dispatch(
            session,
            agent,
            folder,
            row,
            self.clock,
            lease,
            self.ensure_active,
            override.override_expires_at if override else None,
        )

    def _offer_manual(self, session, lease, node, folder, row):
        agent = agent_route.endpoint(session, node, folder, self.clock)
        now = self.clock.now_utc()
        error = self._manual_intent_error(session, row, now)
        if (
            not agent
            or agent.confirmed_at > row.created_at
            or (agent.observation.get("source_session_id") != row.source_session_id)
        ):
            error = error or "commands_disabled"
        elif not 0 <= (now - row.created_at).total_seconds() < agent_route.STALE_SECONDS:
            error = error or "stale_intent"
        if not error:
            if not agent_route.ready_for_offer(session, agent, folder, self.clock):
                return False
            if folder.actual_paused == row.desired_paused:
                row.observed_paused = folder.actual_paused
                error = "already_resumed" if row.manual_mode is None else "already_satisfied"
            elif agent_route.dispatch(
                session,
                agent,
                folder,
                row,
                self.clock,
                lease,
                self.ensure_active,
                row.override_expires_at,
            ):
                return True
            else:
                error = "stale_intent"
        self._complete_without_confirmation(session, row, ExecutionStatus.CANCELLED, error, now)
        return True

    def _process_manual(self, execution_id: UUID) -> bool:
        with self.database.session() as lookup:
            pending = lookup.get(CommandExecution, execution_id)
            if pending is None or pending.status != ExecutionStatus.PENDING:
                return False
            folder_id = pending.folder_id
        with self.folder_locks.folder(folder_id) as lease:
            with lease.session() as session:
                row = session.get(CommandExecution, execution_id)
                folder = session.get(Folder, folder_id)
                if row is None or folder is None or row.status != ExecutionStatus.PENDING:
                    return False
                if row.sent_at is not None:
                    # A sent manual intent is just as ambiguous after restart
                    # as a sent rule attempt. Never overwrite its send time or
                    # send it again under the same execution UUID.
                    self._complete_without_confirmation(
                        session,
                        row,
                        ExecutionStatus.UNKNOWN,
                        "worker_interrupted",
                        self.clock.now_utc(),
                    )
                    return True
                node = session.get(ManagedNode, folder.node_id)
                if node is None or not node.enabled or not folder.present:
                    self._complete_without_confirmation(
                        session,
                        row,
                        ExecutionStatus.UNKNOWN,
                        "folder_unavailable",
                        self.clock.now_utc(),
                    )
                    return True
                now = self.clock.now_utc()
                error_code = self._manual_intent_error(session, row, now)
                if error_code is None and node.connection_ref is None:
                    return self._offer_manual(session, lease, node, folder, row)
                if error_code is None and (
                    row.source_session_id is not None or not self._commands_allowed(node)
                ):
                    error_code = "commands_disabled"
                if error_code is not None:
                    self._complete_without_confirmation(
                        session, row, ExecutionStatus.CANCELLED, error_code, now
                    )
                    return True
                try:
                    adapter = self.adapters.for_node(node.id)
                    system = adapter.read_system()
                    observed = adapter.read_folder(folder.syncthing_folder_id)
                except AdapterError as error:
                    now = self.clock.now_utc()
                    expired = row.override_expires_at is not None and now >= row.override_expires_at
                    self._complete_without_confirmation(
                        session,
                        row,
                        ExecutionStatus.CANCELLED if expired else ExecutionStatus.UNKNOWN,
                        "override_expired" if expired else error.code.value,
                        now,
                    )
                    return True
                now = self.clock.now_utc()
                error_code = self._manual_intent_error(session, row, now)
                if error_code is not None:
                    self._complete_without_confirmation(
                        session, row, ExecutionStatus.CANCELLED, error_code, now
                    )
                    return True
                if observed.paused is row.desired_paused:
                    row.source_session_id = system.source_session_id
                    row.observed_paused = observed.paused
                    code = "already_resumed" if row.manual_mode is None else "already_satisfied"
                    self._complete_without_confirmation(
                        session, row, ExecutionStatus.CANCELLED, code, now
                    )
                    return True
                target = _Target(
                    row.id,
                    folder.id,
                    node.id,
                    folder.syncthing_folder_id,
                    row.desired_paused,
                    system.source_session_id,
                    adapter,
                    None,
                    None,
                    None,
                    row.override_expires_at,
                )
                sent, write_error = self._send_pending(session, row, target, lease)
        if sent:
            self._confirm(target, write_error)
        return True

    def _send_pending(
        self, session: Session, row: CommandExecution, target: _Target, lease: LockLease
    ) -> tuple[bool, AdapterError | None]:
        now = self.clock.now_utc()
        expiry = target.override_expires_at
        if expiry is not None and now >= expiry:
            self._complete_without_confirmation(
                session, row, ExecutionStatus.CANCELLED, "override_expired", now
            )
            return False, None
        row.sent_at = now
        row.source_session_id = target.source_session_id
        session.commit()
        try:
            return True, self._send(target, lease)
        except (_OverrideExpired, WriteAborted):
            row.sent_at = None
            self._complete_without_confirmation(
                session, row, ExecutionStatus.CANCELLED, "override_expired", self.clock.now_utc()
            )
            return False, None

    def _send(self, target: _Target, lease: LockLease) -> AdapterError | None:
        # sent_at is durable, but the same folder lease still serializes this
        # bounded write with rule updates. Both rights must be rechecked after
        # adapter resolution and reads, immediately before the external call.
        self.ensure_active()
        lease.ensure_held()
        expiry = target.override_expires_at
        if expiry is not None and self.clock.now_utc() >= expiry:
            raise _OverrideExpired
        try:
            if expiry is None:
                target.adapter.set_paused(target.external_folder_id, target.desired_paused)
            else:
                write = getattr(target.adapter, "set_paused_guarded", None)
                if write is None:
                    return AdapterError(
                        "write_not_allowed", operation="write", write_outcome="not_applied"
                    )
                write(
                    target.external_folder_id,
                    target.desired_paused,
                    can_write=lambda: self.clock.now_utc() < expiry,
                )
        except AdapterError as error:
            return error
        return None

    def _confirm(self, target: _Target, write_error: AdapterError | None) -> None:
        # Observation can take place outside the folder lease; _finish checks
        # the rule version again before accepting the evidence.
        observed_paused: bool | None = None
        restart_required: bool | None = None
        observed_session: str | None = None
        observed_at: datetime | None = None
        if write_error is None or write_error.write_outcome == "unknown":
            try:
                observed_paused = target.adapter.read_folder(target.external_folder_id).paused
                restart_required = target.adapter.restart_required()
                observed_session = target.adapter.read_system().source_session_id
                observed_at = self.clock.now_utc()
            except AdapterError as error:
                if write_error is None:
                    write_error = error
        outcome = classify_confirmation(
            desired_paused=target.desired_paused,
            observed_paused=observed_paused,
            restart_required=restart_required,
            expected_source_session=target.source_session_id,
            observed_source_session=observed_session,
            write_error=write_error,
        )
        self._finish(
            target,
            outcome,
            observed_paused=observed_paused,
            restart_required=restart_required,
            source_session_id=observed_session or target.source_session_id,
            observed_at=observed_at,
        )

    def _finish(
        self,
        target: _Target,
        outcome: Confirmation,
        *,
        observed_paused: bool | None,
        restart_required: bool | None,
        source_session_id: str | None,
        observed_at: datetime | None = None,
    ) -> None:
        self.ensure_active()
        # Serialize the final evidence with rule updates. A version change that
        # happened while the external call was in flight invalidates the old
        # confirmation and must be retried from a fresh rule calculation.
        with self.folder_locks.folder(target.folder_id) as lease:
            with lease.session() as session:
                row = session.get(CommandExecution, target.execution_id)
                if row is None or row.status != ExecutionStatus.PENDING:
                    return
                completed = self.clock.now_utc()
                now = observed_at or completed
                error = None
                if target.rule_id is not None:
                    rule = session.get(SyncRule, target.rule_id)
                    if rule is None or rule.version != target.rule_version or not rule.enabled:
                        error = "rule_changed_after_send"
                elif row.manual_mode is not None:
                    error = self._manual_intent_error(session, row, now)
                if target.override_expires_at is not None and now >= target.override_expires_at:
                    error = "override_expired"
                late_observation = error == "override_expired" and observed_at is not None
                if error is not None:
                    outcome = Confirmation(ExecutionStatus.UNKNOWN, error, False)
                row.status = outcome.status
                row.error_code = outcome.error_code
                row.observed_paused = observed_paused
                row.restart_required = restart_required
                row.source_session_id = source_session_id
                row.verified_at = now if outcome.verified or late_observation else None
                row.completed_at = completed
                session.commit()


class ReconciliationRuntime:
    """A4-injected blocking worker runtime; API processes never instantiate it."""

    def __init__(self, stop_event: threading.Event | None = None) -> None:
        self.stop_event = stop_event

    def run(self, context) -> None:
        stop = self.stop_event or threading.Event()
        while not stop.is_set():
            context.ensure_active()
            ReconciliationService(
                context.database,
                context.adapters,
                context.clock,
                context.folder_locks,
                context.ensure_active,
                settings=context.settings,
            ).run_once()
            stop.wait(context.settings.reconciliation_interval_seconds)


def run_once(context) -> int:
    context.ensure_active()
    return ReconciliationService(
        context.database,
        context.adapters,
        context.clock,
        context.folder_locks,
        context.ensure_active,
        settings=context.settings,
    ).run_once()
