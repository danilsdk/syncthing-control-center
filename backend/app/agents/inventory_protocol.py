"""Only relative, supported filenames, sizes and digests can cross this boundary."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, model_validator

from app.agents.files_protocol import FileScope, FileVersion, visible_name
from app.agents.protocol import FolderId
from app.contracts.types import DTO, UtcDateTime
from app.demo_files import MAX_FILES, QUOTA

Name = Annotated[str, Field(max_length=255), AfterValidator(visible_name)]


class InventoryRequest(DTO):
    folders: Annotated[tuple[FolderId, ...], Field(min_length=1, max_length=100)]


class InventoryPlan(FileScope):
    folder_uuid: UUID
    revision: int
    request_id: UUID


class InventoryReport(DTO):
    folder_uuid: UUID
    request_id: UUID
    status: Literal["initial", "complete", "settling", "unavailable", "limit"]
    files: Annotated[tuple[FileVersion, ...], Field(max_length=MAX_FILES)] = ()
    pending: Annotated[tuple[Name, ...], Field(max_length=MAX_FILES * 2)] = ()

    @model_validator(mode="after")
    def check_batch(self):
        names = [entry.filename for entry in self.files] + list(self.pending)
        if len(set(names)) != len(names) or len(names) > MAX_FILES * 2:
            raise ValueError("Invalid snapshot names")
        if sum(item.size for item in self.files) > QUOTA:
            raise ValueError("Inventory exceeds the folder limit")
        if self.status in {"limit", "unavailable"} and names:
            raise ValueError("A failed scan must not publish files")
        if self.status == "initial" and self.files:
            raise ValueError("An initial scan cannot prove stability")
        if self.status == "complete" and self.pending:
            raise ValueError("Incomplete scan")
        return self


class InventoryState(DTO):
    agent_id: UUID
    status: Literal["initial", "complete", "settling", "unavailable", "limit", "unknown"]
    observed_at: UtcDateTime | None
    pending: tuple[Name, ...]


class InventoryView(DTO):
    devices: tuple[InventoryState, ...]
    conflicts: tuple[Name, ...]
