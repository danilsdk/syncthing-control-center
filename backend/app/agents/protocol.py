"""Version 1 of the outbound agent protocol, shared with the device process."""

import re
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, SecretStr, StrictBool, model_validator

from app.contracts.dto import DeviceId, FolderMode
from app.contracts.types import (
    DTO,
    DisplayName,
    NonNegative,
    SessionId,
    SyncthingFolderId,
    UtcDateTime,
)

PREFIX = "/api/agent/v1"
POLL_SECONDS = 10
STALE_SECONDS = 45
LEASE_SECONDS = 20
RECEIPT_GRACE_SECONDS = 60
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
Failure = Literal[
    "timeout",
    "unreachable",
    "auth_error",
    "invalid_response",
    "identity_mismatch",
    "session_changed",
    "not_found",
    "write_not_allowed",
]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]


def _folder_id(value: str) -> str:
    if not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Invalid Syncthing folder ID")
    return value


def _token(value: SecretStr) -> SecretStr:
    if not TOKEN_PATTERN.fullmatch(value.get_secret_value()):
        raise ValueError("Invalid agent credential")
    return value


FolderId = Annotated[SyncthingFolderId, AfterValidator(_folder_id)]
Token = Annotated[SecretStr, Field(min_length=43, max_length=43), AfterValidator(_token)]


def token_digest(value: str) -> str:
    return sha256(value.encode("ascii")).hexdigest()


class AgentFolderPolicy(DTO):
    folder_id: FolderId
    allow_pause: StrictBool = False
    allow_files: StrictBool = False


class AgentPolicy(DTO):
    folders: Annotated[tuple[AgentFolderPolicy, ...], Field(max_length=100)]

    @model_validator(mode="after")
    def unique_folders(self):
        if len({item.folder_id for item in self.folders}) != len(self.folders):
            raise ValueError("Folder IDs must be unique")
        return self


class AgentClaim(DTO):
    invitation_id: UUID
    invitation: Token
    credential: Token
    device_id: DeviceId


class AgentSession(AgentPolicy):
    agent_id: UUID
    device_id: DeviceId


class AgentFolderObservation(DTO):
    folder_id: FolderId
    label: DisplayName | None = None
    mode: FolderMode | None = None
    device_ids: tuple[DeviceId, ...] | None = None
    paused: StrictBool
    can_pause: StrictBool
    can_verify_files: StrictBool = False
    can_transfer_files: StrictBool = False
    runtime_state: Annotated[str, Field(min_length=1, max_length=80)] | None
    need_bytes: Annotated[NonNegative, Field(le=2**63 - 1)] | None


class AgentObservation(DTO):
    source_session_id: SessionId | None = None
    folders: Annotated[tuple[AgentFolderObservation, ...], Field(max_length=100)]

    @model_validator(mode="after")
    def unique_folders(self):
        if len({item.folder_id for item in self.folders}) != len(self.folders):
            raise ValueError("Observed folder IDs must be unique")
        return self


class AgentHeartbeat(DTO):
    device_id: DeviceId
    version: Annotated[str, Field(pattern=r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")]
    observation: AgentObservation | None
    error: Failure | None

    @model_validator(mode="after")
    def check_observation(self):
        if (self.observation is None) == (self.error is None):
            raise ValueError("Heartbeat requires either a fresh observation or a failure")
        return self


class AgentPauseRequest(DTO):
    command_id: UUID
    folder_id: FolderId
    paused: StrictBool
    ttl_seconds: Annotated[int, Field(strict=True, ge=10, le=300)] = 60


class AgentCommand(DTO):
    command_id: UUID
    folder_id: FolderId
    paused: StrictBool
    expires_at: UtcDateTime


class AgentOffer(DTO):
    command: AgentCommand | None


class AgentIdentity(DTO):
    device_id: DeviceId


class AgentLease(DTO):
    valid_seconds: Annotated[int, Field(strict=True, ge=1, le=LEASE_SECONDS)]


class AgentReceipt(AgentIdentity):
    source_session_id: SessionId | None = None
    status: Literal["applied", "unchanged", "rejected", "unknown"]
    observed_paused: StrictBool | None

    @model_validator(mode="after")
    def check_observation(self):
        if (self.observed_paused is not None) != (self.status in {"applied", "unchanged"}):
            raise ValueError("Only a verified result carries the observed pause state")
        return self
