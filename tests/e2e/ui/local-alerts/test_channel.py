"""Real outbox, simulated OS outcomes. Requires the disposable B16 cluster."""

from datetime import timedelta
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from app.analytics.alerts.local import DesktopChannel
from app.models import AppUser, NotificationDelivery
from app.notifications.queue import enqueue
from sqlalchemy import select

from tests.integration.analytics.test_alerts import bench as alert_bench  # noqa: F401

pytestmark = pytest.mark.postgres


def test_desktop_consent_crash_and_revocation(alert_bench, tmp_path):  # noqa: F811
    b = alert_bench
    calls = []

    def send(kind):
        calls.append(kind)
        if len(calls) == 1:
            raise OSError("permission denied")
        return True

    state = b.app.state
    path = tmp_path / "choices.json"
    path.write_text("invalid", encoding="utf-8")
    channel = DesktopChannel(path, Path.write_bytes, send)
    state.desktop_alerts = channel
    stop = Event()
    url = f"/api/delivery-alerts/{b.folder}/desktop"
    with b.database.session() as db:
        owner = db.scalar(select(AppUser.id).where(AppUser.role == "administrator"))

    def choose(enabled):
        return b.admin.put(url, headers=b.admin_headers, json={"enabled": enabled}).status_code

    def add(attempts=0):
        with b.database.session() as db:
            row = enqueue(
                db,
                user_id=owner,
                folder_id=b.folder,
                kind="test",
                event_id=uuid4(),
                now=b.clock.now,
                operators_enabled=True,
            )
            row.attempts = attempts
            key = row.id
            db.commit()
            return key

    def outcome(key):
        with b.database.session() as db:
            row = db.get(NotificationDelivery, key)
            return row.state, row.attempts

    assert not channel.enabled(owner, b.folder)
    assert choose(True) == 409
    assert (
        b.admin.put(
            f"/api/notifications/{b.folder}/settings",
            headers=b.admin_headers,
            json={"enabled": True, "delay_seconds": 60},
        ).status_code
        == 200
    )
    old = add()
    b.clock.now += timedelta(seconds=1)
    assert choose(True) == 200
    assert not channel.enabled(owner, b.other)
    assert b.operator.get(url).status_code == 403
    failed = add()
    channel.dispatch(state, stop)
    assert outcome(old) == ("pending", 0)
    assert outcome(failed) == ("failed", 1)
    interrupted = add(attempts=1)
    accepted = add()
    restarted = DesktopChannel(path, Path.write_bytes, send)
    state.desktop_alerts = restarted
    assert restarted.enabled(owner, b.folder)
    restarted.dispatch(state, stop)
    restarted.dispatch(state, stop)
    assert outcome(interrupted) == ("failed", 1)
    assert outcome(accepted) == ("sent", 1)
    assert choose(False) == 200
    waiting = add()
    restarted.dispatch(state, stop)
    b.clock.now += timedelta(seconds=5)
    assert choose(True) == 200
    revoked = add()
    with b.database.session() as db:
        db.get(AppUser, owner).is_active = False
        db.commit()
    restarted.dispatch(state, stop)
    assert outcome(waiting) == ("pending", 0)
    assert outcome(revoked) == ("cancelled", 0)
    assert calls == ["test", "test"]
