"""The local profile is stored under the signed-in user's application data."""

import json
import os
import sys
from pathlib import Path
from typing import Annotated, Self
from urllib.parse import urlsplit
from uuid import UUID

from app.agents.protocol import FolderId, Token
from app.contracts.dto import DeviceId
from app.contracts.interfaces import NodeConnection
from app.contracts.types import DTO
from pydantic import Field, SecretStr, StrictBool, model_validator

LOOPBACK = {"127.0.0.1", "::1"}


def default_home() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "SCC Device Agent"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SCC Device Agent"
    return Path.home() / ".local" / "share" / "scc-device-agent"


class Profile(DTO):
    agent_id: UUID
    device_id: DeviceId
    credential: Token
    center: str
    loopback_http: StrictBool = False
    syncthing_url: str
    syncthing_key: SecretStr
    watch: Annotated[tuple[FolderId, ...], Field(min_length=1, max_length=100)]
    allow_pause: Annotated[tuple[FolderId, ...], Field(max_length=100)] = ()

    @model_validator(mode="after")
    def check_origins_and_folders(self) -> Self:
        center = NodeConnection(
            node_id=self.agent_id, base_url=self.center, api_key=self.credential
        )
        url = urlsplit(center.base_url.get_secret_value())
        if url.scheme != "https" and not (self.loopback_http and url.hostname in LOOPBACK):
            raise ValueError("The SCC center requires HTTPS")
        local = self.connection()
        if urlsplit(local.base_url.get_secret_value()).hostname not in LOOPBACK:
            raise ValueError("The Syncthing API must be on loopback")
        if not set(self.allow_pause) <= set(self.watch):
            raise ValueError("Pause permission requires a watched folder")
        if any(len(set(ids)) != len(ids) for ids in (self.watch, self.allow_pause)):
            raise ValueError("Folder IDs must be unique")
        return self

    def connection(self) -> NodeConnection:
        return NodeConnection(
            node_id=self.agent_id,
            base_url=self.syncthing_url,
            api_key=self.syncthing_key,
            allow_commands=bool(self.allow_pause),
        )


def save_profile(path: Path, profile: Profile) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = profile.model_dump(mode="json")
    data["credential"] = profile.credential.get_secret_value()
    data["syncthing_key"] = profile.syncthing_key.get_secret_value()
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8"
    ) as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())


def load_profile(path: Path) -> Profile:
    if sys.platform != "win32" and path.stat().st_mode & 0o077:
        raise ValueError("Profile permissions must restrict access to the owner")
    return Profile.model_validate_json(path.read_bytes())
