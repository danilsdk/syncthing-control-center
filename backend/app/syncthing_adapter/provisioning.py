"""Narrow, opt-in operations on a locally selected Syncthing profile."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from app.contracts.interfaces import AdapterError
from app.provisioning.preview import Selection, Side, inspect_local
from app.syncthing_adapter.client import HttpSyncthingAdapter
from app.syncthing_adapter.inventory import LocalFolder
from app.syncthing_adapter.transport import WriteAborted


class ConfigurationChanged(Exception):
    """Stop the operation and ask the owner to inspect the new state."""


class ProvisioningAdapter(HttpSyncthingAdapter):
    """Never use the ordinary observation or pause adapter as a provisioning grant."""

    def check_target(self, selection: Selection) -> None:
        if (
            self._connection.node_id != selection.node_id
            or self._expected_id != selection.device_id
        ):
            raise AdapterError("identity_mismatch")

    def writable(self, selection: Selection) -> bool:
        self.check_target(selection)
        return self._connection.allow_commands

    def _change(self, expected: Side, directory: Path) -> tuple[str, str, dict]:
        step = expected.steps[0]
        peer = expected.counterpart.device_id
        if step == "add_device":
            return (
                "POST",
                "/rest/config/devices",
                {
                    "deviceID": peer,
                    "addresses": ["dynamic"],
                    "introducer": False,
                    "autoAcceptFolders": False,
                    "untrusted": False,
                    "paused": False,
                },
            )
        if step == "create_folder":
            return (
                "POST",
                "/rest/config/folders",
                {
                    "id": expected.folder_id,
                    "label": directory.name[:80],
                    "path": str(directory),
                    "filesystemType": "basic",
                    "type": "sendreceive",
                    "paused": False,
                    "devices": [{"deviceID": expected.selection.device_id}, {"deviceID": peer}],
                },
            )

        # A PATCH replaces the entire devices array. Preserve association metadata
        # and send no other folder settings (including ignore and version policies).
        path = "/rest/config/folders/" + quote(expected.folder_id, safe="")
        raw = self._json(path)
        folder = LocalFolder.read(self._folder(raw), raw)
        if (
            step != "add_member"
            or folder.folder_id != expected.folder_id
            or Path(folder.path) != directory
            or folder.mode != expected.mode
            or folder.members != expected.members
            or folder.paused
            or not folder.basic
            or folder.protected
            or peer in folder.members
        ):
            raise ConfigurationChanged()
        return "PATCH", path, {"devices": [*raw["devices"], {"deviceID": peer}]}

    def send_step(self, expected: Side, directory: Path, permitted: Callable[[], bool]) -> None:
        """One guarded request. Only the coordinator can confirm it by reading both sides."""
        with self._operation():
            self.check_target(expected.selection)
            if not self._connection.allow_commands or not permitted():
                raise WriteAborted()
            if expected.conflicts or not expected.steps:
                raise ConfigurationChanged()

            def read_state():
                if self.restart_required():
                    raise ConfigurationChanged()
                return self.local_inventory()

            def check_state(inventory) -> None:
                observed = inspect_local(
                    inventory,
                    expected.selection,
                    expected.counterpart,
                    expected.folder_id,
                    directory,
                )
                if observed != expected:
                    raise ConfigurationChanged()

            check_state(read_state())
            method, path, body = self._change(expected, directory)
            if self._authorize_write:
                self._authorize_write()

            def guard() -> bool:
                if not permitted():
                    return False
                # The connection may outlive the review. Read the device and folder
                # configuration again, even for POSTs that add a device or folder.
                current = read_state()
                # PATCH replaces association metadata not included in the preview.
                if method == "PATCH" and self._change(expected, directory)[2] != body:
                    raise ConfigurationChanged()
                if not permitted():
                    return False
                # The selected directory can also change while permission is checked.
                check_state(current)
                return True

            response = self._transport.request(
                method,
                path,
                body=json.dumps(body, separators=(",", ":"), allow_nan=False).encode(),
                timeout=5,
                can_write=guard,
            )
            self._identity_header(response, write=True)


@dataclass(frozen=True)
class LocalEndpoint:
    """Local-only binding owned by the directory picker. Never accepted from HTTP."""

    selection: Selection
    directory: Path = field(repr=False)
    adapter: ProvisioningAdapter = field(repr=False)
    authorized: Callable[[Side], bool] = field(repr=False)

    def observe(self, counterpart: Selection, folder_id: str) -> Side:
        self.adapter.check_target(self.selection)
        if self.adapter.restart_required():
            raise ConfigurationChanged()
        return inspect_local(
            self.adapter.local_inventory(), self.selection, counterpart, folder_id, self.directory
        )

    def allows(self, approved: Side) -> bool:
        return (
            self.adapter.writable(self.selection)
            and self.selection == approved.selection
            and self.authorized(approved)
        )

    def send(self, expected: Side, permitted: Callable[[], bool]) -> None:
        if self.selection != expected.selection:
            raise ConfigurationChanged()
        self.adapter.send_step(expected, self.directory, permitted)
