"""Metadata-only protocol for direct file transfers and recipient checks."""

import re
from pathlib import PureWindowsPath
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AfterValidator, Field, StrictBool, model_validator

from app.agents.protocol import FolderId
from app.contracts.dto import DeliveryDigest, DeviceId
from app.contracts.types import DTO, UtcDateTime
from app.demo_files import FORMATS, MAX_FILE, STORED


def origin(value: str) -> str:
    url = urlsplit(value)
    host = url.hostname
    if (
        host is None
        or url.username is not None
        or url.password is not None
        or url.path
        or url.query
        or url.fragment
        or not value.isascii()
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        or url.scheme not in {"https", "http"}
        or (url.scheme == "http" and host not in {"127.0.0.1", "::1"})
    ):
        raise ValueError("Expected an HTTPS origin or an isolated loopback test origin")
    hostname = f"[{host}]" if ":" in host else host
    default_port = 443 if url.scheme == "https" else 80
    authority = hostname if url.port in (None, default_port) else f"{hostname}:{url.port}"
    if value != f"{url.scheme}://{authority}":
        raise ValueError("Use the canonical browser origin")
    return value


Origin = Annotated[str, Field(max_length=255), AfterValidator(origin)]
Mode = Literal["server_copy", "device_only"]
TransferMethod = Literal["GET", "PUT"]
CheckResult = Literal["match", "mismatch", "unavailable"]


def managed_name(name: str) -> str:
    match = STORED.fullmatch(name)
    if match is None or match[3] not in FORMATS:
        raise ValueError("Invalid managed filename")
    return name


def visible_name(name: str) -> str:
    if (
        len(name.encode("utf-8")) > 255
        or name.startswith(".")
        or name.endswith((" ", "."))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or PureWindowsPath(name).is_reserved()
        or name.rpartition(".")[2].lower() not in FORMATS
    ):
        raise ValueError("Invalid local filename")
    return name


class FileVersion(DTO):
    filename: Annotated[str, AfterValidator(visible_name)]
    size: Annotated[int, Field(strict=True, gt=0, le=MAX_FILE)]
    sha256: DeliveryDigest


class FileScope(DTO):
    folder_id: FolderId
    device_id: DeviceId
    # None permits existing peers on a server-copy folder. Direct folders require
    # every configured peer to be explicitly selected for this copy group.
    peer_ids: tuple[DeviceId, ...] | None


class TransferUse(DTO):
    ticket: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]
    method: TransferMethod
    origin: Origin


class TransferPlan(FileVersion, FileScope):
    filename: Annotated[str, AfterValidator(managed_name)]
    version_id: UUID


class VerificationPlan(FileVersion, FileScope):
    version_id: UUID
    check_id: UUID


class VerificationReceipt(DTO):
    version_id: UUID
    check_id: UUID
    result: CheckResult


class DirectMember(DTO):
    agent_id: UUID
    browser_origin: Origin | None = None


class StorageChange(DTO):
    mode: Mode
    expected_revision: Annotated[int, Field(strict=True, ge=0)]
    confirm: StrictBool
    source_agent_id: UUID | None = None
    members: Annotated[tuple[DirectMember, ...], Field(max_length=20)] = ()

    @model_validator(mode="after")
    def check_members(self):
        members = {member.agent_id: member for member in self.members}
        if len(members) != len(self.members):
            raise ValueError("Registrations must be unique")
        if self.mode == "server_copy":
            if members or self.source_agent_id is not None:
                raise ValueError("Server-copy mode has no direct members")
        elif (
            self.source_agent_id not in members
            or members[self.source_agent_id].browser_origin is None
        ):
            raise ValueError("Select an upload source with an approved browser origin")
        origins = [member.browser_origin for member in self.members if member.browser_origin]
        if len(set(origins)) != len(origins):
            raise ValueError("Browser origins must identify individual devices")
        return self


class StorageView(DTO):
    mode: Mode
    revision: int
    server_copy_configured: StrictBool
    # A configured VPS folder must first be detached from Syncthing. Its
    # existing data is left on disk and must be handled by the administrator.
    must_detach_server_copy: StrictBool
    existing_files_preserved: Literal[True] = True
    source_agent_id: UUID | None
    members: tuple[DirectMember, ...]


class UploadRequest(DTO):
    name: Annotated[str, Field(min_length=1, max_length=255)]
    size: Annotated[int, Field(strict=True, gt=0, le=MAX_FILE)]
    sha256: DeliveryDigest


class TransferTicket(DTO):
    version_id: UUID
    device_id: DeviceId
    browser_origin: Origin
    method: TransferMethod
    ticket: str
    expires_at: UtcDateTime
