"""Read the A15 publication ledger without loading upload bodies."""

from app.file_gateway.service import _binding
from app.models import DeliveryVersion, FileUpload
from sqlalchemy import exists, select


def published_uploads(db, folder_id, target, limit):
    recorded = exists().where(
        DeliveryVersion.folder_id == FileUpload.folder_id,
        DeliveryVersion.upload_id == FileUpload.id,
    )
    return db.execute(
        select(
            FileUpload.id,
            FileUpload.filename,
            FileUpload.size,
            FileUpload.sha256,
            FileUpload.published_at,
        )
        .where(
            FileUpload.folder_id == folder_id,
            FileUpload.binding == _binding(target),
            FileUpload.published_at.is_not(None),
            ~recorded,
        )
        .order_by(FileUpload.published_at, FileUpload.id)
        .limit(limit)
    ).all()
