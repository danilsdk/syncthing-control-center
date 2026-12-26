"""One local choice per invitation. No network message can name a directory."""

import hashlib
from dataclasses import replace
from time import monotonic
from typing import Annotated
from uuid import UUID

from app.agents.protocol import FolderId
from app.contracts.dto import DeviceId, FolderMode
from app.contracts.types import DTO, DisplayName
from app.provisioning.preview import Selection, Side
from app.syncthing_adapter.inventory import Peer
from app.syncthing_adapter.provisioning import ConfigurationChanged, LocalEndpoint
from app.syncthing_adapter.transport import WriteAborted
from pydantic import Field, TypeAdapter

LIFETIME = 300
SIDE = TypeAdapter(Side)
MEMBERS = TypeAdapter(tuple[DeviceId, ...])
NORMAL = Peer(False, False, False, False)


class Offer(DTO):
    operation: UUID
    agent_id: UUID
    source: Selection
    target: Selection
    origin: DisplayName
    label: DisplayName
    folder_id: FolderId
    mode: FolderMode
    members: Annotated[tuple[DeviceId, ...], Field(max_length=100)]


def fingerprint(side: Side) -> str:
    return hashlib.sha256(SIDE.dump_json(side)).hexdigest()


def target_view(offer: Offer, value: dict) -> Side:
    """Reject extra participants, unsafe modes and invented actions at the trust boundary."""
    side = SIDE.validate_python(value)
    members = MEMBERS.validate_python(side.members)
    expected = []
    if not side.peer:
        expected.append("add_device")
    if not side.existing:
        expected.append("create_folder")
    expected_members = tuple(sorted((offer.target.device_id, offer.source.device_id)))
    if (
        side.selection != offer.target
        or side.counterpart != offer.source
        or side.folder_id != offer.folder_id
        or side.conflicts
        or side.mode != "sendreceive"
        or side.peer not in (None, NORMAL)
        or tuple(expected) != side.steps
        or members != (expected_members if side.existing else ())
        or (side.existing and not side.peer)
        or side.directory.contents
        not in (("configured",) if side.existing else ("empty", "nonempty"))
        or side.warnings
        != (("nonempty_directory",) if side.directory.contents == "nonempty" else ())
        or any(
            len(token) != 64 or set(token) - set("0123456789abcdef")
            for token in (side.session, side.directory.location, side.directory.identity)
        )
    ):
        raise ConfigurationChanged()
    return side


class LocalConsent:
    """The device owns the path and derives every permitted step independently."""

    def __init__(self, offer: Offer, lifetime: int, *, ticks=monotonic):
        self.offer = offer
        self.ticks = ticks
        self.deadline = ticks() + min(lifetime, LIFETIME)
        self.endpoint: LocalEndpoint | None = None
        self.chosen: Side | None = None
        self.approved = False
        self.cancelled = False

    def live(self):
        return not self.cancelled and self.ticks() < self.deadline

    def choose(self, endpoint: LocalEndpoint):
        if not self.live() or self.endpoint or endpoint.selection != self.offer.target:
            raise WriteAborted()
        view = endpoint.observe(self.offer.source, self.offer.folder_id)
        target_view(self.offer, SIDE.dump_python(view, mode="json"))
        if not self.live():
            raise WriteAborted()
        self.endpoint, self.chosen = endpoint, view

    def approve(self, choice: UUID):
        if (
            not self.live()
            or choice != self.offer.target.directory_id
            or not self.endpoint
            or self.approved
        ):
            raise WriteAborted()
        if self.endpoint.observe(self.offer.source, self.offer.folder_id) != self.chosen:
            raise ConfigurationChanged()
        self.approved = True

    def current(self) -> Side:
        if not self.live() or not self.approved or not self.endpoint or not self.chosen:
            raise WriteAborted()
        now = self.endpoint.observe(self.offer.source, self.offer.folder_id)
        initial = self.chosen
        # The only legal intermediate state is registration of the selected peer.
        registered = replace(initial, peer=NORMAL, steps=("create_folder",))
        if now == initial or (not initial.existing and now == registered):
            return now
        final = replace(
            initial,
            peer=NORMAL,
            directory=replace(initial.directory, contents="configured"),
            members=tuple(sorted((initial.selection.device_id, initial.counterpart.device_id))),
            warnings=(),
            steps=(),
            existing=True,
        )
        if now != final:
            raise ConfigurationChanged()
        return now
