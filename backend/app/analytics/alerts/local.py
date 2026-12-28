"""Private, opt-in notifications in the single installed centre process."""

import json
import subprocess
from datetime import datetime, timedelta
from threading import Lock
from uuid import UUID

from sqlalchemy import select

from app.models import NotificationDelivery
from app.notifications.queue import lock_preference
from app.registry.permissions import account_for_access

from .service import read_folder


class DesktopChannel:
    def __init__(self, path, write, send):
        self.path = path
        self.write = write
        self.send = send
        self.lock = Lock()
        self.choices = {}
        try:
            choices = {}
            for owner, folder, timestamp in json.loads(path.read_bytes()):
                since = datetime.fromisoformat(timestamp)
                if since.utcoffset() != timedelta(0):
                    return
                choices[UUID(owner), UUID(folder)] = since
            self.choices = choices
        except (OSError, ValueError, TypeError, AttributeError):
            # A missing or unreadable local preference never grants permission.
            pass

    def enabled(self, owner, folder):
        with self.lock:
            return (owner, folder) in self.choices

    def configure(self, owner, folder, enabled, now):
        with self.lock:
            choices = self.choices.copy()
            if enabled:
                choices.setdefault((owner, folder), now)
            else:
                choices.pop((owner, folder), None)
            if choices != self.choices:
                payload = [(str(o), str(f), t.isoformat()) for (o, f), t in choices.items()]
                self.write(self.path, json.dumps(payload).encode())
                self.choices = choices

    def dispatch(self, state, stop):
        with self.lock:
            subscriptions = self.choices.copy()
        for (owner, folder), since in subscriptions.items():
            if stop.is_set():
                return
            with state.database.session() as db:
                ids = db.scalars(
                    select(NotificationDelivery.id)
                    .where(
                        NotificationDelivery.user_id == owner,
                        NotificationDelivery.folder_id == folder,
                        NotificationDelivery.created_at >= since,
                        NotificationDelivery.state == "pending",
                        NotificationDelivery.next_attempt_at <= state.clock.now_utc(),
                    )
                    .order_by(NotificationDelivery.created_at, NotificationDelivery.id)
                    .limit(5)
                ).all()
            for identifier in ids:
                if stop.is_set():
                    return
                self._attempt(state, stop, owner, folder, since, identifier)

    def _attempt(self, state, stop, owner, folder, since, identifier):
        # Commit the attempt BEFORE crossing the OS boundary. After a crash the
        # outcome is uncertain. A later pass may close it, never send it again.
        for reserved in (False, True):
            with state.database.session() as db:
                user = account_for_access(db, owner)
                preference = lock_preference(db, owner, folder)
                row = db.scalar(
                    select(NotificationDelivery)
                    .where(
                        NotificationDelivery.id == identifier,
                        NotificationDelivery.user_id == owner,
                        NotificationDelivery.folder_id == folder,
                        NotificationDelivery.state == "pending",
                    )
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return
                if not (
                    user
                    and user.is_active
                    and user.role == "administrator"
                    and preference
                    and preference.enabled
                ):
                    row.state = "cancelled"
                elif row.attempts and not reserved:
                    row.state = "failed"
                elif not reserved:
                    row.attempts = 1
                    db.commit()
                    continue
                else:
                    self._deliver(state, db, row, since, stop)
                row.finished_at = state.clock.now_utc()
                db.commit()
                return

    def _deliver(self, state, db, row, since, stop):
        row.state = "cancelled"
        if row.kind == "delivery_delayed":
            report = read_folder(
                db,
                state.settings,
                row.folder_id,
                row.user_id,
                state.clock.now_utc(),
                include_devices=False,
            )
            if not any(
                item.id == row.event_id and item.state == "delayed" for item in report.items
            ):
                return
        # Same lock order as the settings endpoint: account, preference, local choice.
        with self.lock:
            if stop.is_set() or self.choices.get((row.user_id, row.folder_id)) != since:
                return
            row.state = "failed"
            try:
                if self.send(row.kind) is True:
                    row.state = "sent"
            except (OSError, subprocess.SubprocessError):
                pass
