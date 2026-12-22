"""Periodically reconcile the delivery ledger beside the mounted gateway."""

import logging
from datetime import timedelta

from app.contracts.errors import AppError
from app.contracts.interfaces import AdapterError
from app.contracts.locks import AdvisoryLocks, LockBusy, LockLost
from app.db import DatabaseNotReady
from app.delivery import store
from app.delivery.inventory import InventoryLimit, inventory
from app.file_gateway.mode import device_only
from app.file_gateway.storage import open_target
from app.models import DeliveryVersion
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)
FILES_PER_PASS = 25


class DeliveryTracker:
    def __init__(self, settings, database, clock, factory):
        self.settings = settings
        self.database = database
        self.clock = clock
        self.factory = factory
        self.snapshots = {}

    def run(self, stop):
        while not stop.is_set():
            for folder_id in self.settings.file_targets:
                if stop.is_set():
                    break
                try:
                    self.collect(folder_id, stop)
                except (DatabaseNotReady, SQLAlchemyError, LockLost, AppError, InventoryLimit):
                    # Transient storage and connection failures must not erase prior evidence.
                    logger.warning("Delivery observation deferred")
            stop.wait(self.settings.observation_interval_seconds)

    def collect(self, folder_id, stop):
        target = self.settings.file_targets[folder_id]
        with self.database.session() as db:
            if device_only(db, folder_id):
                return
            node_id = store.target_node(db, folder_id, target)
        if node_id is None:
            return
        try:
            adapter = self.factory.for_node(node_id)
            scope = adapter.delivery_scope(target.syncthing_folder_id, target.syncthing_path)
        except AdapterError as error:
            source_state = "offline" if error.code == "unreachable" else "stale"
            self._save(folder_id, target, {target.device_id: source_state}, {})
            return
        states = dict(scope.peers)
        states[target.device_id] = "paused" if scope.paused else "waiting"
        try:
            with (
                AdvisoryLocks(self.database.engine).folder(folder_id, timeout_seconds=0) as lease,
                lease.session() as db,
            ):
                if (
                    device_only(db, folder_id)
                    or store.target_node(db, folder_id, target) != node_id
                ):
                    return
                with open_target(self.settings.file_root, target) as directory:
                    files = inventory(directory, self.snapshots.get(folder_id))
                self.snapshots[folder_id] = files
                now = self.clock.now_utc()
                store.observe_inventory(db, folder_id, target, files, now)
                for peer in store.remote_pauses(
                    db,
                    target,
                    states.keys() - {target.device_id},
                    now - timedelta(seconds=self.settings.stale_after_seconds),
                ):
                    states[peer] = "paused"
                batch = [
                    (row.id, files[row.filename])
                    for row in db.scalars(
                        store.current_versions(folder_id, target).order_by(
                            DeliveryVersion.checked_at.asc().nulls_first(), DeliveryVersion.id
                        )
                    )
                    if files.get(row.filename) is not None
                ][:FILES_PER_PASS]
                db.commit()
        except LockBusy:
            return
        proofs = {}
        if not scope.paused:
            for version_id, snapshot in batch:
                if stop.is_set():
                    return
                try:
                    proof = adapter.delivery_proof(
                        target.syncthing_folder_id,
                        snapshot.filename,
                        snapshot.size,
                        snapshot.blocks_hash,
                    )
                except AdapterError:
                    # Do not keep turning timeouts into fresh per-device observations.
                    self._save(folder_id, target, {target.device_id: "stale"}, {})
                    return
                available = (set(proof.available) | {target.device_id}) if proof.indexed else set()
                proofs[version_id] = (available, self.clock.now_utc())
        if proofs:
            try:
                current_scope = adapter.delivery_scope(
                    target.syncthing_folder_id, target.syncthing_path
                )
            except AdapterError:
                current_scope = None
            if current_scope != scope:
                self._save(folder_id, target, {target.device_id: "stale"}, {})
                return
        self._save(folder_id, target, states, proofs)

    def _save(self, folder_id, target, states, proofs):
        try:
            with (
                AdvisoryLocks(self.database.engine).folder(folder_id, timeout_seconds=0) as lease,
                lease.session() as db,
            ):
                if device_only(db, folder_id) or store.target_node(db, folder_id, target) is None:
                    return
                versions = db.scalars(store.current_versions(folder_id, target)).all()
                store.record_observations(db, versions, states, proofs, self.clock.now_utc())
                db.commit()
        except LockBusy:
            return
