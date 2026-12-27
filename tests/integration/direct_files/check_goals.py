"""Upgrade a populated disposable cluster and verify results at controlled UTC instants."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from app.contracts.dto import DeliveryPolicy
from app.delivery import store
from app.models import DeliveryRecipient, DeliveryVersion, Folder, ManagedNode
from sqlalchemy import inspect
from sqlalchemy.orm import Session

START = datetime(2026, 12, 1, 23, 59, tzinfo=UTC)
DUE = START + timedelta(minutes=1)
LATER = DUE + timedelta(minutes=3)
AGE = timedelta(seconds=60)
ONE = "-".join(["AAAAAAA"] * 8)
TWO = "-".join(["BBBBBBB"] * 8)


def version(db, folder_id, name, binding="1", *, previous=None):
    row = DeliveryVersion(
        folder_id=folder_id,
        filename=name,
        binding=binding * 64,
        source="local",
        sha256=("d" if previous else "f") * 64,
        size=6,
        discovered_at=START,
        previous_id=previous,
    )
    db.add(row)
    db.flush()
    for device in (ONE, TWO):
        db.add(
            DeliveryRecipient(
                version_id=row.id,
                device_id=device,
                required=False,
                state="waiting",
                observed_at=START,
            )
        )
    db.flush()
    return row


def verify_upgrade(database):
    # check_inventory creates this loopback-only cluster and owns its entire lifetime.
    engine = database.engine
    assert engine.url.host == "127.0.0.1" and engine.url.database == "scc_a18_tests"
    config = Config(str(Path(__file__).resolve().parents[3] / "backend/alembic.ini"))
    with engine.connect() as conn:
        transaction = conn.begin()
        try:
            config.attributes["connection"] = conn
            command.downgrade(config, "a250_delivery_goals")
            assert not inspect(conn).has_table("delivery_goal_revisions")
            with Session(conn) as db:
                node = ManagedNode(display_name="Fixture", connection_ref="test")
                db.add(node)
                db.flush()
                folder = Folder(node_id=node.id, syncthing_folder_id="demo", label="Demo")
                db.add(folder)
                db.flush()
                folder_id = folder.id
                old = version(db, folder_id, "legacy.txt")
                old.deadline_at = DUE
                old_id = old.id
                db.get(DeliveryRecipient, (old.id, ONE)).required = True
                version(db, folder_id, "no-policy.txt")
                db.commit()

            command.upgrade(config, "head")
            command.check(config)
            filters = (DeliveryVersion.binding == "1" * 64,)

            def history(db, now, limit=20, offset=0):
                return store.history_where(db, folder_id, filters, limit, offset, now, AGE)

            first_author, next_author = uuid4(), uuid4()

            def change(db, row, ids, deadline, evidence="syncthing", at=START, author=None):
                policy = DeliveryPolicy(
                    required_device_ids=ids, deadline_at=deadline, required_evidence=evidence
                )
                return store.apply_policy(db, row, policy, at, AGE, author or first_author)

            with Session(conn) as db:
                before = history(db, START)
                assert before.summary.due == 0 and before.summary.on_time_ratio is None
                assert len(before.items) == 2 and not any(v.history_complete for v in before.items)
                old = next(v for v in before.items if v.id == old_id)
                (legacy,) = old.policy_revisions
                assert legacy.origin == "legacy" and legacy.required_device_ids == (ONE,)
                assert legacy.author_id is None and legacy.recorded_at is None
                assert old.original_result.status == "unknown"
                assert history(db, DUE).summary.unknown == 1

                late = version(db, folder_id, "changes.txt")
                late_id = late.id
                first = change(db, late, [TWO, ONE], DUE)
                assert first.original_result.status == "pending" and first.history_complete
                same = change(db, late, [ONE, TWO], DUE)
                assert len(same.policy_revisions) == 1
                store.record_observations(
                    db, [late], {ONE: "waiting", TWO: "waiting"}, {late_id: ({ONE}, DUE)}, DUE
                )
                store.record_observations(
                    db,
                    [late],
                    {ONE: "waiting", TWO: "waiting"},
                    {late_id: ({ONE, TWO}, LATER)},
                    LATER,
                )
                edited = change(db, late, [ONE], LATER + AGE, "device_bytes", LATER, next_author)
                assert not edited.deadline_missed and edited.original_result.status == "missed"
                assert edited.original_result.deadline_at == DUE
                initial, manual = edited.policy_revisions
                assert (initial.revision, initial.required_evidence, initial.author_id) == (
                    1,
                    "syncthing",
                    first_author,
                )
                assert (manual.revision, manual.author_id, manual.recorded_at) == (
                    2,
                    next_author,
                    LATER,
                )
                assert (
                    manual.required_device_ids == (ONE,)
                    and manual.required_evidence == "device_bytes"
                )
                removed = change(db, late, [], None, at=LATER)
                assert removed.original_result == edited.original_result
                late.ended_at = LATER
                db.flush()
                replacement = version(db, folder_id, "changes.txt", previous=late_id)
                replacement.discovered_at = LATER
                assert change(db, replacement, [], DUE, at=LATER).original_result is None
                assert change(db, replacement, [ONE], None, at=LATER).original_result is None
                assert (
                    change(db, replacement, [ONE], LATER + AGE, at=LATER).original_result.revision
                    == 3
                )

                met = version(db, folder_id, "met.txt")
                change(db, met, [ONE], DUE)
                store.record_observations(db, [met], {ONE: "waiting"}, {met.id: ({ONE}, DUE)}, DUE)
                assert change(db, met, [TWO], LATER, at=LATER).original_result.status == "met"
                byte_check = version(db, folder_id, "verified.txt")
                change(db, byte_check, [ONE], DUE, "device_bytes")
                db.get(DeliveryRecipient, (byte_check.id, ONE)).bytes_first_verified_at = DUE
                missing = version(db, folder_id, "unverified.txt")
                change(db, missing, [ONE], DUE, "device_bytes")
                store.record_observations(
                    db, [missing], {ONE: "waiting"}, {missing.id: ({ONE}, DUE)}, DUE
                )
                other = version(db, folder_id, "hidden.txt", binding="2")
                change(db, other, [ONE], DUE)
                db.commit()

            with Session(conn) as db:
                page = history(db, LATER)
                expected = {"due": 5, "met": 2, "missed": 2, "unknown": 1, "on_time_ratio": 0.4}
                assert page.summary.model_dump() == expected, page.summary
                assert (
                    page.summary
                    == history(db, LATER, 1, 1).summary
                    == history(db, LATER, 1, 100).summary
                )
                previous = next(v for v in page.items if v.id == late_id)
                assert previous.ended_at and previous.original_result == edited.original_result
                assert len(previous.policy_revisions) == 3
                assert (
                    next(v for v in page.items if v.previous_id == late_id).original_result.status
                    == "pending"
                )
                assert history(db, LATER + AGE).summary.due == 6
                db.commit()

            command.downgrade(config, "a250_delivery_goals")
            assert not inspect(conn).has_table("delivery_goal_revisions")
            with Session(conn) as db:
                assert db.get(DeliveryVersion, old_id).deadline_at == DUE
                assert db.get(DeliveryRecipient, (old_id, ONE)).required
                assert db.get(DeliveryVersion, late_id).deadline_at is None
                assert db.get(DeliveryRecipient, (late_id, TWO)).confirmed_at == LATER
                db.commit()
            command.upgrade(config, "head")
            command.check(config)
        finally:
            transaction.rollback()
    print("Populated upgrade and downgrade, original deadlines and scoped summary OK", flush=True)
