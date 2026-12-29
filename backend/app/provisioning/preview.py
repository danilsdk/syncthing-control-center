"""Read-only, two-sided folder planning. No consent or write authority is implied."""

import hashlib
import os
import stat
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

from app.contracts.dto import DeviceId, FolderMode
from app.contracts.types import DTO
from app.syncthing_adapter.inventory import LocalFolder, LocalInventory, Peer

Action = Literal["add_device", "create_folder", "add_member"]
Contents = Literal["missing", "empty", "nonempty", "configured", "unavailable"]


class Selection(DTO):
    """Server-resolved identity and an opaque handle issued by the local chooser."""

    node_id: UUID
    device_id: DeviceId
    directory_id: UUID


@dataclass(frozen=True)
class Directory:
    contents: Contents
    # The journal needs to detect replacement without storing paths or file IDs.
    location: str = field(default="", repr=False)
    identity: str = field(default="", repr=False)


@dataclass(frozen=True)
class Side:
    selection: Selection
    session: str
    folder_id: str
    counterpart: Selection
    peer: Peer | None
    directory: Directory
    existing: bool
    members: tuple[str, ...]
    mode: FolderMode
    conflicts: tuple[str, ...]
    warnings: tuple[str, ...]
    steps: tuple[Action, ...]


def _identify(path: Path) -> tuple[bool, tuple[int, int]] | None:
    if not path.is_absolute() or path == path.parent or ".." in path.parts:
        return None
    if os.name == "nt" and (
        path.drive.startswith("\\\\")
        or path.is_reserved()
        or any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:])
    ):
        return None
    try:
        # Refuse symlinks and Windows junctions, including intermediate components.
        for component in (*reversed(path.parents), path):
            try:
                info = component.lstat()
            except FileNotFoundError:
                if component != path:
                    return None
                parent = path.parent.stat()
                return False, (parent.st_dev, parent.st_ino)
            if not stat.S_ISDIR(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                return None
        return True, (info.st_dev, info.st_ino)
    except (OSError, ValueError):
        return None


def _stamp(selection: Selection, value: object) -> str:
    return hashlib.sha256(selection.directory_id.bytes + repr(value).encode()).hexdigest()


def _directory(path: Path, selection: Selection, configured: bool) -> Directory:
    """Inspect one approved local directory, without creating it or listing file names."""
    location = _identify(path)
    if location is None:
        return Directory("unavailable")
    exists, identity = location
    parent = _identify(path.parent)
    if parent is None and path.parent != path.parent.parent:
        return Directory("unavailable")
    name = _stamp(selection, (str(path), parent))
    if not exists:
        return Directory("missing", name)
    stamp = _stamp(selection, identity)
    if configured:
        return Directory("configured", name, stamp)
    try:
        with os.scandir(path) as entries:
            contents = "nonempty" if next(entries, None) is not None else "empty"
        if _identify(path) == location:
            return Directory(contents, name, stamp)
    except (OSError, ValueError):
        pass
    return Directory("unavailable")


def _parts(path: Path) -> tuple[str, ...]:
    # Conservatively treat case and canonical Unicode variants as collisions.
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)


def _paths(folders: tuple[LocalFolder, ...], folder_id: str, selected: Path) -> set[str]:
    conflicts = set()
    for folder in folders:
        path = Path(folder.path)
        if not folder.basic or not path.is_absolute() or ".." in path.parts:
            conflicts.add("unresolved_path")
            continue
        if folder.folder_id == folder_id:
            if path != selected:
                conflicts.add("folder_id_in_use")
        else:
            left, right = _parts(path), _parts(selected)
            common = min(len(left), len(right))
            if left[:common] == right[:common]:
                conflicts.add("path_in_use")
                continue
            # A different spelling can still refer to the same directory.
            candidate = _identify(path)
            if candidate is None:
                conflicts.add("unresolved_path")
            elif candidate[0] and candidate == _identify(selected):
                conflicts.add("path_in_use")
    return conflicts


def inspect_local(
    inventory: LocalInventory,
    selection: Selection,
    peer: Selection,
    folder_id: str,
    directory: Path,
) -> Side:
    """Run on the owning device, with a path resolved locally from directory_id."""
    if selection.device_id != inventory.device_id:
        raise ValueError("Selected device changed")
    if selection.node_id == peer.node_id or selection.device_id == peer.device_id:
        raise ValueError("Two distinct devices required")
    if (
        not folder_id
        or len(folder_id) > 255
        or folder_id in {".", ".."}
        or any(c in "/\\" or ord(c) < 32 for c in folder_id)
    ):
        raise ValueError("Invalid folder identity")

    folder = next((f for f in inventory.folders if f.folder_id == folder_id), None)
    other = inventory.devices.get(peer.device_id)
    location = _directory(directory, selection, folder is not None)
    conflicts = _paths(inventory.folders, folder_id, directory)
    warnings = []
    steps: list[Action] = []
    if location.contents == "unavailable" or (folder and location.contents == "missing"):
        conflicts.add("directory_unavailable")
    if other is None:
        steps.append("add_device")
    elif other.paused or other.untrusted or other.automatic or other.introducer:
        conflicts.add("peer_policy")
    if folder:
        if folder.paused:
            conflicts.add("paused")
        if folder.protected or folder.mode == "receiveencrypted":
            conflicts.add("encrypted")
        if selection.device_id not in folder.members or any(
            member not in inventory.devices for member in folder.members
        ):
            conflicts.add("unknown_membership")
        if set(folder.members) - {selection.device_id, peer.device_id}:
            warnings.append("other_members")
        if peer.device_id not in folder.members:
            steps.append("add_member")
    else:
        if location.contents == "nonempty":
            warnings.append("nonempty_directory")
        steps.append("create_folder")
    return Side(
        selection=selection,
        session=inventory.session,
        folder_id=folder_id,
        counterpart=peer,
        peer=other,
        directory=location,
        existing=folder is not None,
        members=folder.members if folder else (),
        mode=folder.mode if folder else "sendreceive",
        conflicts=tuple(sorted(conflicts)),
        warnings=tuple(warnings),
        steps=tuple(steps),
    )


@dataclass(frozen=True)
class Preview:
    source: Side
    target: Side
    conflicts: tuple[str, ...]

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts or self.source.conflicts or self.target.conflicts)

    def needs_review(self, fresh: "Preview") -> bool:
        """A matching preview never substitutes for explicit consent or fresh readback."""
        return self != fresh or self.blocked or fresh.blocked


def preview(source: Side, target: Side) -> Preview:
    if (
        source.folder_id != target.folder_id
        or source.selection.node_id == target.selection.node_id
        or source.selection.device_id == target.selection.device_id
        or source.counterpart != target.selection
        or target.counterpart != source.selection
    ):
        raise ValueError("Observations belong to different plans")
    conflicts = []
    if target.existing and not source.existing:
        conflicts.append("target_folder_in_use")
    if source.mode == "receiveonly" or target.mode == "sendonly":
        conflicts.append("direction")
    if (
        source.existing
        and target.existing
        and (
            target.selection.device_id not in source.members
            or source.selection.device_id not in target.members
        )
    ):
        # Equal folder IDs do not prove that two existing groups are related.
        conflicts.append("unconfirmed_group")
    return Preview(source, target, tuple(conflicts))
