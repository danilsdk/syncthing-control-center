"""A13 persistence tests, using the existing disposable PostgreSQL contract runner."""

from datetime import timedelta
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from app.contracts.dto import (
    DisableRuleAndPause,
    Execution,
    ManualPause,
    TemporaryPause,
)
from app.contracts.locks import AdvisoryLocks
from app.models import CommandExecution, SyncRule
from sqlalchemy import MetaData, Table, insert, null, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .conftest import migrate
from .test_postgres_schema import NOW, applied_values, rejected, seed

pytestmark = pytest.mark.postgres


def manual(graph, **options):
    return ManualPause(
        **(
            dict(folder_id=graph.folder, idempotency_key=uuid4(), mode="set", desired_paused=True)
            | options
        )
    )


def temporary(graph, **options):
    return TemporaryPause(
        **(
            dict(
                folder_id=graph.folder,
                idempotency_key=uuid4(),
                mode="override",
                desired_paused=True,
                rule_id=graph.rule,
                expected_version=1,
                expires_at=NOW + timedelta(minutes=10),
            )
            | options
        )
    )


def test_upgrade_preserves_legacy_resume_and_rule_history(pg):
    graph = seed(pg)
    manual_id, rule_id, key = uuid4(), uuid4(), uuid4()
    with pg.begin() as connection:
        migrate(connection, "downgrade", "a120_folder_topology")
        old = Table("command_executions", MetaData(), autoload_with=connection)
        connection.execute(
            insert(old).values(
                **applied_values(
                    graph,
                    id=manual_id,
                    source="manual",
                    rule_id=None,
                    rule_version=None,
                    rule_snapshot=null(),
                    requested_by=graph.user,
                    idempotency_key=key,
                    desired_paused=False,
                    observed_paused=False,
                )
            )
        )
        connection.execute(insert(old).values(**applied_values(graph, id=rule_id)))
        migrate(connection)
        with Session(bind=connection) as session:
            previous_resume = session.get(CommandExecution, manual_id)
            previous_rule = session.get(CommandExecution, rule_id)
            assert previous_resume.matches_manual(
                manual(graph, idempotency_key=key, desired_paused=False)
            )
            assert previous_resume.manual_mode is previous_resume.override_expires_at is None
            assert previous_resume.status == "applied" and previous_resume.verified_at is not None
            assert previous_rule.rule_id == graph.rule and previous_rule.rule_version == 1
            assert previous_rule.rule_snapshot["rule_id"] == str(graph.rule)
            assert previous_rule.status == "applied"


def test_manual_idempotency_matches_target_and_rejects_reuse(pg):
    graph = seed(pg)
    data = manual(graph)
    with Session(pg) as session, session.begin():
        row = CommandExecution.pending_manual(data, node_id=graph.node, user_id=graph.user, now=NOW)
        session.add(row)
        session.flush()
        row_id = row.id

    with Session(pg) as session:
        row = session.get(CommandExecution, row_id)
        assert row.desired_paused is True and row.matches_manual(data)
        assert not row.matches_manual(data.model_copy(update={"desired_paused": False}))
        assert not row.matches_manual(data.model_copy(update={"folder_id": graph.other_folder}))

    with pytest.raises(IntegrityError) as error, Session(pg) as session, session.begin():
        duplicate = data.model_copy(update={"folder_id": graph.other_folder})
        session.add(
            CommandExecution.pending_manual(
                duplicate, node_id=graph.other_node, user_id=graph.user, now=NOW
            )
        )
    assert error.value.orig.diag.constraint_name == "uq_command_executions_manual_key"


def test_disable_and_command_are_atomic_and_require_the_expected_version(pg):
    graph = seed(pg)
    data = DisableRuleAndPause(
        folder_id=graph.folder,
        idempotency_key=uuid4(),
        mode="disable_rule",
        desired_paused=False,
        rule_id=graph.rule,
        expected_version=1,
    )
    locks = AdvisoryLocks(pg)
    with locks.folder(graph.folder) as lease:
        with lease.session() as session:
            stale = data.model_copy(update={"expected_version": 2})
            assert session.scalar(SyncRule.advance_for_manual(stale)) is None
            assert session.scalar(SyncRule.advance_for_manual(data)) == 2
            # A request failure must roll back the rule edit and the attempted intent together.
            invalid = CommandExecution.pending_manual(
                data, node_id=graph.other_node, user_id=graph.user, now=NOW
            )
            session.add(invalid)
            with pytest.raises(IntegrityError):
                session.flush()
            session.rollback()

            rule = session.get(SyncRule, graph.rule)
            assert (rule.enabled, rule.version) == (True, 1)
            assert session.scalar(select(CommandExecution.id)) is None
            assert session.scalar(SyncRule.advance_for_manual(data)) == 2
            session.add(
                CommandExecution.pending_manual(
                    data, node_id=graph.node, user_id=graph.user, now=NOW
                )
            )
            session.commit()
            assert session.scalar(SyncRule.advance_for_manual(data)) is None
            rule = session.get(SyncRule, graph.rule)
            execution = session.scalar(select(CommandExecution))
            assert (rule.enabled, rule.version) == (False, 2)
            assert execution.status == "pending" and execution.matches_manual(data)


def test_override_tracks_rule_version_and_expires_without_replaying_previous_intent(pg):
    graph = seed(pg)
    original = temporary(graph)
    replacement_time = NOW + timedelta(minutes=1)
    replacement = temporary(
        graph, expected_version=2, expires_at=NOW + timedelta(minutes=5), desired_paused=False
    )
    locks = AdvisoryLocks(pg)
    with locks.folder(graph.folder) as lease:
        with lease.session() as session:
            wrong_folder = original.model_copy(update={"folder_id": graph.other_folder})
            assert session.scalar(SyncRule.advance_for_manual(wrong_folder)) is None
            assert session.scalar(SyncRule.advance_for_manual(original)) == 2
            first = CommandExecution.pending_manual(
                original, node_id=graph.node, user_id=graph.user, now=NOW
            )
            session.add(first)
            session.flush()
            first_id = first.id
            assert (
                session.scalar(CommandExecution.active_override(graph.folder, NOW)).id == first_id
            )
            assert (
                session.scalar(
                    CommandExecution.active_override(graph.folder, NOW - timedelta(seconds=1))
                )
                is None
            )
            assert (
                session.scalar(CommandExecution.active_override(graph.folder, original.expires_at))
                is None
            )
            first.status, first.error_code, first.completed_at = (
                "cancelled",
                "already_satisfied",
                replacement_time,
            )
            session.flush()
            duplicate = original.model_copy(update={"idempotency_key": uuid4()})
            with pytest.raises(IntegrityError) as error, session.begin_nested():
                session.add(
                    CommandExecution.pending_manual(
                        duplicate, node_id=graph.node, user_id=graph.user, now=replacement_time
                    )
                )
                session.flush()
            assert error.value.orig.diag.constraint_name == "uq_command_executions_override_version"
            assert session.scalar(SyncRule.advance_for_manual(replacement)) == 3
            new = CommandExecution.pending_manual(
                replacement, node_id=graph.node, user_id=graph.user, now=replacement_time
            )
            session.add(new)
            session.flush()
            assert (
                session.scalar(CommandExecution.active_override(graph.folder, replacement_time)).id
                == new.id
            )
            # The older override has not expired, but its rule version is permanently obsolete.
            assert (
                session.scalar(
                    CommandExecution.active_override(graph.folder, replacement.expires_at)
                )
                is None
            )
            session.execute(update(SyncRule).where(SyncRule.id == graph.rule).values(version=4))
            assert (
                session.scalar(CommandExecution.active_override(graph.folder, replacement_time))
                is None
            )
            session.commit()

    with Session(pg) as session:
        old = session.get(CommandExecution, first_id)
        assert old.status == "cancelled" and old.matches_manual(original)
        assert not old.matches_manual(
            original.model_copy(update={"expires_at": original.expires_at + timedelta(seconds=1)})
        )


def test_expired_on_acceptance_rolls_back_override_version(pg):
    graph = seed(pg)
    data = temporary(graph, expires_at=NOW)
    with pytest.raises(IntegrityError) as error, Session(pg) as session, session.begin():
        assert session.scalar(SyncRule.advance_for_manual(data)) == 2
        session.add(
            CommandExecution.pending_manual(data, node_id=graph.node, user_id=graph.user, now=NOW)
        )
        session.flush()
    assert error.value.orig.diag.constraint_name == "ck_command_executions_manual_details"
    with Session(pg) as session:
        assert session.get(SyncRule, graph.rule).version == 1
        assert session.scalar(CommandExecution.active_override(graph.folder, NOW)) is None


def test_applied_manual_pause_still_requires_matching_observation(pg):
    graph = seed(pg)
    values = applied_values(
        graph,
        id=uuid4(),
        source="manual",
        rule_id=None,
        rule_version=None,
        rule_snapshot=None,
        requested_by=graph.user,
        idempotency_key=uuid4(),
        manual_mode="set",
    )
    rejected(
        pg,
        CommandExecution,
        values | {"observed_paused": False},
        "ck_command_executions_applied_evidence",
    )
    with Session(pg) as session, session.begin():
        session.execute(insert(CommandExecution).values(**values))
        row = session.get(CommandExecution, values["id"])
        assert row.status == "applied" and row.observed_paused is True and row.verified_at


def test_downgrade_refuses_to_discard_new_manual_history(pg):
    graph = seed(pg)
    with Session(pg) as session, session.begin():
        session.add(
            CommandExecution.pending_manual(
                manual(graph), node_id=graph.node, user_id=graph.user, now=NOW
            )
        )
    with pg.connect() as connection:
        head = MigrationContext.configure(connection).get_current_heads()

    with pytest.raises(RuntimeError, match="manual intent history"), pg.begin() as connection:
        migrate(connection, "downgrade", "a120_folder_topology")

    with pg.connect() as connection:
        assert MigrationContext.configure(connection).get_current_heads() == head


@pytest.mark.parametrize("offset_us", [-1, 0, 1], ids=["before", "at", "after"])
def test_override_confirmation_uses_observation_time(pg, offset_us):
    graph = seed(pg)
    expiry = NOW + timedelta(seconds=2)
    observed_at = expiry + timedelta(microseconds=offset_us)
    values = applied_values(
        graph,
        id=uuid4(),
        source="manual",
        rule_id=None,
        rule_version=None,
        rule_snapshot=None,
        requested_by=graph.user,
        idempotency_key=uuid4(),
        manual_mode="override",
        manual_rule_id=graph.rule,
        manual_rule_version=1,
        override_expires_at=expiry,
        verified_at=observed_at,
    )
    if offset_us >= 0:
        rejected(pg, CommandExecution, values, "ck_command_executions_manual_details")
        values.update(status="unknown", error_code="override_expired")

    with Session(pg) as session, session.begin():
        session.execute(insert(CommandExecution).values(**values))
        execution = Execution.model_validate(
            session.get(CommandExecution, values["id"]), from_attributes=True
        )
        assert execution.status == values["status"] and execution.verified_at == observed_at
        assert execution.observed_paused is True and execution.completed_at > expiry
