"""Allow explicit manual pause and versioned, expiring schedule overrides.

Revision ID: a130_pause_overrides
Revises: a120_folder_topology
"""

import sqlalchemy as sa
from alembic import op

revision = "a130_pause_overrides"
down_revision = "a120_folder_topology"
branch_labels = None
depends_on = None

TABLE = "command_executions"
RULE_SOURCE = (
    "(source = 'rule' AND rule_version IS NOT NULL AND rule_snapshot IS NOT NULL "
    "AND jsonb_typeof(rule_snapshot) = 'object' "
    "AND requested_by IS NULL AND idempotency_key IS NULL)"
)
MANUAL_SOURCE = (
    "(source = 'manual' AND rule_id IS NULL AND rule_version IS NULL "
    "AND rule_snapshot IS NULL AND requested_by IS NOT NULL AND idempotency_key IS NOT NULL"
)
MANUAL_DETAILS = (
    "(manual_mode IS NULL AND manual_rule_id IS NULL AND manual_rule_version IS NULL "
    "AND override_expires_at IS NULL AND (source <> 'manual' OR desired_paused IS FALSE)) "
    "OR (source = 'manual' AND manual_mode IS NOT NULL AND ("
    "(manual_mode = 'set' AND manual_rule_id IS NULL AND manual_rule_version IS NULL "
    "AND override_expires_at IS NULL) OR "
    "(manual_rule_id IS NOT NULL AND manual_rule_version IS NOT NULL "
    "AND manual_rule_version BETWEEN 1 AND 2147483646 AND ("
    "(manual_mode = 'disable_rule' AND override_expires_at IS NULL) OR "
    "(manual_mode = 'override' AND override_expires_at IS NOT NULL "
    "AND override_expires_at > created_at "
    "AND (status <> 'applied' OR (verified_at IS NOT NULL "
    "AND verified_at < override_expires_at)))))))"
)


def upgrade():
    op.add_column(TABLE, sa.Column("manual_mode", sa.Text()))
    op.add_column(TABLE, sa.Column("manual_rule_id", sa.Uuid()))
    op.add_column(TABLE, sa.Column("manual_rule_version", sa.Integer()))
    op.add_column(TABLE, sa.Column("override_expires_at", sa.DateTime(timezone=True)))

    source_fields = op.f("ck_command_executions_source_fields")
    op.drop_constraint(source_fields, TABLE, type_="check")
    op.create_check_constraint("source_fields", TABLE, RULE_SOURCE + " OR " + MANUAL_SOURCE + ")")
    op.create_check_constraint("manual_details", TABLE, MANUAL_DETAILS)
    op.create_index(
        "uq_command_executions_override_version",
        TABLE,
        ["manual_rule_id", "manual_rule_version"],
        unique=True,
        postgresql_where=sa.text("manual_mode = 'override'"),
    )


def downgrade():
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM command_executions WHERE manual_mode IS NOT NULL)")
    ):
        raise RuntimeError("New manual intent history exists; downgrade requires a recovery plan")

    op.drop_index("uq_command_executions_override_version", table_name=TABLE)
    op.drop_constraint(op.f("ck_command_executions_manual_details"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_command_executions_source_fields"), TABLE, type_="check")
    op.create_check_constraint(
        "source_fields",
        TABLE,
        RULE_SOURCE + " OR " + MANUAL_SOURCE + " AND desired_paused IS FALSE)",
    )
    for name in ("override_expires_at", "manual_rule_version", "manual_rule_id", "manual_mode"):
        op.drop_column(TABLE, name)
