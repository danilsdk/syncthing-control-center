"""Explicit environment configuration; local files are not read implicitly."""

import re
from pathlib import Path, PurePosixPath
from typing import Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.contracts.types import DisplayName, SyncthingFolderId


def _http_root(value: str) -> str:
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and "*" not in value
            and not any(character.isspace() for character in value)
        )
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Expected an HTTP(S) origin without credentials, path or query")
    return value.rstrip("/")


class ConnectionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    display_name: DisplayName
    base_url: SecretStr = Field(repr=False, exclude=True)
    api_key: SecretStr = Field(repr=False, exclude=True)
    expected_device_id: str | None = Field(
        default=None, exclude=True, repr=False, pattern=r"^[A-Z2-7]{7}(?:-[A-Z2-7]{7}){7}$"
    )
    allow_commands: StrictBool = False

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: SecretStr) -> SecretStr:
        return SecretStr(_http_root(value.get_secret_value()))

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API key must not be empty")
        return value


class FileTarget(BaseModel):
    """Server-approved folder and the identity of its dedicated mounted directory."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True, strict=True)

    connection_ref: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    device_id: str = Field(pattern=r"^[A-Z2-7]{7}(?:-[A-Z2-7]{7}){7}$")
    syncthing_folder_id: SyncthingFolderId
    syncthing_path: str = Field(max_length=1024, repr=False)
    directory: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    directory_device: int = Field(ge=0)
    directory_inode: int = Field(gt=0)

    @field_validator("syncthing_path")
    @classmethod
    def validate_syncthing_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if (
            path.anchor != "/"
            or len(path.parts) < 2
            or ".." in path.parts
            or any(ord(char) < 32 for char in value)
        ):
            raise ValueError("File targets require an absolute Syncthing folder path")
        return str(path)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCC_",
        env_file=None,
        extra="forbid",
        hide_input_in_errors=True,
    )

    environment: Literal["development", "test", "production"] = "development"
    database_url: SecretStr | None = Field(default=None, repr=False, exclude=True)
    session_secret: SecretStr | None = Field(default=None, repr=False, exclude=True)
    allowed_origins: tuple[str, ...] = ("http://localhost:8000",)
    connections: dict[str, ConnectionSettings] = Field(default_factory=dict)
    file_targets: dict[UUID, FileTarget] = Field(default_factory=dict, max_length=16, repr=False)
    file_root: Path = Field(default=Path("/srv/scc-files"), repr=False)
    db_connect_timeout_seconds: int = Field(default=3, ge=1, le=30)
    db_statement_timeout_ms: int = Field(default=3000, ge=100, le=30000)
    db_pool_size: int = Field(default=5, ge=1, le=10)
    db_pool_timeout_seconds: int = Field(default=3, ge=1, le=30)
    reconciliation_interval_seconds: int = Field(default=15, ge=1, le=3600)
    observation_interval_seconds: int = Field(default=30, ge=1, le=3600)
    stale_after_seconds: int = Field(default=60, ge=1, le=86400)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        try:
            url = make_url(value.get_secret_value())
            if url.drivername != "postgresql+psycopg" or not url.database:
                raise ValueError
        except (ArgumentError, ValueError):
            raise ValueError("Use a postgresql+psycopg URL with a database name") from None
        return value

    @field_validator("allowed_origins")
    @classmethod
    def validate_origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("At least one explicit origin is required")
        return tuple(dict.fromkeys(_http_root(origin) for origin in value))

    @field_validator("connections")
    @classmethod
    def validate_connections(
        cls, value: dict[str, ConnectionSettings]
    ) -> dict[str, ConnectionSettings]:
        if any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", ref) for ref in value):
            raise ValueError("Connection names must be server aliases, not URLs")
        pinned_ids = [
            connection.expected_device_id
            for connection in value.values()
            if connection.expected_device_id is not None
        ]
        if len(pinned_ids) != len(set(pinned_ids)):
            raise ValueError("Pinned Device IDs must be unique")
        return value

    @field_validator("session_secret")
    @classmethod
    def validate_session_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("Session secret must contain at least 32 characters")
        return value

    @model_validator(mode="after")
    def validate_file_targets(self) -> Self:
        if not self.file_targets:
            return self
        if not self.file_root.is_absolute():
            raise ValueError("The file gateway requires an absolute mount root")
        targets = tuple(self.file_targets.values())
        if len({target.directory for target in targets}) != len(targets) or len(
            {(target.directory_device, target.directory_inode) for target in targets}
        ) != len(targets):
            raise ValueError("A file gateway directory may belong to one folder only")
        for target in targets:
            connection = self.connections.get(target.connection_ref)
            if connection is None or connection.expected_device_id != target.device_id:
                raise ValueError("File targets require an existing connection with a pinned device")
        return self

    @model_validator(mode="after")
    def validate_production_origins(self) -> Self:
        if self.environment == "production" and any(
            not origin.startswith("https://") for origin in self.allowed_origins
        ):
            raise ValueError("Production origins must use HTTPS")
        if self.stale_after_seconds < self.observation_interval_seconds:
            raise ValueError("Staleness threshold must not be shorter than observation interval")
        return self
