"""Folder capabilities are evaluated against current rows, never cookie claims."""

import os
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AppUser, FolderGrant

Capability = Literal["view_status", "read_files", "upload_files", "manage_folder"]


def folder_operators_enabled() -> bool:
    return os.getenv("SCC_FOLDER_OPERATORS_ENABLED") == "1"


def account_for_access(db: Session, user_id: UUID) -> AppUser | None:
    return db.scalar(select(AppUser).where(AppUser.id == user_id).with_for_update(read=True))


def folder_grant(db: Session, user_id: UUID, folder_id: UUID) -> FolderGrant | None:
    return db.scalar(
        select(FolderGrant)
        .where(FolderGrant.user_id == user_id, FolderGrant.folder_id == folder_id)
        .with_for_update(read=True)
    )


def has_access(
    db: Session,
    user: AppUser | None,
    folder_id: UUID,
    capabilities: tuple[Capability, ...],
    *,
    operators_enabled: bool,
) -> bool:
    if user is None or not user.is_active:
        return False
    if user.role == "administrator":
        return True
    if not operators_enabled:
        return False
    grant = folder_grant(db, user.id, folder_id)
    return grant is not None and all(getattr(grant, capability) for capability in capabilities)
