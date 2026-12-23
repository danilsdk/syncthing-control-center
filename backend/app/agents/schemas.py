"""Administrator enrollment, status and command views."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.agents.protocol import (
    AgentCommand,
    AgentFolderPolicy,
    AgentObservation,
    AgentPolicy,
    Failure,
    Fingerprint,
)
from app.contracts.dto import DeviceId, Page
from app.contracts.types import DTO, DisplayName, UtcDateTime


class AgentInvitationRequest(AgentPolicy):
    folders: Annotated[tuple[AgentFolderPolicy, ...], Field(min_length=1, max_length=100)]
    display_name: DisplayName
    device_id: DeviceId
    ttl_seconds: Annotated[int, Field(strict=True, ge=60, le=3600)] = 600


class AgentInvitation(DTO):
    agent_id: UUID
    invitation: Annotated[str, Field(min_length=43, max_length=43)]
    expires_at: UtcDateTime


class AgentApproval(DTO):
    fingerprint: Fingerprint
    node_id: UUID | None = None


class AgentStatus(AgentPolicy):
    agent_id: UUID
    node_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    requires_node_selection: bool = Field(default=False, exclude_if=lambda value: not value)
    display_name: DisplayName
    device_id: DeviceId
    status: Literal["invited", "pending", "expired", "offline", "online", "revoked"]
    fingerprint: Fingerprint | None
    expires_at: UtcDateTime
    last_contact_at: UtcDateTime | None
    last_observed_at: UtcDateTime | None
    observation_fresh: bool
    observation: AgentObservation | None
    error: Failure | None
    version: str | None


class AgentCommandStatus(AgentCommand):
    status: Literal[
        "pending", "started", "applied", "unchanged", "rejected", "unknown", "expired", "revoked"
    ]
    created_at: UtcDateTime
    started_at: UtcDateTime | None
    finished_at: UtcDateTime | None
    observed_paused: bool | None


class AgentStatusPage(Page[AgentStatus]):
    pass
