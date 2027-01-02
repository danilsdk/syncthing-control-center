"""Relate a local publication to a new, current content check without minting evidence."""

from datetime import timedelta
from uuid import UUID

from app.agents import direct_files
from app.agents.protocol import STALE_SECONDS
from app.contracts.errors import AppError
from app.delivery import store
from app.models import DeliveryVersion, DirectFolder
from fastapi import HTTPException

from . import import_storage


def summarize(receipt, version=None):
    if not version:
        state = "unavailable" if receipt["ignore_rules"] else "pending"
        return dict(local="current", observation=state, independent=False)
    matches = {
        row.device_id
        for row in version.recipients
        if row.content_check and row.content_check.current and row.content_check.result == "match"
    }
    independent = {receipt["local_device"], receipt["peer_device"]} <= matches
    return dict(
        local="current", observation="observed", version=str(version.id), independent=independent
    )


def progress(state, root, receipt, started):
    """The original receipt describes an event. Only fresh readback can describe today's copy."""
    try:
        root.check()
        stamp, data = import_storage.read(root.path / receipt["filename"])
        root.check()
        if stamp[1] != receipt["sha256"] or len(data) != receipt["size"]:
            return dict(local="changed", observation="unavailable", independent=False)
    except (OSError, AppError, ValueError, HTTPException):
        return dict(local="unknown", observation="unavailable", independent=False)
    copy = UUID(receipt["copy"])
    with state.db.session() as db:
        mode = db.get(DirectFolder, copy)
        if not mode or not mode.device_only:
            return dict(local="current", observation="unavailable", independent=False)
        history = store.history_where(
            db,
            copy,
            (
                DeliveryVersion.device_only.is_(True),
                DeliveryVersion.ended_at.is_(None),
                DeliveryVersion.filename == receipt["filename"],
                DeliveryVersion.size == receipt["size"],
                DeliveryVersion.sha256 == receipt["sha256"],
                DeliveryVersion.discovered_at >= started,
            ),
            1,
            0,
            state.api.state.clock.now_utc(),
            timedelta(seconds=STALE_SECONDS),
            direct_files.members(mode),
        )
        return summarize(receipt, history.items[0] if history.items else None)
