"""Private, read-only view of Syncthing configuration on the local device."""

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Self

from pydantic import TypeAdapter, ValidationError

from app.contracts.dto import DeviceId, FolderMode
from app.contracts.interfaces import AdapterError, FolderConfig

_DEVICE = TypeAdapter(DeviceId)


@dataclass(frozen=True)
class LocalFolder:
    folder_id: str
    path: str = field(repr=False)
    members: tuple[str, ...]
    mode: FolderMode
    paused: bool
    basic: bool
    protected: bool

    @classmethod
    def read(cls, config: FolderConfig, raw: dict) -> Self:
        members = config.device_ids
        path = raw.get("path")
        if (
            not isinstance(path, str)
            or not path.strip()
            or "\0" in path
            or config.mode is None
            or not members
            or len(members) != len(raw["devices"])
        ):
            raise AdapterError("invalid_response")
        return cls(
            config.syncthing_folder_id,
            path,
            members,
            config.mode,
            config.paused,
            raw.get("filesystemType") == "basic",
            any(member.get("encryptionPassword") != "" for member in raw["devices"]),
        )


@dataclass(frozen=True)
class Peer:
    paused: bool
    untrusted: bool
    introducer: bool
    automatic: bool


def read_devices(values: object) -> MappingProxyType[str, Peer]:
    if not isinstance(values, list):
        raise AdapterError("invalid_response")
    devices = {}
    try:
        for record in values:
            device = _DEVICE.validate_python(record["deviceID"], strict=True)
            flags = [record[k] for k in ("paused", "untrusted", "introducer", "autoAcceptFolders")]
            if device in devices or any(type(flag) is not bool for flag in flags):
                raise AdapterError("invalid_response")
            devices[device] = Peer(*flags)
    except (KeyError, TypeError, ValidationError):
        raise AdapterError("invalid_response") from None
    return MappingProxyType(devices)


@dataclass(frozen=True)
class LocalInventory:
    device_id: str
    session: str
    folders: tuple[LocalFolder, ...]
    devices: MappingProxyType[str, Peer]
