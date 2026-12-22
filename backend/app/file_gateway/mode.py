"""Common storage policy shared with the mounted gateway."""

from app.contracts.errors import AppError
from app.contracts.locks import folder_lock_key
from app.models import DirectFolder
from sqlalchemy import text


def lock_mode(db, folder_id):
    # Same key as A15, including its commit before publishing to disk.
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": folder_lock_key(folder_id)})


def device_only(db, folder_id):
    mode = db.get(DirectFolder, folder_id)
    return mode is not None and mode.device_only


def require_server_copy(db, folder_id):
    if device_only(db, folder_id):
        raise AppError(
            409, "device_only", "Use the direct browser connection to an approved device"
        )
