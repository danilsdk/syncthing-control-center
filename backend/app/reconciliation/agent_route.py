"""One durable A18 offer per execution, serialized with device heartbeats."""

from datetime import timedelta

from app.agents.protocol import STALE_SECONDS
from app.agents.service import AgentService
from app.contracts.dto import RuleSnapshot
from app.contracts.errors import AppError
from app.contracts.types import ExecutionStatus as Status
from app.models import (
    CommandExecution,
    DeviceAgent,
    DeviceAgentCommand,
    Folder,
    ManagedNode,
    SyncRule,
)
from app.registry.agents import capabilities, expired
from app.scheduling.engine import calculate_desired_paused
from sqlalchemy import select


def endpoint(db, node, folder, clock):
    """The device lock precedes node access, as in AgentService. Never fall back to HTTP."""
    if node.connection_ref is not None:
        return None
    agent = db.scalar(
        select(DeviceAgent)
        .where(
            DeviceAgent.node_id == node.id,
            DeviceAgent.device_id == node.syncthing_device_id,
            DeviceAgent.confirmed_at.is_not(None),
            DeviceAgent.revoked_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if agent is None:
        return None
    db.refresh(node, with_for_update=True)
    db.refresh(folder)
    access = capabilities(db, node).get(folder.syncthing_folder_id)
    if (
        not access
        or access.agent_id != agent.id
        or not access.can_pause
        or expired(node, clock.now_utc())
        or not agent.observation.get("source_session_id")
        or not folder.present
        or folder.config_observed_at != agent.last_observed_at
        or folder.actual_paused is None
    ):
        return None
    return agent


def deadline(row, now, override_until):
    # The lease must not straddle a change of target, even while the center sleeps.
    end = now + timedelta(seconds=30)
    if override_until is not None:
        return min(end, override_until)
    if row.source == "rule":
        edge = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        rule = RuleSnapshot.model_validate(row.rule_snapshot)
        if calculate_desired_paused(rule, now) != row.desired_paused:
            return now
        if edge < end and calculate_desired_paused(rule, edge) != row.desired_paused:
            end = edge
    return end


def ready_for_offer(db, agent, folder, clock):
    """Do not decide from the heartbeat that preceded a different write."""
    if AgentService(db, clock)._active(agent.id, clock.now_utc()) is not None:
        return False
    last = db.scalar(
        select(DeviceAgentCommand.finished_at)
        .where(
            DeviceAgentCommand.agent_id == agent.id,
            DeviceAgentCommand.folder_id == folder.syncthing_folder_id,
            DeviceAgentCommand.started_at.is_not(None),
            DeviceAgentCommand.finished_at.is_not(None),
        )
        .order_by(DeviceAgentCommand.finished_at.desc())
        .limit(1)
    )
    return last is None or agent.last_observed_at > last


def dispatch(db, agent, folder, row, clock, lease, ensure_active, override_until=None):
    """Caller holds both folder and device locks. No offer can escape without its audit row."""
    ensure_active()
    lease.ensure_held()
    now = clock.now_utc()
    end = deadline(row, now, override_until)
    if (
        end - now < timedelta(seconds=1)
        or now < row.created_at
        or not 0 <= (now - agent.last_observed_at).total_seconds() < STALE_SECONDS
    ):
        return False
    row.source_session_id = agent.observation["source_session_id"]
    row.sent_at = now
    db.add(row)
    db.add(
        DeviceAgentCommand(
            agent_id=agent.id,
            command_id=row.id,
            paused=row.desired_paused,
            folder_id=folder.syncthing_folder_id,
            status="pending",
            created_at=now,
            expires_at=end,
        )
    )
    db.commit()
    return True


def bound_agent(db, row):
    return db.scalar(
        select(DeviceAgentCommand.agent_id)
        .join(DeviceAgent, DeviceAgent.id == DeviceAgentCommand.agent_id)
        .where(
            DeviceAgentCommand.command_id == row.id,
            DeviceAgentCommand.created_at == row.sent_at,
            DeviceAgent.node_id == row.node_id,
        )
    )


def before_rule_change(db, folder_id, clock):
    """Serialize a rule edit with the last point at which the device can claim the offer."""
    pending = db.scalar(
        select(CommandExecution).where(
            CommandExecution.folder_id == folder_id,
            CommandExecution.status == Status.PENDING,
            CommandExecution.sent_at.is_not(None),
        )
    )
    if not pending or not (agent_id := bound_agent(db, pending)):
        return
    db.get(DeviceAgent, agent_id, with_for_update=True)
    cmd = db.get(DeviceAgentCommand, (agent_id, pending.id))
    if cmd.status == "started" and clock.now_utc() < cmd.lease_until:
        raise AppError(409, "operation_in_progress", "The device is applying this command")
    if cmd.status == "pending":
        cmd.status = "revoked"
        cmd.finished_at = clock.now_utc()


def settle(service, execution_id, folder_id, agent_id):
    """Resume observation after a restart. Never re-send this execution."""
    with service.folder_locks.folder(folder_id) as lease, lease.session() as db:
        row = db.get(CommandExecution, execution_id)
        if not row or row.status != Status.PENDING:
            return False
        agent = db.get(DeviceAgent, agent_id, with_for_update=True)
        cmd = db.get(DeviceAgentCommand, (agent_id, row.id))
        now = service.clock.now_utc()
        if now < row.sent_at:
            return False
        AgentService(db, service.clock)._active(agent.id, now)
        folder = db.get(Folder, folder_id)
        node = db.get(ManagedNode, row.node_id)
        changed = None
        if row.source == "rule":
            rule = db.get(SyncRule, row.rule_id) if row.rule_id else None
            if not rule or not rule.enabled or rule.version != row.rule_version:
                changed = "rule_changed_after_send"
        else:
            changed = service._manual_intent_error(db, row, now)
        valid = endpoint(db, node, folder, service.clock)
        if not valid or valid.id != agent_id:
            changed = changed or "verification_unavailable"
        elif agent.observation.get("source_session_id") != row.source_session_id:
            changed = changed or "source_session_changed"
        if cmd.status == "pending" and changed:
            cmd.status, cmd.finished_at = "revoked", now
        if cmd.status in {"pending", "started"}:
            return False
        if cmd.status == "applied" and not changed:
            # The worker verified the write in the original epoch. Require another fresh
            # observation after the receipt so a stale pre-write snapshot cannot win.
            if not row.sent_at <= cmd.finished_at <= now or now - cmd.finished_at >= timedelta(
                seconds=STALE_SECONDS
            ):
                changed = "verification_unavailable"
            elif agent.last_observed_at <= cmd.finished_at:
                return False
            elif (
                folder.actual_paused != row.desired_paused
                or cmd.observed_paused != row.desired_paused
            ):
                changed = "verification_mismatch"
            else:
                row.status = Status.APPLIED
                row.restart_required = False
                row.verified_at = cmd.finished_at
                row.observed_paused = cmd.observed_paused
        if row.status == Status.PENDING:
            if cmd.started_at is None or cmd.status == "unchanged":
                row.sent_at = None
                row.status = Status.CANCELLED
                row.error_code = changed or (
                    "already_satisfied" if cmd.status == "unchanged" else "stale_intent"
                )
                if not changed and cmd.status == "unchanged":
                    row.observed_paused = cmd.observed_paused
            elif cmd.status == "rejected" and not changed:
                row.status, row.error_code = Status.FAILED, "command_rejected"
            else:
                row.status, row.error_code = Status.UNKNOWN, changed or "verification_unavailable"
        row.completed_at = now
        service.ensure_active()
        db.commit()
        return True
