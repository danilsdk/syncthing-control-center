"""Device enrollment and command delivery, serialized by the device row."""

from datetime import timedelta
from hmac import compare_digest
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents import protocol as wire
from app.agents import schemas as admin
from app.contracts.dto import RuleSnapshot
from app.contracts.errors import AppError
from app.contracts.interfaces import Clock
from app.models import AppUser, CommandExecution, DeviceAgent, DeviceAgentCommand, Folder, SyncRule
from app.registry import agents as registry
from app.scheduling.engine import calculate_desired_paused


def _unauthorized():
    return AppError(401, "invalid_agent_credential", "Agent credential is invalid")


def _conflict(message: str):
    return AppError(409, "agent_conflict", message)


def _missing():
    return AppError(404, "not_found", "Agent or command was not found")


class AgentService:
    def __init__(self, db: Session, clock: Clock):
        self.db = db
        self.clock = clock

    def _agent(self, agent_id: UUID) -> DeviceAgent:
        agent = self.db.get(DeviceAgent, agent_id, with_for_update=True)
        if agent is None:
            raise _missing()
        return agent

    def _authenticated(self, credential: str) -> DeviceAgent:
        if not wire.TOKEN_PATTERN.fullmatch(credential):
            raise _unauthorized()
        agent = self.db.scalar(
            select(DeviceAgent)
            .where(DeviceAgent.credential_digest == wire.token_digest(credential))
            .with_for_update()
        )
        if agent is None or agent.revoked_at is not None:
            raise _unauthorized()
        if agent.confirmed_at is None:
            if self.clock.now_utc() >= agent.expires_at:
                raise _unauthorized()
            raise AppError(403, "agent_pending", "Agent is awaiting confirmation")
        return agent

    def invite(self, payload: admin.AgentInvitationRequest) -> admin.AgentInvitation:
        invitation = token_urlsafe(32)
        now = self.clock.now_utc()
        agent = DeviceAgent(
            device_id=payload.device_id,
            display_name=payload.display_name,
            folders=[entry.model_dump(mode="json") for entry in payload.folders],
            invitation_digest=wire.token_digest(invitation),
            created_at=now,
            expires_at=now + timedelta(seconds=payload.ttl_seconds),
        )
        self.db.add(agent)
        try:
            self.db.commit()
        except IntegrityError as error:
            if getattr(error.orig.diag, "constraint_name", None) != "uq_device_agents_live_device":
                raise
            raise _conflict("Revoke the existing enrollment before inviting this device") from None
        return admin.AgentInvitation(
            agent_id=agent.id, invitation=invitation, expires_at=agent.expires_at
        )

    def register_lan_observer(
        self, session: wire.AgentSession, credential: str, display_name: str
    ) -> None:
        """Commit both local confirmations atomically. LAN enrollment never grants writes."""
        if not wire.TOKEN_PATTERN.fullmatch(credential):
            raise _unauthorized()
        now = self.clock.now_utc()
        agent = DeviceAgent(
            id=session.agent_id,
            device_id=session.device_id,
            display_name=display_name,
            folders=[
                wire.AgentFolderPolicy(folder_id=f.folder_id).model_dump(mode="json")
                for f in session.folders
            ],
            invitation_digest=wire.token_digest(token_urlsafe(32)),
            credential_digest=wire.token_digest(credential),
            created_at=now,
            confirmed_at=now,
            expires_at=now,
        )
        self.db.add(agent)
        try:
            registry.bind(self.db, agent)
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise _conflict("Device already registered") from None

    def claim(self, payload: wire.AgentClaim) -> None:
        agent = self.db.get(DeviceAgent, payload.invitation_id, with_for_update=True)
        if (
            agent is None
            or agent.revoked_at is not None
            or not compare_digest(
                agent.invitation_digest, wire.token_digest(payload.invitation.get_secret_value())
            )
        ):
            raise _unauthorized()
        if self.clock.now_utc() >= agent.expires_at:
            raise AppError(410, "invitation_expired", "Invitation has expired")
        self._check_identity(agent, payload.device_id)
        digest = wire.token_digest(payload.credential.get_secret_value())
        if digest == agent.invitation_digest:
            raise _conflict("Device credential must differ from the invitation")
        if agent.credential_digest is not None:
            if not compare_digest(agent.credential_digest, digest):
                raise _conflict("Invitation has already been claimed")
            return
        agent.credential_digest = digest
        try:
            self.db.commit()
        except IntegrityError as error:
            constraint = getattr(error.orig.diag, "constraint_name", None)
            if constraint != "uq_device_agents_credential_digest":
                raise
            raise _conflict("Device credential is already in use") from None

    def confirm(self, agent_id: UUID, payload: admin.AgentApproval) -> admin.AgentStatus:
        agent = self._agent(agent_id)
        now = self.clock.now_utc()
        if (
            agent.revoked_at is not None
            or agent.credential_digest is None
            or not compare_digest(agent.credential_digest[:16], payload.fingerprint)
        ):
            raise _conflict("Confirm the fingerprint displayed on the claiming device")
        if agent.confirmed_at is None:
            if now >= agent.expires_at:
                raise AppError(410, "invitation_expired", "Invitation has expired")
            agent.confirmed_at = now
        registry.bind(self.db, agent, payload.node_id)
        self.db.commit()
        return self._status(agent, now)

    def revoke(self, agent_id: UUID) -> admin.AgentStatus:
        agent = self._agent(agent_id)
        now = self.clock.now_utc()
        if agent.revoked_at is None:
            agent.revoked_at = now
            node = registry.managed_by_agent(self.db, agent)
            if node is not None:
                node.api_status = "unknown"
            command = self._active(agent_id, now)
            if command is not None:
                command.status = "revoked" if command.started_at is None else "unknown"
                command.finished_at = now
            self.db.commit()
        return self._status(agent, now)

    def status(self, agent_id: UUID) -> admin.AgentStatus:
        agent = self._agent(agent_id)
        return self._status(agent, self.clock.now_utc())

    def list_agents(self, limit: int, offset: int) -> admin.AgentStatusPage:
        now = self.clock.now_utc()
        rows = self.db.execute(
            select(DeviceAgent, func.count().over())
            .order_by(DeviceAgent.created_at.desc(), DeviceAgent.id)
            .limit(limit)
            .offset(offset)
        ).all()
        count = (
            rows[0][1] if rows else self.db.scalar(select(func.count()).select_from(DeviceAgent))
        )
        return admin.AgentStatusPage(
            items=tuple(self._status(agent, now) for agent, _ in rows),
            total=count,
            limit=limit,
            offset=offset,
        )

    @staticmethod
    def _status(agent, now) -> admin.AgentStatus:
        if agent.revoked_at is not None:
            status = "revoked"
        elif agent.confirmed_at is not None:
            status = "online" if AgentService._recent(agent.last_contact_at, now) else "offline"
        elif now >= agent.expires_at:
            status = "expired"
        else:
            status = "pending" if agent.credential_digest else "invited"
        selection = (
            agent.confirmed_at is not None and agent.revoked_at is None and agent.node_id is None
        )
        return admin.AgentStatus(
            agent_id=agent.id,
            node_id=agent.node_id,
            requires_node_selection=selection,
            display_name=agent.display_name,
            device_id=agent.device_id,
            folders=agent.folders,
            fingerprint=agent.credential_digest[:16] if status == "pending" or selection else None,
            status=status,
            expires_at=agent.expires_at,
            last_contact_at=agent.last_contact_at,
            last_observed_at=agent.last_observed_at,
            observation_fresh=AgentService._fresh(agent, now),
            observation=agent.observation,
            error=agent.error,
            version=agent.version,
        )

    @staticmethod
    def _recent(ts, now):
        return ts is not None and 0 <= (now - ts).total_seconds() < wire.STALE_SECONDS

    @staticmethod
    def _fresh(agent, now):
        return (
            agent.revoked_at is None
            and agent.node_id is not None
            and agent.error is None
            and AgentService._recent(agent.last_observed_at, now)
        )

    def session(self, credential: str) -> wire.AgentSession:
        agent = self._authenticated(credential)
        return wire.AgentSession(
            agent_id=agent.id, device_id=agent.device_id, folders=agent.folders
        )

    @staticmethod
    def _check_identity(agent, device_id: str) -> None:
        if agent.device_id != device_id:
            raise AppError(409, "identity_mismatch", "Syncthing device identity does not match")

    def _active(self, agent_id: UUID, now) -> DeviceAgentCommand | None:
        command = self.db.scalar(
            select(DeviceAgentCommand).where(
                DeviceAgentCommand.agent_id == agent_id,
                DeviceAgentCommand.status.in_(("pending", "started")),
            )
        )
        if command is None:
            return None
        if command.status == "pending" and now >= command.expires_at:
            command.status = "expired"
        elif command.status == "started" and now >= command.lease_until + timedelta(
            seconds=wire.RECEIPT_GRACE_SECONDS
        ):
            command.status = "unknown"
        else:
            return command
        command.finished_at = now
        self.db.flush()
        return None

    def _agent_route(self, agent, *, current=False) -> bool:
        node = registry.managed_by_agent(self.db, agent)
        if node is None or not node.enabled:
            return False
        return not current or (
            node.api_status == "ok" and node.last_seen_at == agent.last_observed_at
        )

    def _can_pause(self, agent, folder_id: str, now) -> bool:
        return (
            self._fresh(agent, now)
            and self._agent_route(agent, current=True)
            and any(
                row["folder_id"] == folder_id and row.get("allow_pause") for row in agent.folders
            )
            and any(
                row["folder_id"] == folder_id and row["can_pause"]
                for row in agent.observation["folders"]
            )
        )

    def heartbeat(self, credential: str, payload: wire.AgentHeartbeat) -> wire.AgentOffer:
        agent = self._authenticated(credential)
        self._check_identity(agent, payload.device_id)
        now = self.clock.now_utc()
        agent.last_contact_at = now
        agent.version = payload.version
        agent.error = payload.error
        if payload.observation is not None:
            allowed = {entry["folder_id"]: entry for entry in agent.folders}
            observations = payload.observation.model_dump(mode="json")
            for row in observations["folders"]:
                if (
                    row["folder_id"] not in allowed
                    or (row["can_pause"] and not allowed[row["folder_id"]]["allow_pause"])
                    or (
                        (row["can_verify_files"] or row["can_transfer_files"])
                        and not allowed[row["folder_id"]].get("allow_files")
                    )
                    or (row["can_transfer_files"] and not row["can_verify_files"])
                ):
                    raise _conflict("Observation exceeds registered folder permissions")
            agent.observation = observations
            agent.last_observed_at = now
        registry.observe(self.db, agent, payload.observation, now)
        command = self._active(agent.id, now)
        offer = (
            wire.AgentCommand(
                command_id=command.command_id,
                folder_id=command.folder_id,
                paused=command.paused,
                expires_at=command.expires_at,
            )
            if command is not None
            and command.status == "pending"
            and self._can_pause(agent, command.folder_id, now)
            else None
        )
        self.db.commit()
        return wire.AgentOffer(command=offer)

    def queue(self, agent_id: UUID, payload: wire.AgentPauseRequest) -> admin.AgentCommandStatus:
        agent = self._agent(agent_id)
        now = self.clock.now_utc()
        active = self._active(agent_id, now)
        previous = self.db.get(DeviceAgentCommand, (agent_id, payload.command_id))
        if previous is not None:
            if (
                previous.folder_id != payload.folder_id
                or previous.paused != payload.paused
                or previous.expires_at - previous.created_at
                != timedelta(seconds=payload.ttl_seconds)
            ):
                raise _conflict("Command ID already belongs to a different request")
            self.db.commit()
            return admin.AgentCommandStatus.model_validate(previous)
        if (
            agent.confirmed_at is None
            or agent.revoked_at is not None
            or not self._agent_route(agent)
            or not any(
                entry["folder_id"] == payload.folder_id and entry["allow_pause"]
                for entry in agent.folders
            )
        ):
            raise _conflict("This agent cannot receive pause commands for the requested folder")
        if active is not None:
            raise _conflict("The agent already has an outstanding command")
        command = DeviceAgentCommand(
            agent_id=agent_id,
            command_id=payload.command_id,
            folder_id=payload.folder_id,
            paused=payload.paused,
            status="pending",
            created_at=now,
            expires_at=now + timedelta(seconds=payload.ttl_seconds),
        )
        self.db.add(command)
        self.db.commit()
        return admin.AgentCommandStatus.model_validate(command)

    def command(self, agent_id: UUID, command_id: UUID) -> admin.AgentCommandStatus:
        self._agent(agent_id)
        self._active(agent_id, self.clock.now_utc())
        command = self.db.get(DeviceAgentCommand, (agent_id, command_id))
        if command is None:
            raise _missing()
        self.db.commit()
        return admin.AgentCommandStatus.model_validate(command)

    def _valid_execution(self, agent, command, now, receipt=None):
        """One-off A18 commands have no execution. A scheduled attempt must match exactly."""
        row = self.db.get(CommandExecution, command.command_id)
        if row is None:
            return True
        folder = self.db.get(Folder, row.folder_id)
        if not (
            row.status == "pending"
            and row.sent_at == command.created_at
            and row.sent_at <= now < command.expires_at
            and row.node_id == agent.node_id
            and folder is not None
            and folder.present
            and folder.syncthing_folder_id == command.folder_id
            and row.desired_paused == command.paused
            and row.source_session_id
            and agent.observation
            and row.source_session_id == agent.observation.get("source_session_id")
            and (receipt is None or receipt.source_session_id == row.source_session_id)
        ):
            return False
        if row.source == "rule":
            rule = self.db.get(SyncRule, row.rule_id) if row.rule_id else None
            if not rule or not rule.enabled or rule.version != row.rule_version:
                return False
            override = self.db.scalar(CommandExecution.active_override(folder.id, now))
            if override is not None and self._active_author(override):
                return override.desired_paused == command.paused
            try:
                snapshot = RuleSnapshot.model_validate(row.rule_snapshot)
                return calculate_desired_paused(snapshot, now) == command.paused
            except ValueError:
                return False
        if not self._active_author(row):
            return False
        if row.manual_rule_id:
            rule = self.db.get(SyncRule, row.manual_rule_id)
            if not rule or rule.version != row.manual_rule_version + 1:
                return False
        return row.override_expires_at is None or now < row.override_expires_at

    def _active_author(self, execution):
        account = self.db.get(AppUser, execution.requested_by)
        return bool(account and account.is_active)

    def start(self, credential: str, command_id: UUID, device_id: str) -> wire.AgentLease:
        agent = self._authenticated(credential)
        self._check_identity(agent, device_id)
        now = self.clock.now_utc()
        command = self._active(agent.id, now)
        if (
            command is None
            or command.command_id != command_id
            or command.status != "pending"
            or not self._can_pause(agent, command.folder_id, now)
            or not self._valid_execution(agent, command, now)
        ):
            self.db.commit()
            raise _conflict("Command is no longer available for execution")
        seconds = min(wire.LEASE_SECONDS, int((command.expires_at - now).total_seconds()))
        if seconds < 1:
            raise _conflict("Command is too close to expiry")
        command.status = "started"
        command.started_at = now
        command.lease_until = now + timedelta(seconds=seconds)
        self.db.commit()
        return wire.AgentLease(valid_seconds=seconds)

    def receipt(self, credential: str, command_id: UUID, payload: wire.AgentReceipt) -> None:
        agent = self._authenticated(credential)
        self._check_identity(agent, payload.device_id)
        now = self.clock.now_utc()
        self._active(agent.id, now)
        command = self.db.get(DeviceAgentCommand, (agent.id, command_id))
        if command is None:
            raise _missing()
        if command.status != "started":
            self.db.commit()
            if (
                command.status == payload.status
                and command.observed_paused == payload.observed_paused
            ):
                return
            raise _conflict("Command no longer accepts a receipt")
        if payload.observed_paused is not None and payload.observed_paused != command.paused:
            raise _conflict("Observed pause does not match the command")
        if payload.observed_paused is not None and not self._valid_execution(
            agent, command, now, payload
        ):
            # A verified local write may still refer to a superseded intent or another epoch.
            command.status = "unknown"
        else:
            command.status = payload.status
            command.observed_paused = payload.observed_paused
        command.finished_at = now
        self.db.commit()
